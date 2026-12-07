import fs from "node:fs";
import path from "node:path";
import occtImportJs from "@sunbox/occt-import-js";

async function main() {
  const inputPath = process.argv[2];
  const outputPath = process.argv[3];
  const linearUnit = process.argv[4] || "millimeter";

  if (!inputPath || !outputPath) {
    console.error("Usage: node scripts/tessellate_step.mjs <input.step> <output.json> [unit]");
    process.exit(2);
  }

  const wasmBinary = fs.readFileSync(
    new URL("./occt-import-js.wasm", import.meta.resolve("@sunbox/occt-import-js"))
  );
  const occt = await occtImportJs({ wasmBinary });

  const stepBytes = fs.readFileSync(inputPath);
  const result = occt.ReadStepFile(stepBytes, { linearUnit });

  if (!result.success || !Array.isArray(result.meshes) || result.meshes.length === 0) {
    console.error("STEP tessellation produced no valid meshes");
    process.exit(1);
  }

  let totalVertices = 0;
  let totalTriangles = 0;
  const minAll = [Infinity, Infinity, Infinity];
  const maxAll = [-Infinity, -Infinity, -Infinity];

  const meshes = result.meshes.map((m, idx) => {
    const positions = Array.from(m.attributes.position.array);
    const normals = m.attributes.normal ? Array.from(m.attributes.normal.array) : null;
    const indices = m.index ? Array.from(m.index.array) : null;

    const vCount = Math.floor(positions.length / 3);
    const tCount = indices ? Math.floor(indices.length / 3) : 0;
    totalVertices += vCount;
    totalTriangles += tCount;

    for (let i = 0; i < positions.length; i += 3) {
      for (let a = 0; a < 3; a++) {
        minAll[a] = Math.min(minAll[a], positions[i + a]);
        maxAll[a] = Math.max(maxAll[a], positions[i + a]);
      }
    }

    return {
      id: `mesh_${idx}`,
      name: m.name || `component_${idx}`,
      color: m.color
        ? `rgb(${Math.round(m.color[0] * 255)}, ${Math.round(m.color[1] * 255)}, ${Math.round(m.color[2] * 255)})`
        : "#64748b",
      positions,
      normals,
      indices,
      bounds: m.bounds || null,
      vertices: vCount,
      triangles: tCount,
    };
  });

  fs.mkdirSync(path.dirname(outputPath), { recursive: true });
  fs.writeFileSync(
    outputPath,
    JSON.stringify({
      schema_version: "1.0.0",
      source: path.basename(inputPath),
      unit: linearUnit,
      coordinate_convention: "SolidWorks Canonical (X: conveyor, Y: up, Z: cross-line)",
      mesh_count: meshes.length,
      total_vertices: totalVertices,
      total_triangles: totalTriangles,
      bounds_min: minAll,
      bounds_max: maxAll,
      meshes,
    })
  );

  console.log(
    JSON.stringify({
      success: true,
      mesh_count: meshes.length,
      total_vertices: totalVertices,
      total_triangles: totalTriangles,
      bounds_min: minAll,
      bounds_max: maxAll,
    })
  );
}

main().catch((err) => {
  console.error(err?.stack || String(err));
  process.exit(1);
});
