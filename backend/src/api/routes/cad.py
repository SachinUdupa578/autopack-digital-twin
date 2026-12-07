"""CAD Components & Assembly API routes.

Exposes the 168 STEP AP214 CAD components from cad_mapping.json.
Provides multi-file STL/ZIP/STEP/GLB upload, parsing, manifest management,
and preview/validation reporting in SolidWorks canonical coordinates.
Enforces admin role for mapping changes and uploads.
"""
from __future__ import annotations

import io
import json
import os
import re
import struct
import zipfile
import hashlib
from pathlib import Path
from typing import Optional, List, Dict, Any
from fastapi import APIRouter, Depends, HTTPException, UploadFile, File, Form, status
from pydantic import BaseModel, Field

from ...security import require_roles
from ...simulation.geometry.cad_parser import (
    parse_stl_header_and_triangles as _parse_stl_header_and_triangles,
    validate_and_store_cad_file,
    verify_real_geometry_manifest,
)

router = APIRouter(prefix="/cad", tags=["cad"])

_COMPONENTS: List[dict] = []
_COMPONENTS_BY_ID: dict = {}
_LOADED = False


def _find_cad_mapping() -> Optional[Path]:
    candidates = [
        Path("cad/cad_mapping.json"),
        Path("../cad/cad_mapping.json"),
        Path("../../cad/cad_mapping.json"),
        Path(__file__).parent.parent.parent.parent / "cad" / "cad_mapping.json",
        Path(__file__).parent.parent.parent.parent.parent / "cad" / "cad_mapping.json",
    ]
    for c in candidates:
        if c.exists():
            return c.resolve()
    return None


def _load_components(force_reload: bool = False) -> None:
    global _LOADED, _COMPONENTS, _COMPONENTS_BY_ID
    if _LOADED and not force_reload:
        return
    mapping_path = _find_cad_mapping()
    _COMPONENTS = []
    _COMPONENTS_BY_ID = {}
    if mapping_path and mapping_path.exists():
        with open(mapping_path, "r", encoding="utf-8") as f:
            data = json.load(f)
        for comp in data.get("components", []):
            center = comp.get("transform", {}).get("translation_mm", [0, 0, 0])
            dims = comp.get("dimensions_mm", {})
            enriched = {
                "component_id": comp.get("component_id", ""),
                "name": comp.get("original_name", ""),
                "role": comp.get("proposed_role", "unknown"),
                "size_mm": [
                    dims.get("x", 0.0),
                    dims.get("y", 0.0),
                    dims.get("z", 0.0),
                ],
                "center_mm": [
                    center[0] if len(center) > 0 else 0.0,
                    center[1] if len(center) > 1 else 0.0,
                    center[2] if len(center) > 2 else 0.0,
                ],
                "line": comp.get("proposed_line"),
                "hopper_position": comp.get("hopper_position"),
                "product_mapping": comp.get("proposed_product_mapping"),
                "approval_state": comp.get("approval_state", "PENDING"),
                "provenance": comp.get("provenance", "CAD"),
                "mesh_index": comp.get("mesh_index", 0),
                "vertices": comp.get("vertices", 0),
                "triangles": comp.get("triangles", 0),
            }
            _COMPONENTS.append(enriched)
            _COMPONENTS_BY_ID[enriched["component_id"]] = enriched
    _LOADED = True


@router.get("/components")
async def list_components(
    role: Optional[str] = None,
    line: Optional[int] = None,
    approval_state: Optional[str] = None,
    limit: int = 200,
    offset: int = 0,
    user: dict = Depends(require_roles("evaluator", "viewer", "operator", "admin")),
) -> dict:
    """List CAD components with optional filtering."""
    _load_components()
    result = list(_COMPONENTS)
    if role:
        result = [c for c in result if c["role"] == role]
    if line is not None:
        result = [c for c in result if c["line"] == line]
    if approval_state:
        result = [c for c in result if c["approval_state"] == approval_state]
    total = len(result)
    return {
        "total": total,
        "offset": offset,
        "limit": limit,
        "components": result[offset : offset + limit],
    }


