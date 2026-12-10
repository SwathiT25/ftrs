import assert from "node:assert/strict";
import { test } from "node:test";
import { parseCoordinateLines, parseCoordinates, parseCoordinatesFull } from "./coordinates";

// ---------------------------------------------------------------------------
// parseCoordinates / parseCoordinatesFull — DD (backward compat)
// ---------------------------------------------------------------------------
test("accepts comma, space and semicolon separated DD pairs", () => {
  for (const t of ["34.65, 78.59", "34.65 78.59", " 34.65;78.59 ", "34.65,78.59"]) assert.deepEqual(parseCoordinates(t), { lat: 34.65, lon: 78.59 });
});
test("accepts negatives and the exact limits", () => {
  assert.deepEqual(parseCoordinates("-90, -180"), { lat: -90, lon: -180 });
  assert.deepEqual(parseCoordinates("90,180"), { lat: 90, lon: 180 });
});
test("explains what is wrong (DD)", () => {
  assert.match((parseCoordinates("34.65") as { error: string }).error, /latitude and longitude/i);
  assert.match((parseCoordinates("a, b") as { error: string }).error, /parse/i);
  assert.match((parseCoordinates("95, 10") as { error: string }).error, /Latitude/);
  assert.match((parseCoordinates("10, 200") as { error: string }).error, /Longitude/);
});

// ---------------------------------------------------------------------------
// parseCoordinatesFull — DMS format
// ---------------------------------------------------------------------------
test("DMS: 40° 42′ 46″ N, 74° 00′ 21″ W", () => {
  const r = parseCoordinatesFull("40° 42′ 46″ N, 74° 00′ 21″ W");
  assert.ok(!("error" in r), `unexpected error: ${"error" in r ? r.error : ""}`);
  if (!("error" in r)) {
    assert.ok(Math.abs(r.lat - 40.71278) < 0.0001, `lat=${r.lat}`);
    assert.ok(Math.abs(r.lon - -74.00583) < 0.0001, `lon=${r.lon}`);
  }
});
test("DMS: ASCII apostrophe/quote fallback 34° 38' 46\" N, 78° 35' 24\" E", () => {
  const r = parseCoordinatesFull("34° 38' 46\" N, 78° 35' 24\" E");
  assert.ok(!("error" in r));
  if (!("error" in r)) {
    assert.ok(Math.abs(r.lat - 34.6461) < 0.001, `lat=${r.lat}`);
    assert.ok(Math.abs(r.lon - 78.5900) < 0.001, `lon=${r.lon}`);
  }
});
test("DMS: southern/western hemispheres", () => {
  const r = parseCoordinatesFull("33° 52' 0\" S, 151° 12' 33\" E");
  assert.ok(!("error" in r));
  if (!("error" in r)) {
    assert.ok(r.lat < 0, `expected negative lat, got ${r.lat}`);
    assert.ok(r.lon > 0);
  }
});

// ---------------------------------------------------------------------------
// parseCoordinatesFull — DDM format
// ---------------------------------------------------------------------------
test("DDM: 40° 42.767′ N, 74° 00.350′ W", () => {
  const r = parseCoordinatesFull("40° 42.767' N, 74° 00.350' W");
  assert.ok(!("error" in r), `unexpected error: ${"error" in r ? r.error : ""}`);
  if (!("error" in r)) {
    assert.ok(Math.abs(r.lat - 40.71278) < 0.001, `lat=${r.lat}`);
    assert.ok(Math.abs(r.lon - -74.00583) < 0.001, `lon=${r.lon}`);
  }
});
test("DDM: integer degrees with decimal minutes", () => {
  const r = parseCoordinatesFull("34° 38.767' N, 78° 35.4' E");
  assert.ok(!("error" in r));
  if (!("error" in r)) {
    assert.ok(r.lat > 34 && r.lat < 35);
    assert.ok(r.lon > 78 && r.lon < 79);
  }
});

// ---------------------------------------------------------------------------
// parseCoordinatesFull — DD with degree symbol and hemisphere
// ---------------------------------------------------------------------------
test("DD with degree symbol: 40.7127° N, 74.0058° W", () => {
  const r = parseCoordinatesFull("40.7127° N, 74.0058° W");
  assert.ok(!("error" in r));
  if (!("error" in r)) {
    assert.ok(Math.abs(r.lat - 40.7127) < 0.0001);
    assert.ok(Math.abs(r.lon - -74.0058) < 0.0001);
  }
});
test("DD plain negative: -33.8688, 151.2093", () => {
  const r = parseCoordinatesFull("-33.8688, 151.2093");
  assert.deepEqual(r, { lat: -33.8688, lon: 151.2093 });
});

// ---------------------------------------------------------------------------
// parseCoordinatesFull — error cases
// ---------------------------------------------------------------------------
test("error on single token", () => {
  assert.ok("error" in parseCoordinatesFull("34.65"));
});
test("error on lat out of range", () => {
  const r = parseCoordinatesFull("95, 10");
  assert.ok("error" in r && /Latitude/.test(r.error));
});
test("error on lon out of range", () => {
  const r = parseCoordinatesFull("10, 200");
  assert.ok("error" in r && /Longitude/.test(r.error));
});

// ---------------------------------------------------------------------------
// parseCoordinateLines
// ---------------------------------------------------------------------------
test("coordinate lines: names, optional radius and bare DD pairs", () => {
  const { rows, errors } = parseCoordinateLines("Galwan, 34.75, 78.19\nDepsang; 35.1; 77.9; 1500\n\n34.5 78.2");
  assert.equal(errors.length, 0);
  assert.deepEqual(rows.map((r) => [r.name, r.lat, r.lon, r.radius_m]), [["Galwan", 34.75, 78.19, 3000], ["Depsang", 35.1, 77.9, 1500], ["Point 3", 34.5, 78.2, 3000]]);
});
test("coordinate lines: DMS lat/lon", () => {
  const { rows, errors } = parseCoordinateLines("Galwan, 34° 38' 46\" N, 78° 35' 24\" E");
  assert.equal(errors.length, 0, `errors: ${errors.map((e) => e.error).join("; ")}`);
  assert.equal(rows.length, 1);
  assert.ok(Math.abs(rows[0].lat - 34.6461) < 0.01);
});
test("coordinate lines: every problem is reported with its line", () => {
  const { rows, errors } = parseCoordinateLines("Ok, 30, 78\nBad, 95, 78\nTwo, 1\nOk, 31, 79\nFar, 30, 78, 5");
  assert.deepEqual(rows.map((r) => r.name), ["Ok"]);
  assert.deepEqual(errors.map((e) => e.line), [2, 3, 4, 5]);
  assert.match(errors[0].error, /Latitude/);
  assert.match(errors[2].error, /twice/);
  assert.match(errors[3].error, /Radius/);
});
