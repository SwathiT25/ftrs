import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import path from "node:path";
import { test } from "node:test";

const profile = JSON.parse(readFileSync(path.resolve(import.meta.dirname, "../admin-profile.json"), "utf8"));
const index = readFileSync(path.resolve(import.meta.dirname, "index.ts"), "utf8");

test("Fortress shows the GeoInt menu bar with only Processing (and the Tools menu); every other GeoInt menu is hidden", () => {
  assert.match(index, /gisMenus:\s*true/);
  for (const shown of ["processing"]) assert.ok(!profile.hiddenMenus.includes(shown), shown);
  for (const hidden of ["project", "edit", "view", "addData", "controls", "plugins", "help"]) assert.ok(profile.hiddenMenus.includes(hidden), hidden);
});

test("Processing keeps only Change detection; Add data hides every file/web source and Imagery sources", () => {
  assert.ok(!profile.hiddenMenuItems.includes("processing.changeDetection"));
  assert.ok(profile.hiddenMenuItems.includes("processing.vector") && profile.hiddenMenuItems.includes("processing.stitching"));
  assert.ok(profile.hiddenDataSources.includes("vector") && profile.hiddenDataSources.includes("imagery-sources"));
  assert.equal(profile.lock, true);
});
