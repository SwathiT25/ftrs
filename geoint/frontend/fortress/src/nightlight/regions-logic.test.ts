import assert from "node:assert/strict";
import { test } from "node:test";
import type { RegionRow } from "./api";
import { addedBy, halfWidthKm, isBox, isCircle, matchRegion, regionShape, whereText } from "./regions-logic";

const box = (lat: number, lon: number, km: number): GeoJSON.Polygon => {
  const dlat = km / 111.32, dlon = km / (111.32 * Math.cos((lat * Math.PI) / 180));
  return { type: "Polygon", coordinates: [[[lon - dlon, lat - dlat], [lon + dlon, lat - dlat], [lon + dlon, lat + dlat], [lon - dlon, lat + dlat], [lon - dlon, lat - dlat]]] };
};
const circle = (lat: number, lon: number, km: number, n = 36): GeoJSON.Polygon => {
  const dlat = km / 111.32, dlon = km / (111.32 * Math.cos((lat * Math.PI) / 180));
  const pts: [number, number][] = Array.from({ length: n }, (_, i) => {
    const a = (2 * Math.PI * i) / n;
    return [lon + dlon * Math.cos(a), lat + dlat * Math.sin(a)];
  });
  pts.push(pts[0]);
  return { type: "Polygon", coordinates: [pts] };
};
const row = (over: Partial<RegionRow> = {}): RegionRow => ({ region_id: 7, name: "Korla-1", kind: "preset", lat: 41.6376, lon: 86.3461, watched: false, geometry: box(41.6376, 86.3461, 20), latest: null, ...over });

test("a square is a box, a triangle is not", () => {
  assert.equal(isBox(box(10, 20, 5)), true);
  assert.equal(isBox({ type: "Polygon", coordinates: [[[0, 0], [1, 0], [0.5, 1], [0, 0]]] }), false);
});
test("circle and point geometries are classified cleanly", () => {
  assert.equal(isCircle(circle(28.6, 77.2, 10)), true);
  assert.equal(isCircle(box(28.6, 77.2, 10)), false);
  assert.equal(regionShape(row({ lat: 28.6, lon: 77.2, geometry: circle(28.6, 77.2, 10) })), "circle");
  assert.equal(regionShape(row({ lat: 28.6, lon: 77.2, geometry: circle(28.6, 77.2, 0.25) })), "point");
  assert.equal(regionShape(row({ geometry: { type: "Polygon", coordinates: [[[0, 0], [1, 0], [0.5, 1], [0, 0]]] } })), "drawn");
});
test("half-width comes back as typed", () => assert.ok(Math.abs(halfWidthKm(row()) - 20) < 0.01));
test("where text shows hemisphere letters and the shape/radius", () => {
  assert.equal(whereText(row()), "41.6376°N, 86.3461°E · ±20 km");
  assert.equal(whereText(row({ lat: -12.5, lon: -45.25, geometry: box(-12.5, -45.25, 5) })), "12.5000°S, 45.2500°W · ±5 km");
  assert.equal(whereText(row({ lat: 28.6, lon: 77.2, geometry: circle(28.6, 77.2, 0.25) })), "28.6000°N, 77.2000°E · point (~0.5 km)");
  assert.equal(whereText(row({ lat: 28.6, lon: 77.2, geometry: circle(28.6, 77.2, 10) })), "28.6000°N, 77.2000°E · 10 km circle");
});
test("search by name or number", () => {
  assert.equal(matchRegion(row(), "korla"), true);
  assert.equal(matchRegion(row(), "#7"), true);
  assert.equal(matchRegion(row(), "8"), false);
  assert.equal(matchRegion(row(), ""), true);
});
test("added by", () => {
  assert.equal(addedBy(row()), "JPSS preset");
  assert.equal(addedBy(row({ kind: "drawn", created_by: "user:a@b.c" })), "a@b.c");
});
