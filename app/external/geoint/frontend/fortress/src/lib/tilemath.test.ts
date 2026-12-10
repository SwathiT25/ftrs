import assert from "node:assert/strict";
import { test } from "node:test";
import { lonLatToTile, runsToPolygons, tileBounds, tileSquaresInView } from "./tilemath";

test("a tile's centre maps back to the same tile (the Peshawar sample of the original pipeline)", () => {
  const b = tileBounds(22896, 13092);
  const t = lonLatToTile((b.west + b.east) / 2, (b.north + b.south) / 2);
  assert.deepEqual([Math.floor(t.x), Math.floor(t.y)], [22896, 13092]);
  assert.ok(b.west < b.east && b.south < b.north && b.north > 33 && b.north < 35);
});
test("a run becomes one rectangle spanning all its tiles", () => {
  const poly = runsToPolygons([[13092, 22896, 22899]]);
  const ring = poly.features[0].geometry.coordinates[0];
  const first = tileBounds(22896, 13092), last = tileBounds(22899, 13092);
  assert.equal(ring[0][0], first.west);
  assert.equal(ring[1][0], last.east);
  assert.equal(poly.features[0].properties?.tiles, 4);
  assert.equal(ring.length, 5);
});

test("every tile in view becomes its own box with four sides, and tiles outside the view are left out", () => {
  const a = tileBounds(22896, 13092), b = tileBounds(22899, 13093);
  const view = { west: a.west + 1e-6, north: a.north - 1e-6, east: b.east - 1e-6, south: b.south + 1e-6 };      // tiles x 22896-22899, rows 13092-13093
  const runs = [[13092, 22890, 22905], [13093, 22896, 22899], [13200, 22896, 22899]] as const;
  const squares = tileSquaresInView(runs, view)!;
  assert.equal(squares.features.length, 6 + 4);                      // row 13092: x 22895-22900 (a one-tile margin around the view); row 13093: 4; row 13200 is far away
  for (const f of squares.features) {
    const ring = f.geometry.coordinates[0];
    assert.equal(ring.length, 5);                                    // four corners, closed: all four sides are drawn
    assert.deepEqual(ring[0], ring[4]);
  }
  const one = tileSquaresInView([[13092, 22896, 22896]], view)!.features[0].geometry.coordinates[0];
  assert.deepEqual(one[0], [a.west, a.north]);
  assert.deepEqual(one[2], [tileBounds(22896, 13092).east, tileBounds(22896, 13092).south]);
});
test("too many tiles for the view means nothing is drawn (zoomed out too far)", () => {
  const view = { west: 70, south: 8, east: 98, north: 36 };
  assert.equal(tileSquaresInView([[13000, 20000, 40000]], view, 1000), null);
});