@router.get("/components/{component_id}")
async def get_component(
    component_id: str,
    user: dict = Depends(require_roles("evaluator", "viewer", "operator", "admin")),
) -> dict:
    """Get a single CAD component by ID."""
    _load_components()
    comp = _COMPONENTS_BY_ID.get(component_id)
    if not comp:
        raise HTTPException(status_code=404, detail=f"Component '{component_id}' not found")
    return comp


class PatchComponentRequest(BaseModel):
    name: Optional[str] = None
    role: Optional[str] = None
    line: Optional[int] = None
    size_mm: Optional[List[float]] = None
    center_mm: Optional[List[float]] = None
    approval_state: Optional[str] = None


def _save_components_to_disk() -> None:
    mapping_path = _find_cad_mapping()
    if not mapping_path or not mapping_path.exists():
        return
    with open(mapping_path, "r", encoding="utf-8") as f:
        data = json.load(f)

    comp_map = {c["component_id"]: c for c in _COMPONENTS}
    for item in data.get("components", []):
        cid = item.get("component_id")
        if cid in comp_map:
            c = comp_map[cid]
            if "approval_state" in c:
                item["approval_state"] = c["approval_state"]
            if "role" in c:
                item["proposed_role"] = c["role"]
            if "line" in c:
                item["proposed_line"] = c["line"]
            if "name" in c:
                item["original_name"] = c["name"]
            if "size_mm" in c:
                item["dimensions_mm"] = {
                    "x": c["size_mm"][0],
                    "y": c["size_mm"][1],
                    "z": c["size_mm"][2],
                }
            if "center_mm" in c:
                item["transform"]["translation_mm"] = c["center_mm"]

    with open(mapping_path, "w", encoding="utf-8") as f:
        json.dump(data, f, indent=2)


@router.patch("/components/{component_id}")
async def patch_component(
    component_id: str,
    req: PatchComponentRequest,
    user: dict = Depends(require_roles("admin")),
) -> dict:
    """Update a CAD component's properties or approval state (Admin only)."""
    _load_components()
    comp = _COMPONENTS_BY_ID.get(component_id)
    if not comp:
        raise HTTPException(status_code=404, detail=f"Component '{component_id}' not found")

    if req.name is not None:
        comp["name"] = req.name
    if req.role is not None:
        comp["role"] = req.role
    if req.line is not None:
        if req.line not in (1, 2, 3, None):
            raise HTTPException(status_code=400, detail="Line must be 1, 2, or 3")
        comp["line"] = req.line
    if req.size_mm is not None:
        if len(req.size_mm) != 3 or any(s < 0 for s in req.size_mm):
            raise HTTPException(status_code=400, detail="size_mm must be a list of 3 non-negative numbers")
        comp["size_mm"] = req.size_mm
    if req.center_mm is not None:
        if len(req.center_mm) != 3:
            raise HTTPException(status_code=400, detail="center_mm must be a list of 3 numbers")
        comp["center_mm"] = req.center_mm
    if req.approval_state is not None:
        valid_states = {"APPROVED", "PENDING", "REJECTED"}
        if req.approval_state not in valid_states:
            raise HTTPException(
                status_code=400,
                detail=f"approval_state must be one of {valid_states}"
            )
        comp["approval_state"] = req.approval_state

    _save_components_to_disk()
    return {"status": "ok", "component_id": component_id, **comp}


@router.get("/mapping")
async def get_cad_mapping(
    user: dict = Depends(require_roles("evaluator", "viewer", "operator", "admin")),
) -> dict:
    """Canonical CAD component mapping endpoint."""
    _load_components()
    return {
        "total": len(_COMPONENTS),
        "components": _COMPONENTS,
    }


