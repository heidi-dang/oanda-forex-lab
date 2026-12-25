import { readdir, readFile, writeFile } from "node:fs/promises";
import path from "node:path";
import { fileURLToPath } from "node:url";

const packageDirectory = path.dirname(fileURLToPath(import.meta.url));
const generatedDirectories = [
  path.resolve(packageDirectory, "../api-client-react/src/generated"),
  path.resolve(packageDirectory, "../api-zod/src/generated"),
];

async function normalizeDirectory(directory) {
  for (const entry of await readdir(directory, { withFileTypes: true })) {
    const entryPath = path.join(directory, entry.name);
    if (entry.isDirectory()) {
      await normalizeDirectory(entryPath);
      continue;
    }
    if (!entry.isFile() || !entry.name.endsWith(".ts")) continue;

    const source = await readFile(entryPath, "utf8");
    const normalized = `${source.replace(/\n+$/u, "")}\n`;
    if (normalized !== source) await writeFile(entryPath, normalized);
  }
}

for (const directory of generatedDirectories) {
  await normalizeDirectory(directory);
}

const zodDirectory = generatedDirectories[1];
const apiPath = path.join(zodDirectory, "api.ts");
const typesIndexPath = path.join(zodDirectory, "types", "index.ts");
const generatedApi = await readFile(apiPath, "utf8");
let typesIndex = await readFile(typesIndexPath, "utf8");
const typeFiles = await readdir(path.join(zodDirectory, "types"));
for (const file of typeFiles) {
  if (!file.endsWith("Params.ts") || file === "index.ts") continue;
  const source = await readFile(path.join(zodDirectory, "types", file), "utf8");
  const typeName = source.match(/export type (\w+) =/u)?.[1];
  if (!typeName || !generatedApi.includes(`export const ${typeName} =`)) continue;
  const moduleName = file.slice(0, -3);
  const exportLine = `export * from './${moduleName}';`;
  typesIndex = typesIndex.replace(
    exportLine,
    `export type { ${typeName} as ${typeName}QueryParams } from './${moduleName}';`,
  );
}
await writeFile(typesIndexPath, typesIndex);
