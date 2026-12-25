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
