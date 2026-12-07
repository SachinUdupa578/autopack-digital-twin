import fs from "node:fs";
import path from "node:path";
import occtImportJs from "@sunbox/occt-import-js";

async function main() {
    console.log("Reading occt-import-js wasm...");
    const wasmBinary = fs.readFileSync(new URL("./occt-import-js.wasm", import.meta.resolve("@sunbox/occt-import-js")));
    const occt = await occtImportJs({ wasmBinary });
    
    console.log("Reading factory-assembly.step...");
    const file = fs.readFileSync("./cad/factory-assembly.step");
    const result = occt.ReadStepFile(file, { linearUnit: "millimeter" });

    if (!result.success) throw new Error("STEP parse failed");

    console.log(`Extracted ${result.meshes.length} real 3D meshes from STEP.`);

    const meshes = result.meshes.map((m, idx) => {
        let defaultColor = "#64748b";
        if (m.name.includes("Storage")) defaultColor = "#3b82f6";
        else if (m.name.includes("Dispenser")) defaultColor = "#eab308";
        else if (m.name.includes("Belt") || m.name.includes("Conveyer")) defaultColor = "#1e293b";
        else if (m.name.includes("Roller")) defaultColor = "#94a3b8";

        return {
            id: `mesh_${idx}`,
            name: m.name,
            color: m.color ? `rgb(${Math.round(m.color[0]*255)}, ${Math.round(m.color[1]*255)}, ${Math.round(m.color[2]*255)})` : defaultColor,
            positions: Array.from(m.attributes.position.array),
            normals: m.attributes.normal ? Array.from(m.attributes.normal.array) : null,
            indices: m.index ? Array.from(m.index.array) : null,
            bounds: m.bounds
        };
    });

    const outDir = "./cad/scenes";
    if (!fs.existsSync(outDir)) fs.mkdirSync(outDir, { recursive: true });

    const outputPath = path.join(outDir, "factory-real-geometry.json");
    fs.writeFileSync(outputPath, JSON.stringify({
        schema_version: "1.0.0",
        source: "factory-assembly.step",
        mesh_count: meshes.length,
        meshes: meshes
    }));

    console.log(`Successfully wrote ${outputPath} with ${meshes.length} meshes.`);
}

main().catch(err => {
    console.error(err);
    process.exit(1);
});
