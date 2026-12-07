"""CAD geometry parser, real STEP tessellation runner, GLB/STL/ZIP validator, and manifest auditor."""
from __future__ import annotations

import hashlib
import io
import json
import math
import shutil
import struct
import subprocess
import zipfile
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple


def _find_repo_root() -> Path:
    here = Path(__file__).resolve()
    for p in here.parents:
        if (p / "scripts" / "tessellate_step.mjs").exists():
            return p
    return Path.cwd()


def parse_stl_header_and_triangles(data: bytes) -> Tuple[int, List[float], List[float]]:
    """Parse binary or ASCII STL to extract triangle count and [min, max] bounds."""
    if len(data) < 84:
        raise ValueError("File is too small to be a valid STL")

    expected_triangles = struct.unpack("<I", data[80:84])[0]
    expected_size = 84 + expected_triangles * 50

    if len(data) == expected_size and expected_triangles > 0:
        min_v = [float("inf"), float("inf"), float("inf")]
        max_v = [float("-inf"), float("-inf"), float("-inf")]
        for i in range(expected_triangles):
            offset = 84 + i * 50
            vertices = struct.unpack("<9f", data[offset + 12 : offset + 48])
            if not all(math.isfinite(v) for v in vertices):
                raise ValueError(f"Non-finite vertex coordinate in binary STL triangle {i}")
            for v_idx in range(3):
                x, y, z = vertices[v_idx * 3 : v_idx * 3 + 3]
                min_v[0] = min(min_v[0], x)
                min_v[1] = min(min_v[1], y)
                min_v[2] = min(min_v[2], z)
                max_v[0] = max(max_v[0], x)
                max_v[1] = max(max_v[1], y)
                max_v[2] = max(max_v[2], z)
        return expected_triangles, min_v, max_v

    try:
        text = data[:2048].decode("utf-8", errors="ignore")
        if text.lstrip().startswith("solid"):
            full_text = data.decode("utf-8", errors="ignore")
            triangles = full_text.count("endfacet")
            if triangles > 0:
                min_v = [float("inf"), float("inf"), float("inf")]
                max_v = [float("-inf"), float("-inf"), float("-inf")]
                for line in full_text.splitlines():
                    stripped = line.strip()
                    if stripped.startswith("vertex "):
                        parts = stripped.split()
                        if len(parts) == 4:
                            x, y, z = float(parts[1]), float(parts[2]), float(parts[3])
                            min_v = [min(min_v[0], x), min(min_v[1], y), min(min_v[2], z)]
                            max_v = [max(max_v[0], x), max(max_v[1], y), max(max_v[2], z)]
                if all(math.isfinite(v) for v in min_v + max_v):
                    return triangles, min_v, max_v
    except Exception:
        pass

    raise ValueError("Invalid STL format: Neither standard binary nor valid ASCII STL")