@router.put("/mapping/{component_id}")
async def put_cad_mapping(
    component_id: str,
    req: PatchComponentRequest,
    user: dict = Depends(require_roles("admin")),
) -> dict:
    """Canonical update mapping endpoint (Admin only)."""
    return await patch_component(component_id=component_id, req=req, user=user)


class AssemblyManifest(BaseModel):
    model_type: str = Field(..., description="production or twin")
    unit: str = "millimeter"
    coordinate_convention: str = "SolidWorks (X: conveyor, Y: up, Z: cross-line)"
    source: str = ""
    mesh_count: int = 0
    components: List[dict] = []


_ASSEMBLY_MANIFESTS: dict[str, dict] = {
    "production": {
        "model_type": "production",
        "unit": "millimeter",
        "coordinate_convention": "SolidWorks (X: conveyor, Y: up, Z: cross-line)",
        "source": "cad/scenes/factory-real-geometry.json",
        "mesh_count": 168,
        "components": []
    },
    "twin": {
        "model_type": "twin",
        "unit": "millimeter",
        "coordinate_convention": "SolidWorks (X: conveyor, Y: up, Z: cross-line)",
        "source": "cad/scenes/digital-twin-model.json",
        "mesh_count": 16,
        "components": []
    }
}


@router.get("/assembly/manifest")
async def get_assembly_manifest(
    model_type: str = "production",
    user: dict = Depends(require_roles("evaluator", "viewer", "operator", "admin")),
) -> dict:
    """Get active CAD assembly manifest for Production or Twin model."""
    manifest_path = Path("cad/scenes") / f"{model_type}-manifest.json"
    if manifest_path.exists():
        try:
            with open(manifest_path, "r", encoding="utf-8") as f:
                return json.load(f)
        except Exception:
            pass

    manifest = _ASSEMBLY_MANIFESTS.get(model_type)
    if not manifest:
        raise HTTPException(status_code=404, detail=f"Manifest for model_type '{model_type}' not found")
    return manifest


@router.post("/assembly/manifest")
async def save_assembly_manifest(
    manifest: AssemblyManifest,
    user: dict = Depends(require_roles("admin")),
) -> dict:
    """Save or update assembly manifest (Admin only)."""
    if manifest.model_type not in ("production", "twin"):
        raise HTTPException(status_code=400, detail="model_type must be 'production' or 'twin'")

    manifest_dict = manifest.dict()
    _ASSEMBLY_MANIFESTS[manifest.model_type] = manifest_dict
    manifest_path = Path("cad/scenes") / f"{manifest.model_type}-manifest.json"
    manifest_path.parent.mkdir(parents=True, exist_ok=True)
    with open(manifest_path, "w", encoding="utf-8") as f:
        json.dump(manifest_dict, f, indent=2)

    return {
        "status": "ok",
        "model_type": manifest.model_type,
        "component_count": len(manifest.components),
        "saved_path": str(manifest_path),
    }


