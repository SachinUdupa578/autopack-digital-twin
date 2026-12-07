import fs from "node:fs";
import crypto from "node:crypto";
import occtImportJs from "@sunbox/occt-import-js";

const wasmBinary = fs.readFileSync(
    new URL("./occt-import-js.wasm", import.meta.resolve("@sunbox/occt-import-js"))
);

const occt = await occtImportJs({ wasmBinary });
const file = fs.readFileSync("./cad/factory-assembly.step");
const result = occt.ReadStepFile(file, { linearUnit: "millimeter" });

if (!result.success) throw new Error("STEP import failed.");

console.log(`Successfully imported STEP file. Meshes: ${result.meshes.length}`);

// We inspect each mesh and extract coordinates and properties
function inspect(mesh, index) {
    const p = mesh.attributes.position.array;
    const min = [Infinity, Infinity, Infinity];
    const max = [-Infinity, -Infinity, -Infinity];
    let vertexCount = p.length / 3;

    for (let i = 0; i < p.length; i += 3) {
        for (let a = 0; a < 3; a++) {
            min[a] = Math.min(min[a], p[i + a]);
            max[a] = Math.max(max[a], p[i + a]);
        }
    }

    const center = min.map((v, i) => Number(((v + max[i]) / 2).toFixed(3)));
    const size = min.map((v, i) => Number((max[i] - v).toFixed(3)));

    const rawId = `${mesh.name}_${index}_${center.join("_")}`;
    const componentId = `${mesh.name.toLowerCase().replace(/[^a-z0-9]+/g, "-")}-${index}`;

    return {
        index,
        componentId,
        name: mesh.name,
        min,
        max,
        size,
        center,
        triangles: mesh.index ? mesh.index.array.length / 3 : 0,
        vertices: vertexCount
    };
}

const classified = result.meshes.map((mesh, i) => inspect(mesh, i));

// Component role mapping
function determineRole(name) {
    const n = name.toLowerCase();
    if (n.includes("storage")) return "hopper";
    if (n.includes("dispenser") && !n.includes("housing") && !n.includes("shaft")) return "dispenser";
    if (n.includes("dispenser housing")) return "dispenser_housing";
    if (n.includes("dispenser shaft")) return "dispenser_shaft";
    if (n.includes("chute")) return "chute";
    if (n.includes("conveyer") || n.includes("conveyor")) return "conveyor";
    if (n.includes("roller for belt")) return "roller";
    if (n.includes("roller housing")) return "roller_housing";
    if (n.includes("roller shaft")) return "roller_shaft";
    return "structure";
}

// Line assignment based on Z coordinate band
// Line 1: z center around 10
// Line 2: z center around -47
// Line 3: z center around -104
// Shared/Transfer belts: y <= -30 and other coordinates
function determineLine(center) {
    const [x, y, z] = center;
    if (z >= -10 && z <= 30) return 1;
    if (z >= -70 && z <= -25) return 2;
    if (z >= -125 && z <= -85) return 3;
    return "shared";
}

// Hopper position (1..4) based on X coordinate within a line
// x around -60 -> 1 (P1)
// x around -20 -> 2 (P2)
// x around 20 -> 3 (P3)
// x around 60 -> 4 (P4)
function determineHopperPos(center) {
    const [x, y, z] = center;
    if (x <= -40) return { position: 1, product: "P1" };
    if (x > -40 && x <= 0) return { position: 2, product: "P2" };
    if (x > 0 && x <= 40) return { position: 3, product: "P3" };
    return { position: 4, product: "P4" };
}

// Group storages by unique physical center to identify the 12 hoppers
const storageItems = classified.filter(c => c.name === "Storage");
const uniqueStorageCenters = new Map();

for (const s of storageItems) {
    const key = s.center.join(",");
    if (!uniqueStorageCenters.has(key)) {
        uniqueStorageCenters.set(key, []);
    }
    uniqueStorageCenters.get(key).push(s);
}

console.log(`Found ${uniqueStorageCenters.size} unique Storage center locations across ${storageItems.length} instances.`);

// Build final mapping entries
const mappingEntries = classified.map(item => {
    const role = determineRole(item.name);
    const line = determineLine(item.center);
    let hopperInfo = null;
    if (role === "hopper") {
        hopperInfo = determineHopperPos(item.center);
    }

    return {
        cad_hash: crypto.createHash("sha256").update(`${item.name}_${item.index}_${item.center.join(",")}`).digest("hex").slice(0, 16),
        component_id: item.componentId,
        original_name: item.name,
        mesh_index: item.index,
        hierarchy_path: `factory-assembly/${item.name}_${item.index}`,
        transform: {
            translation_mm: item.center,
            rotation: [0, 0, 0, 1],
            scale: [1, 1, 1]
        },
        units: "millimeter",
        dimensions_mm: {
            x: item.size[0],
            y: item.size[1],
            z: item.size[2]
        },
        bounds_mm: {
            min: item.min,
            max: item.max
        },
        proposed_role: role,
        classification_confidence: 1.0,
        proposed_line: line,
        hopper_position: hopperInfo ? hopperInfo.position : null,
        proposed_product_mapping: hopperInfo ? hopperInfo.product : null,
        provenance: "CAD",
        approval_state: "PENDING",
        vertices: item.vertices,
        triangles: item.triangles
    };
});

// Identify the 12 primary hoppers (unique physical locations)
const primaryHoppers = [];
for (let line = 1; line <= 3; line++) {
    for (let pos = 1; pos <= 4; pos++) {
        const prod = `P${pos}`;
        // Find matching entry
        const match = mappingEntries.find(e => 
            e.proposed_role === "hopper" && 
            e.proposed_line === line && 
            e.hopper_position === pos
        );
        if (match) {
            primaryHoppers.push({
                hopper_id: `hopper-L${line}-P${pos}`,
                line,
                position: pos,
                product: prod,
                component_id: match.component_id,
                center_mm: match.transform.translation_mm,
                dimensions_mm: match.dimensions_mm,
                capacity: 294,
                initial_balls: 294,
                status: "READY"
            });
        }
    }
}

const finalMapping = {
    schema_version: "1.0.0",
    generated_at: new Date().toISOString(),
    cad_source: "./cad/factory-assembly.step",
    total_mesh_occurrences: mappingEntries.length,
    assembly_bounds_mm: {
        min: [-81, -46, -128],
        max: [156.364, 80, 34]
    },
    coordinate_convention: "SolidWorks Canonical (Length: mm)",
    primary_hoppers: primaryHoppers,
    components: mappingEntries
};

fs.writeFileSync("./cad/cad_mapping.json", JSON.stringify(finalMapping, null, 2));
console.log(`Saved cad/cad_mapping.json with ${mappingEntries.length} components and ${primaryHoppers.length} primary hoppers.`);
