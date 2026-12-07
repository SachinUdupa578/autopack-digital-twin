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

function inspect(mesh) {
    const p = mesh.attributes.position.array;
    const min = [Infinity, Infinity, Infinity];
    const max = [-Infinity, -Infinity, -Infinity];
    const vertices = [];

    for (let i = 0; i < p.length; i += 3) {
        const point = [p[i], p[i + 1], p[i + 2]];
        vertices.push(point);

        for (let a = 0; a < 3; a++) {
            min[a] = Math.min(min[a], point[a]);
            max[a] = Math.max(max[a], point[a]);
        }
    }

    const center = min.map((v, i) =>
        Number(((v + max[i]) / 2).toFixed(3))
    );

    const normalized = vertices
        .map(v => v.map(n => Math.round(n * 1000)).join(","))
        .sort()
        .join(";");

    const geometryHash = crypto
        .createHash("sha256")
        .update(normalized)
        .digest("hex")
        .slice(0, 12);

    return { center, geometryHash };
}

const targets = ["Storage", "Dispenser", "Chute"];
const rows = result.meshes
    .map((mesh, index) => {
        if (!targets.includes(mesh.name)) return null;

        return {
            index,
            component: mesh.name,
            ...inspect(mesh)
        };
    })
    .filter(Boolean);

const groups = Map.groupBy(
    rows,
    r => `${r.component}|${r.center.join(",")}`
);

console.log("\n===== COINCIDENT COMPONENT INSTANCES =====");

for (const [key, instances] of groups) {
    if (instances.length < 2) continue;

    console.log({
        component: instances[0].component,
        center: instances[0].center,
        instanceIndices: instances.map(r => r.index),
        geometryHashes: instances.map(r => r.geometryHash),
        identicalGeometry: new Set(instances.map(r => r.geometryHash)).size === 1
    });
}