def parse_and_validate_glb(content: bytes) -> Dict[str, Any]:
    """Validate binary glTF 2.0 (.glb) container, JSON/BIN chunks, nodes, meshes, and accessors."""
    if len(content) < 20:
        raise ValueError("GLB file too small (< 20 bytes)")
    magic, version, total_length = struct.unpack("<4sII", content[:12])
    if magic != b"glTF":
        raise ValueError("Invalid GLB magic header (expected 'glTF')")
    if version != 2:
        raise ValueError(f"Unsupported GLB version {version} (expected 2)")
    if total_length != len(content):
        raise ValueError(f"GLB length header mismatch: header={total_length}, actual={len(content)}")

    offset = 12
    json_chunk: Optional[dict] = None
    bin_chunk_len = 0

    while offset + 8 <= len(content):
        chunk_len, chunk_type = struct.unpack("<II", content[offset : offset + 8])
        offset += 8
        if offset + chunk_len > len(content):
            raise ValueError("GLB chunk extends past end of file")
        chunk_bytes = content[offset : offset + chunk_len]
        offset += chunk_len
        if chunk_type == 0x4E4F534A:  # JSON
            json_chunk = json.loads(chunk_bytes.decode("utf-8"))
        elif chunk_type == 0x004E4942:  # BIN
            bin_chunk_len = chunk_len

    if json_chunk is None:
        raise ValueError("GLB missing mandatory JSON chunk")

    meshes = json_chunk.get("meshes", [])
    accessors = json_chunk.get("accessors", [])
    buffer_views = json_chunk.get("bufferViews", [])
    nodes = json_chunk.get("nodes", [])

    if not meshes:
        raise ValueError("GLB contains no meshes")

    # Validate bufferViews fit within BIN chunk
    for idx, bv in enumerate(buffer_views):
        bv_off = bv.get("byteOffset", 0)
        bv_len = bv.get("byteLength", 0)
        if bv_off + bv_len > bin_chunk_len:
            raise ValueError(f"GLB bufferView {idx} overflows BIN chunk ({bv_off + bv_len} > {bin_chunk_len})")

    total_vertices = 0
    total_triangles = 0
    for mesh in meshes:
        for prim in mesh.get("primitives", []):
            attrs = prim.get("attributes", {})
            pos_idx = attrs.get("POSITION")
            if pos_idx is None or pos_idx >= len(accessors):
                raise ValueError("GLB primitive missing valid POSITION accessor")
            total_vertices += int(accessors[pos_idx].get("count", 0))
            idx_acc = prim.get("indices")
            if idx_acc is not None:
                if idx_acc >= len(accessors):
                    raise ValueError("GLB primitive indices accessor out of range")
                total_triangles += int(accessors[idx_acc].get("count", 0)) // 3

    if total_vertices <= 0:
        raise ValueError("GLB meshes contain zero vertices")

    return {
        "mesh_count": len(meshes),
        "node_count": len(nodes),
        "vertices": total_vertices,
        "triangles": total_triangles,
        "has_hierarchy": len(nodes) > 0,
    }


def tessellate_step_file(step_path: Path, out_meshes_path: Path, unit: str = "millimeter") -> Dict[str, Any]:
    """Invoke Node.js @sunbox/occt-import-js to genuinely tessellate a STEP file."""
    node_bin = shutil.which("node")
    if not node_bin:
        raise ValueError("STEP tessellation unavailable: 'node' runtime not found on PATH")
    repo_root = _find_repo_root()
    script_path = repo_root / "scripts" / "tessellate_step.mjs"
    if not script_path.exists():
        raise ValueError(f"STEP tessellation script missing at {script_path}")

    proc = subprocess.run(
        [node_bin, str(script_path), str(step_path.resolve()), str(out_meshes_path.resolve()), unit],
        cwd=str(repo_root),
        capture_output=True,
        text=True,
        timeout=60,
    )
    if proc.returncode != 0:
        err = (proc.stderr or proc.stdout or "").strip()
        raise ValueError(f"STEP tessellation failed: {err}")

    try:
        summary = json.loads(proc.stdout.strip().splitlines()[-1])
    except Exception as exc:
        raise ValueError(f"Invalid STEP tessellation output: {proc.stdout}") from exc

    if not summary.get("success") or summary.get("mesh_count", 0) <= 0:
        raise ValueError("STEP tessellation produced 0 meshes")
    return summary


