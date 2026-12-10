import assert from "node:assert/strict";
import { readdirSync, readFileSync, statSync } from "node:fs";
import path from "node:path";
import { test } from "node:test";
import { fileURLToPath } from "node:url";

/**
 * Architecture boundaries of the frontend tree (frontend/geoint = the shell, frontend/<customer> = a customer UI):
 *  - the shell never imports a customer directly (only through the `@customer/active` alias, resolved at build time);
 *  - a customer imports the shell only through `@app/*` and the shared `@geoint/*` packages, never by relative path.
 */
const here = path.dirname(fileURLToPath(import.meta.url));
const frontendRoot = path.resolve(here, "../../..");
const shellSrc = path.resolve(here, "..");

function walk(dir: string, out: string[] = []): string[] {
  for (const name of readdirSync(dir)) {
    if (name === "node_modules" || name === "dist") continue;
    const full = path.join(dir, name);
    if (statSync(full).isDirectory()) walk(full, out);
    else if (/\.(ts|tsx)$/.test(name) && !/\.test\.tsx?$/.test(name)) out.push(full);
  }
  return out;
}

function importsOf(file: string): string[] {
  const src = readFileSync(file, "utf8");
  const found: string[] = [];
  for (const m of src.matchAll(/(?:import|export)\s[^"']*?from\s*["']([^"']+)["']|import\(\s*["']([^"']+)["']\s*\)/g)) found.push(m[1] ?? m[2]);
  return found;
}

function isCustomerUi(dir: string): boolean {
  try {
    const pkg = JSON.parse(readFileSync(path.join(frontendRoot, dir, "package.json"), "utf8"));
    return String(pkg.name ?? "").startsWith("@customer/") && statSync(path.join(frontendRoot, dir, "src")).isDirectory();
  } catch {
    return false;
  }
}

const customers = readdirSync(frontendRoot).filter(isCustomerUi);

test("at least one customer UI exists next to the shell", () => {
  assert.ok(customers.length >= 1);
});

test("the shell never imports a customer package directly", () => {
  const bad: string[] = [];
  for (const file of walk(shellSrc)) {
    for (const spec of importsOf(file)) {
      if (spec === "@customer/active") continue;
      if (spec.startsWith("@customer/") || customers.some((c) => spec.includes(`/${c}/src`) || spec.startsWith(`../../${c}/`))) bad.push(`${path.relative(shellSrc, file)} -> ${spec}`);
    }
  }
  assert.deepEqual(bad, []);
});

test("customers reach the shell only through @app/* and @geoint/*", () => {
  const bad: string[] = [];
  for (const c of customers) {
    const root = path.join(frontendRoot, c, "src");
    for (const file of walk(root)) {
      for (const spec of importsOf(file)) {
        if (!spec.startsWith(".")) continue;
        const target = path.resolve(path.dirname(file), spec);
        if (!target.startsWith(root + path.sep) && target !== root) bad.push(`${c}/${path.relative(root, file)} -> ${spec}`);
      }
    }
  }
  assert.deepEqual(bad, []);
});
