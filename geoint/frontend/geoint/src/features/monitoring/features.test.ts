import assert from "node:assert/strict";
import { test } from "node:test";
import { ALL_FEATURES, FEATURE_PERMISSION, TOOL_ENTRIES, enabledFeatures, featureAllowed, hasAnyFeature, menuEntries, toolIds, toolMenu } from "./features";

const allow = () => true;
const onlyCompare = (p: string) => p === "geoint.changes.compare";

test("each feature needs the core permissions of what it does (measuring needs none; drawing/uploading an area saves a place AND scans it)", () => {
  assert.deepEqual(FEATURE_PERMISSION, {
    measure: null,
    "cd-polygon": ["geoint.changes.compare"],
    "cd-geojson": ["geoint.changes.compare"],
    "cd-pictures": ["geoint.changes.compare"],
    "cd-history": ["geoint.changes.compare"],
    "scan-history": ["geoint.imagery.view"],
  });
  assert.deepEqual([...ALL_FEATURES], ["measure", "cd-polygon", "cd-geojson", "cd-pictures", "cd-history", "scan-history"]);
  assert.ok(TOOL_ENTRIES.every((e) => ALL_FEATURES.includes(e.feature) && e.hint.length > 20 && e.label.length > 5));
});

test("Tools holds ONLY Measure; the three change-detection types are in Processing, and scan history is not a menu item", () => {
  assert.deepEqual(toolIds(toolMenu(ALL_FEATURES, allow)), ["measure-distance", "measure-area"]);
  assert.deepEqual(menuEntries("processing", ALL_FEATURES, allow).map((e) => e.id), ["cd-polygon", "cd-geojson", "cd-pictures", "cd-history"]);
  assert.deepEqual(menuEntries("processing", ALL_FEATURES, allow).map((e) => e.label), ["Draw a polygon…", "Upload GeoJSON…", "Upload past and present pictures…", "History of this session…"]);
  assert.ok(!TOOL_ENTRIES.some((e) => e.feature === "scan-history"));
});

test("when the Processing menu is not shown, the change-detection types fall back into Tools so they stay reachable", () => {
  const fallback = toolIds(toolMenu(ALL_FEATURES, allow, { processing: false }));
  assert.deepEqual(fallback, ["measure-distance", "measure-area", "cd-polygon", "cd-geojson", "cd-pictures", "cd-history"]);
});

test("the comparison permission gates the four Processing tools; no session shows all", () => {
  assert.equal(featureAllowed("cd-polygon", null), true);
  assert.equal(featureAllowed("cd-polygon", onlyCompare), true);                                  // the one comparison permission is enough (the User role holds it)
  assert.equal(featureAllowed("cd-polygon", (p) => p === "geoint.scan.run" || p === "geoint.locations.create"), false);   // scan / add-place rights alone do not open it
  assert.equal(featureAllowed("cd-polygon", allow), true);
  assert.deepEqual(menuEntries("processing", ALL_FEATURES, onlyCompare).map((e) => e.id), ["cd-polygon", "cd-geojson", "cd-pictures", "cd-history"]);
  assert.deepEqual(menuEntries("processing", ALL_FEATURES, () => false), []);
  assert.deepEqual(toolIds(toolMenu(ALL_FEATURES, () => false)), ["measure-distance", "measure-area"]);
});

test("nothing appears without features, and unknown names (including the retired ones) are ignored", () => {
  assert.equal(toolMenu(undefined, allow), null);
  assert.equal(toolMenu([], allow), null);
  assert.equal(hasAnyFeature(["nope", "area-drawing", "compare-without-position"]), false);
  assert.deepEqual(enabledFeatures(["nope", "measure", "measure"]), ["measure"]);
  assert.deepEqual(menuEntries("processing", undefined, allow), []);
});