def validate_and_store_cad_file(
    filename: str,
    content: bytes,
    upload_dir: Path,
    unit: str = "millimeter",
) -> Dict[str, Any]:
    """Validate, parse/tessellate, and persist a CAD file (.stl, .step, .stp, .zip, .glb)."""
    allowed_exts = {".stl", ".step", ".stp", ".zip", ".glb"}
    safe_name = Path(filename).name
    if not safe_name or safe_name in (".", ".."):
        raise ValueError(f"Invalid filename '{filename}'")

    ext = Path(safe_name).suffix.lower()
    if ext not in allowed_exts:
        raise ValueError(f"Unsupported file format '{ext}' for '{safe_name}'. Allowed: {sorted(allowed_exts)}")
    if len(content) == 0:
        raise ValueError(f"File '{safe_name}' is empty (0 bytes)")

    upload_dir.mkdir(parents=True, exist_ok=True)
    file_hash = hashlib.sha256(content).hexdigest()
    save_path = upload_dir / f"{file_hash[:12]}_{safe_name}"

    if ext == ".zip":
        try:
            with zipfile.ZipFile(io.BytesIO(content)) as z:
                zip_infos = z.infolist()
                if not zip_infos:
                    raise ValueError(f"ZIP archive '{safe_name}' is empty")
                inner_files = []
                for info in zip_infos:
                    # Reject path traversal and absolute paths
                    inner_path = Path(info.filename)
                    if inner_path.is_absolute() or ".." in inner_path.parts:
                        raise ValueError(f"Unsafe ZIP path rejected: '{info.filename}'")
                    if info.is_dir():
                        continue
                    inner_ext = inner_path.suffix.lower()
                    if inner_ext in {".stl", ".step", ".stp", ".glb"}:
                        inner_data = z.read(info)
                        inner_res = validate_and_store_cad_file(inner_path.name, inner_data, upload_dir, unit=unit)
                        inner_files.append(inner_res)
                if not inner_files:
                    raise ValueError(f"ZIP archive '{safe_name}' contains no valid STL, STEP, or GLB files")
                save_path.write_bytes(content)
                return {
                    "file_name": safe_name,
                    "type": "zip_archive",
                    "size_bytes": len(content),
                    "hash": file_hash,
                    "unit": unit,
                    "extracted_count": len(inner_files),
                    "extracted_files": inner_files,
                    "triangles": sum(f.get("triangles", 0) for f in inner_files),
                    "has_hierarchy": any(f.get("has_hierarchy", False) for f in inner_files),
                    "saved_path": str(save_path),
                }
        except zipfile.BadZipFile as e:
            raise ValueError(f"File '{safe_name}' is not a valid ZIP archive") from e

    if ext == ".stl":
        tri_count, b_min, b_max = parse_stl_header_and_triangles(content)
        save_path.write_bytes(content)
        return {
            "file_name": safe_name,
            "type": "stl_mesh",
            "size_bytes": len(content),
            "hash": file_hash,
            "unit": unit,
            "unit_provenance": "EXPLICIT_UPLOAD_PARAMETER",  # STL lacks reliable unit metadata
            "triangles": tri_count,
            "has_hierarchy": False,
            "bounds_min": b_min,
            "bounds_max": b_max,
            "saved_path": str(save_path),
        }

    if ext in {".step", ".stp"}:
        header_prefix = content[:512].decode("utf-8", errors="ignore")
        if "ISO-10303-21" not in header_prefix:
            raise ValueError(f"STEP validation failed for '{safe_name}': Missing ISO-10303-21 header")
        save_path.write_bytes(content)
        meshes_json_path = upload_dir / f"{file_hash[:12]}_{safe_name}.meshes.json"
        tess = tessellate_step_file(save_path, meshes_json_path, unit=unit)
        return {
            "file_name": safe_name,
            "type": "step_assembly",
            "size_bytes": len(content),
            "hash": file_hash,
            "unit": unit,
            "has_hierarchy": True,
            "mesh_count": tess["mesh_count"],
            "vertices": tess["total_vertices"],
            "triangles": tess["total_triangles"],
            "bounds_min": tess["bounds_min"],
            "bounds_max": tess["bounds_max"],
            "saved_path": str(save_path),
            "meshes_json_path": str(meshes_json_path),
        }

    # .glb
    glb_info = parse_and_validate_glb(content)
    save_path.write_bytes(content)
    return {
        "file_name": safe_name,
        "type": "glb_asset",
        "size_bytes": len(content),
        "hash": file_hash,
        "unit": "meter_gltf_standard",
        "has_hierarchy": glb_info["has_hierarchy"],
        "mesh_count": glb_info["mesh_count"],
        "vertices": glb_info["vertices"],
        "triangles": glb_info["triangles"],
        "saved_path": str(save_path),
    }


