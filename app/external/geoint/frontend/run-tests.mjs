import { readdir } from "node:fs/promises";
import { spawnSync } from "node:child_process";
import { fileURLToPath } from "node:url";
import path from "node:path";

const repositoryRoot = path.resolve(path.dirname(fileURLToPath(import.meta.url)), "..");
const testRoots = ["frontend/geoint", "frontend/fortress"];
const testFiles = [];

async function collect(directory) {
  for (const entry of await readdir(path.join(repositoryRoot, directory), { withFileTypes: true })) {
    const relative = path.join(directory, entry.name);
    if (entry.isDirectory()) {
      if (entry.name !== "node_modules" && entry.name !== "dist" && entry.name !== "build") {
        await collect(relative);
      }
    } else if (entry.isFile() && /\.test\.(?:[cm]?js|tsx?)$/.test(entry.name)) {
      testFiles.push(relative);
    }
  }
}

for (const root of testRoots) await collect(root);
testFiles.sort();
if (!testFiles.length) {
  console.error("No frontend test files were found.");
  process.exitCode = 1;
} else {
  console.log(`Running ${testFiles.length} frontend test files.`);
  const result = spawnSync(process.execPath, ["--import", "tsx", "--test", ...testFiles], {
    cwd: repositoryRoot,
    stdio: "inherit",
    // The customer UI imports GeoInt through the `@app/*` alias; tsx reads it from this tsconfig (Vite does the same at build time).
    env: { ...process.env, TSX_TSCONFIG_PATH: path.join(repositoryRoot, "frontend/geoint/tsconfig.json") },
  });
  if (result.error) throw result.error;
  process.exitCode = result.status ?? 1;
}
