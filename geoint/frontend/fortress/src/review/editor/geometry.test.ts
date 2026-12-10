import assert from "node:assert/strict";
import { test } from "node:test";
import type { AreaGeometry } from "../types";
import { areaSqM, containsPoint, insertVertex, merge, midpoints, moveVertex, polygonFromPoints, problemWith, rectangle, removeVertex, sameShape, vertexRefs } from "./geometry";

const square = (x: number, y: number, s = 0.001): AreaGeometry => ({ type: "Polygon", coordinates: [[[x, y], [x + s, y], [x + s, y + s], [x, y + s], [x, y]]] });

test("a polygon has one corner per point and a middle on every edge", () => {
  const g = square(78, 30);
  assert.equal(vertexRefs(g).length, 4);
  assert.equal(midpoints(g).length, 4);
});

test("moving, adding and removing a corner keeps the ring closed", () => {
  let g = square(78, 30);
  g = moveVertex(g, { poly: 0, ring: 0, idx: 2 }, [78.002, 30.002]);
  const ring = (g as { coordinates: number[][][] }).coordinates[0];
  assert.deepEqual(ring[2], [78.002, 30.002]);
  assert.deepEqual(ring[0], ring[ring.length - 1]);
  g = insertVertex(g, { poly: 0, ring: 0, idx: 0 }, [78.0005, 30]);
  assert.equal(vertexRefs(g).length, 5);
  const smaller = removeVertex(g, { poly: 0, ring: 0, idx: 1 });
  assert.ok(smaller && vertexRefs(smaller).length === 4);
  const triangle = polygonFromPoints([[0, 0], [1, 0], [0, 1]])!;
  assert.equal(removeVertex(triangle, { poly: 0, ring: 0, idx: 0 }), null);       // a ring keeps three corners
});

test("a drawn shape is made counter-clockwise and a rectangle needs two different corners", () => {
  const cw = polygonFromPoints([[0, 0], [0, 1], [1, 1], [1, 0]])!;
  const ring = (cw as { coordinates: number[][][] }).coordinates[0];
  const signed = ring.slice(0, -1).reduce((s, p, i) => s + p[0] * ring[i + 1][1] - ring[i + 1][0] * p[1], 0);
  assert.ok(signed > 0);
  assert.equal(rectangle([1, 1], [1, 2]), null);
  assert.ok(rectangle([78, 30], [78.001, 30.001]));
  assert.equal(polygonFromPoints([[0, 0], [1, 1]]), null);
});

test("a bow-tie and a speck are refused with a reason, a proper shape is fine", () => {
  const bow: AreaGeometry = { type: "Polygon", coordinates: [[[0, 0], [1, 1], [1, 0], [0, 1], [0, 0]]] };
  assert.match(problemWith(bow) ?? "", /crosses itself/);
  assert.match(problemWith(square(78, 30, 0.0000001)) ?? "", /too small/);
  assert.equal(problemWith(square(78, 30)), null);
});

test("areas, point tests and merging", () => {
  const g = square(78, 30);
  assert.ok(areaSqM(g) > 8000 && areaSqM(g) < 12000);          // about 100 m × 100 m
  assert.ok(containsPoint(g, [78.0005, 30.0005]) && !containsPoint(g, [78.01, 30.01]));
  const m = merge([square(78, 30), square(78.0005, 30)])!;
  assert.equal(m.type, "Polygon");
  assert.ok(areaSqM(m) > areaSqM(g));
  assert.ok(sameShape(g, JSON.parse(JSON.stringify(g))) && !sameShape(g, square(79, 30)));
});
