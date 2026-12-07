import fs from "node:fs";
import path from "node:path";
import occtImportJs from "@sunbox/occt-import-js";

const wasmBinary = fs.readFileSync(
    new URL("./occt-import-js.wasm", import.meta.resolve("@sunbox/occt-import-js"))
);

const occt = await occtImportJs({ wasmBinary });
const file = fs.readFileSync("./cad/factory-assembly.step");
const result = occt.ReadStepFile(file, { linearUnit: "millimeter" });

if (!result.success) throw new Error("STEP import failed.");

console.log(`Exporting scene models from ${result.meshes.length} STEP meshes...`);

// 1. Detailed Production Model
const detailedComponents = result.meshes.map((mesh, index) => {
    const p = mesh.attributes.position.array;
    const min = [Infinity, Infinity, Infinity];
    const max = [-Infinity, -Infinity, -Infinity];

    for (let i = 0; i < p.length; i += 3) {
        for (let a = 0; a < 3; a++) {
            min[a] = Math.min(min[a], p[i + a]);
            max[a] = Math.max(max[a], p[i + a]);
        }
    }

    const center = min.map((v, i) => Number(((v + max[i]) / 2).toFixed(3)));
    const size = min.map((v, i) => Number((max[i] - v).toFixed(3)));

    let color = "#64748b"; // default slate
    if (mesh.name.includes("Storage")) color = "#3b82f6";
    else if (mesh.name.includes("Dispenser")) color = "#eab308";
    else if (mesh.name.includes("Belt") || mesh.name.includes("Conveyer")) color = "#1e293b";
    else if (mesh.name.includes("Roller")) color = "#94a3b8";

    return {
        id: `comp-${index}-${mesh.name.toLowerCase().replace(/[^a-z0-9]/g, "-")}`,
        name: mesh.name,
        mesh_index: index,
        center_mm: center,
        size_mm: size,
        bounds_mm: { min, max },
        color,
        triangles: mesh.index ? mesh.index.array.length / 3 : 0,
        vertices: p.length / 3,
        // Approximate bounding geometry representation for Three.js rendering
        geometry_type: mesh.name.includes("Roller") ? "cylinder" : "box",
    };
});

const detailedScene = {
    schema_version: "1.0.0",
    model_type: "Detailed Production Model",
    canonical_coordinates: "SolidWorks (X: conveyor, Y: height, Z: depth)",
    bounds_mm: { min: [-81, -46, -128], max: [156.364, 80, 34] },
    component_count: detailedComponents.length,
    components: detailedComponents,
    camera_presets: {
        factory_overview: { position: [40, 200, 220], target: [37, 17, -47], fov: 45 },
        line1_close: { position: [0, 80, 100], target: [0, 10, 10], fov: 35 },
        line2_close: { position: [0, 80, 40], target: [0, 10, -47], fov: 35 },
        line3_close: { position: [0, 80, -20], target: [0, 10, -104], fov: 35 },
        filling_station_close: { position: [-20, 60, 40], target: [-20, 25, 10], fov: 30 }
    }
};

// 2. Lightweight Digital Twin Model
const digitalTwinScene = {
    schema_version: "1.0.0",
    model_type: "Lightweight Digital Twin Model",
    canonical_coordinates: "SolidWorks (X: conveyor, Y: height, Z: depth)",
    lines: [
        { line_id: 1, z_center: 10, color: "#3b82f6", bounds: [-81, -12, 0, 81, 0, 20] },
        { line_id: 2, z_center: -47, color: "#6366f1", bounds: [-81, -12, -57, 81, 0, -37] },
        { line_id: 3, z_center: -104, color: "#8b5cf6", bounds: [-81, -12, -114, 81, 0, -94] },
    ],
    hoppers: [
        { id: "hopper-L1-P1", line: 1, pos: 1, product: "P1", color: "#ef4444", center: [-60, 60, 10] },
        { id: "hopper-L1-P2", line: 1, pos: 2, product: "P2", color: "#eab308", center: [-20, 60, 10] },
        { id: "hopper-L1-P3", line: 1, pos: 3, product: "P3", color: "#3b82f6", center: [20, 60, 10] },
        { id: "hopper-L1-P4", line: 1, pos: 4, product: "P4", color: "#22c55e", center: [60, 60, 10] },

        { id: "hopper-L2-P1", line: 2, pos: 1, product: "P1", color: "#ef4444", center: [-60, 60, -47] },
        { id: "hopper-L2-P2", line: 2, pos: 2, product: "P2", color: "#eab308", center: [-20, 60, -47] },
        { id: "hopper-L2-P3", line: 2, pos: 3, product: "P3", color: "#3b82f6", center: [20, 60, -47] },
        { id: "hopper-L2-P4", line: 2, pos: 4, product: "P4", color: "#22c55e", center: [60, 60, -47] },

        { id: "hopper-L3-P1", line: 3, pos: 1, product: "P1", color: "#ef4444", center: [-60, 60, -104] },
        { id: "hopper-L3-P2", line: 3, pos: 2, product: "P2", color: "#eab308", center: [-20, 60, -104] },
        { id: "hopper-L3-P3", line: 3, pos: 3, product: "P3", color: "#3b82f6", center: [20, 60, -104] },
        { id: "hopper-L3-P4", line: 3, pos: 4, product: "P4", color: "#22c55e", center: [60, 60, -104] },
    ],
    conveyors: [
        { id: "line-1-belt", from: [-81, -6, 10], to: [81, -6, 10], width: 20 },
        { id: "line-2-belt", from: [-81, -6, -47], to: [81, -6, -47], width: 20 },
        { id: "line-3-belt", from: [-81, -6, -104], to: [81, -6, -104], width: 20 },
        { id: "return-belt", from: [-5, -39, 10], to: [156, -39, -104], width: 20 },
    ]
};

// Write both scene files
const scenesDir = "./cad/scenes";
if (!fs.existsSync(scenesDir)) fs.mkdirSync(scenesDir, { recursive: true });

fs.writeFileSync(path.join(scenesDir, "detailed-production-model.json"), JSON.stringify(detailedScene, null, 2));
fs.writeFileSync(path.join(scenesDir, "digital-twin-model.json"), JSON.stringify(digitalTwinScene, null, 2));

console.log("Successfully generated:");
console.log(` - ${path.join(scenesDir, "detailed-production-model.json")} (${detailedComponents.length} components)`);
console.log(` - ${path.join(scenesDir, "digital-twin-model.json")} (3 lines, 12 hoppers)`);