def verify_real_geometry_manifest(
    geom_path: Path = Path("cad/scenes/factory-real-geometry.json"),
    mapping_path: Path = Path("cad/cad_mapping.json"),
) -> Dict[str, Any]:
    """Deeply inspect every mesh and mapping occurrence for valid vertices, indices, transforms, and bounds."""
    issues: List[str] = []
    if not geom_path.exists():
        return {"is_valid": False, "issues": [f"Missing {geom_path}"]}
    if not mapping_path.exists():
        return {"is_valid": False, "issues": [f"Missing {mapping_path}"]}

    geom = json.loads(geom_path.read_text(encoding="utf-8"))
    mapping = json.loads(mapping_path.read_text(encoding="utf-8"))

    meshes = geom.get("meshes", [])
    components = mapping.get("components", [])
    comp_by_idx = {c.get("mesh_index"): c for c in components}

    valid_meshes = 0
    invalid_meshes = 0
    missing_mappings = 0
    missing_transforms = 0
    invalid_bounds = 0
    total_vertices = 0
    total_triangles = 0

    for idx, m in enumerate(meshes):
        pos = m.get("positions", [])
        indices = m.get("indices", [])
        normals = m.get("normals")
        v_count = len(pos) // 3
        pos_ok = len(pos) >= 9 and len(pos) % 3 == 0 and all(math.isfinite(v) for v in pos)
        idx_ok = bool(indices) and len(indices) >= 3 and len(indices) % 3 == 0 and all(
            isinstance(i, int) and 0 <= i < v_count for i in indices
        )
        norm_ok = normals is None or (len(normals) == len(pos) and all(math.isfinite(v) for v in normals))

        if pos_ok and idx_ok and norm_ok:
            valid_meshes += 1
            total_vertices += v_count
            total_triangles += len(indices) // 3
        else:
            invalid_meshes += 1
            issues.append(f"Mesh index {idx} ({m.get('name')}) failed geometry buffer validation")

        c = comp_by_idx.get(idx)
        if not c:
            missing_mappings += 1
            issues.append(f"Mesh index {idx} missing in cad_mapping.json")
        else:
            tr = c.get("transform", {})
            t_vec = tr.get("translation_mm") if isinstance(tr, dict) else None
            if not isinstance(t_vec, list) or len(t_vec) != 3 or not all(math.isfinite(v) for v in t_vec):
                missing_transforms += 1
                issues.append(f"Component {c.get('component_id')} missing valid translation_mm")
            b = c.get("bounds_mm", {})
            bmin, bmax = b.get("min"), b.get("max")
            if (
                not isinstance(bmin, list)
                or not isinstance(bmax, list)
                or len(bmin) != 3
                or len(bmax) != 3
                or any(bmin[k] > bmax[k] for k in range(3))
            ):
                invalid_bounds += 1
                issues.append(f"Component {c.get('component_id')} has invalid bounds_mm")

    primary_hoppers = mapping.get("primary_hoppers", [])
    conveyor_count = sum(1 for c in components if c.get("proposed_role") == "conveyor")

    if len(primary_hoppers) != 12:
        issues.append(f"Expected 12 primary hoppers, got {len(primary_hoppers)}")
    if conveyor_count != 7:
        issues.append(f"Expected 7 conveyor occurrences (3 prod + 1 main + 3 branches), got {conveyor_count}")

    return {
        "is_valid": len(issues) == 0,
        "occurrences": len(meshes),
        "mapping_components": len(components),
        "valid_meshes": valid_meshes,
        "invalid_meshes": invalid_meshes,
        "missing_mappings": missing_mappings,
        "missing_transforms": missing_transforms,
        "invalid_bounds": invalid_bounds,
        "total_vertices": total_vertices,
        "total_triangles": total_triangles,
        "primary_hoppers_count": len(primary_hoppers),
        "conveyor_count": conveyor_count,
        "unit": mapping.get("components", [{}])[0].get("units", "millimeter") if components else "millimeter",
        "coordinate_convention": mapping.get("coordinate_convention", ""),
        "issues": issues,
    }