def _parse_stl_header_and_triangles(data: bytes) -> tuple[int, list[float], list[float]]:
    """Parse binary or ASCII STL to get triangle count and rough bounds [min, max]."""
    if len(data) < 84:
        raise ValueError("File is too small to be a valid STL")

    # Check for binary STL
    header = data[:80]
    expected_triangles = struct.unpack("<I", data[80:84])[0]
    expected_size = 84 + expected_triangles * 50

    if len(data) == expected_size and expected_triangles > 0:
        # Binary STL
        min_v = [float("inf"), float("inf"), float("inf")]
        max_v = [float("-inf"), float("-inf"), float("-inf")]
        # Sample up to first 100 triangles for quick bounds
        sample_count = min(expected_triangles, 100)
        for i in range(sample_count):
            offset = 84 + i * 50
            # 3 floats normal (12 bytes), 9 floats vertices (36 bytes), 2 bytes attr
            vertices = struct.unpack("<9f", data[offset + 12 : offset + 48])
            for v_idx in range(3):
                x, y, z = vertices[v_idx*3 : v_idx*3 + 3]
                min_v[0] = min(min_v[0], x)
                min_v[1] = min(min_v[1], y)
                min_v[2] = min(min_v[2], z)
                max_v[0] = max(max_v[0], x)
                max_v[1] = max(max_v[1], y)
                max_v[2] = max(max_v[2], z)
        return expected_triangles, min_v, max_v

    # Fallback: check ASCII STL
    try:
        text = data[:2048].decode("utf-8", errors="ignore")
        if text.lstrip().startswith("solid"):
            # ASCII STL
            full_text = data.decode("utf-8", errors="ignore")
            triangles = full_text.count("endfacet")
            return triangles, [-100.0, -100.0, -100.0], [100.0, 100.0, 100.0]
    except Exception:
        pass

    raise ValueError("Invalid STL format: Neither standard binary nor valid ASCII STL")


@router.post("/upload")
async def upload_cad_assembly(
    files: List[UploadFile] = File(...),
    target_model: str = Form("production"),
    unit: str = Form("millimeter"),
    user: dict = Depends(require_roles("admin")),
) -> dict:
    """Real multi-file STL / ZIP / STEP / GLB CAD import, tessellation, and persistent manifest update (Admin only)."""
    if not files:
        raise HTTPException(status_code=400, detail="No files uploaded")
    if target_model not in ("production", "twin"):
        raise HTTPException(status_code=400, detail="target_model must be 'production' or 'twin'")

    upload_dir = Path("cad/uploads")
    upload_dir.mkdir(parents=True, exist_ok=True)

    processed_files = []
    total_triangles = 0

    for file in files:
        filename = file.filename or "unknown"
        content = await file.read()
        try:
            res_entry = validate_and_store_cad_file(filename, content, upload_dir, unit=unit)
            total_triangles += res_entry.get("triangles", 0)
            processed_files.append(res_entry)
        except ValueError as e:
            raise HTTPException(status_code=400, detail=str(e))

    # Persist manifest record so upload -> parse -> validate -> persist -> reload is complete
    manifest_path = Path("cad/scenes") / f"{target_model}-upload-manifest.json"
    manifest_path.parent.mkdir(parents=True, exist_ok=True)
    manifest_payload = {
        "model_type": target_model,
        "unit": unit,
        "coordinate_convention": "SolidWorks (X: conveyor, Y: up, Z: cross-line)",
        "files": processed_files,
        "total_triangles": total_triangles,
    }
    manifest_path.write_text(json.dumps(manifest_payload, indent=2), encoding="utf-8")

    return {
        "status": "ok",
        "target_model": target_model,
        "files_count": len(processed_files),
        "files": processed_files,
        "total_triangles": total_triangles,
        "manifest_updated": True,
        "manifest_path": str(manifest_path),
        "coordinate_convention": "SolidWorks (X: conveyor, Y: up, Z: cross-line)",
        "unit": unit,
    }


@router.get("/validate")
async def get_cad_validation_report(
    user: dict = Depends(require_roles("evaluator", "viewer", "operator", "admin")),
) -> dict:
    """Full CAD & mesh geometry validation report against physical assembly specs."""
    mapping_path = _find_cad_mapping() or Path("cad/cad_mapping.json")
    report = verify_real_geometry_manifest(
        geom_path=Path("cad/scenes/factory-real-geometry.json"),
        mapping_path=mapping_path,
    )
    step_path = Path("cad/factory-assembly.step")
    has_step = step_path.exists()
    step_size = step_path.stat().st_size if has_step else 0
    return {
        "status": "PASS" if report.get("is_valid") else "FAIL",
        "mesh_count": report.get("occurrences", 0),
        "step_source_present": has_step,
        "step_source_bytes": step_size,
        **report,
    }
