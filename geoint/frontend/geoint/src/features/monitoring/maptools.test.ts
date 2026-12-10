import assert from "node:assert/strict";
import { test } from "node:test";
import {
  DRAWING_CARD_CLASS, boxPolygon, drawAdd, drawFinish, drawHint, drawMove, isCloseClick, drawStart, drawUndo, fitBounds, flashSchedule, isDoubleClickPart, needsPassword, recordBox, unionBox, validBox,
} from "./maptools";

test("password: only a person limited to a list of places confirms it", () => {
  assert.equal(needsPassword(null), false);
  assert.equal(needsPassword(undefined), false);
  assert.equal(needsPassword({ allowedLocationIds: null }), false);
  assert.equal(needsPassword({ allowedLocationIds: [1, 2] }), true);
  assert.equal(needsPassword({ allowedLocationIds: [] }), true);
});

test("the box to fly to: the upload's bounds or the area's facts.bounds, validated, a tiny one widened", () => {
  assert.deepEqual(validBox([78, 34, 78.1, 34.1]), [78, 34, 78.1, 34.1]);
  for (const bad of [null, [1, 2, 3], [78, 34, 77, 35], [78, 34, 79, 33], [NaN, 1, 2, 3], [-200, 0, 10, 10], [0, 0, 10, 95], "x"]) assert.equal(validBox(bad), null);
  assert.deepEqual(recordBox({ bounds: [78, 34, 78.1, 34.1] }), [78, 34, 78.1, 34.1]);
  assert.deepEqual(recordBox({ facts: { bounds: [1, 2, 3, 4] } }), [1, 2, 3, 4]);
  assert.deepEqual(recordBox({ bounds: "nonsense", facts: { bounds: [1, 2, 3, 4] } }), [1, 2, 3, 4]);
  assert.equal(recordBox({}), null);
  assert.equal(recordBox(null), null);
  assert.deepEqual(fitBounds([78, 34, 79, 35]), [[78, 34], [79, 35]]);
  const tiny = fitBounds([78, 34, 78.0001, 34.0001])!;
  assert.ok(tiny[1][0] - tiny[0][0] >= 0.0008 - 1e-12 && tiny[1][1] - tiny[0][1] >= 0.0008 - 1e-12);
  assert.ok(Math.abs((tiny[0][0] + tiny[1][0]) / 2 - 78.00005) < 1e-9);                     // still centred on the area
  assert.equal(fitBounds(null), null);
  assert.deepEqual(unionBox([[1, 2, 3, 4], null, [0, 5, 6, 7], "bad"]), [0, 2, 6, 7]);
  assert.equal(unionBox([null]), null);
  assert.deepEqual(boxPolygon([1, 2, 3, 4]).coordinates[0], [[1, 4], [3, 4], [3, 2], [1, 2], [1, 4]]);
});

test("drawing state: corners are added, three finish it, undo re-opens it, and a finished outline takes no more corners", () => {
  let s = drawStart();
  assert.equal(drawHint(s), "Click the map to place the first corner.");
  s = drawAdd(s, [1, 1]);
  assert.equal(drawHint(s), "1 corner placed. Keep clicking (3 at least).");
  assert.equal(drawFinish(s), s);                                                           // too few corners: finish does nothing
  s = drawAdd(drawAdd(s, [2, 1]), [2, 2]);
  assert.match(drawHint(s), /^3 corners\. Click the first corner, double-click, or press Enter/);
  s = drawFinish(s);
  assert.equal(s.finished, true);
  assert.match(drawHint(s), /closed/);
  assert.equal(drawAdd(s, [9, 9]), s);
  s = drawUndo(s);
  assert.deepEqual([s.points.length, s.finished], [2, false]);
  assert.deepEqual(drawUndo(drawStart()), drawStart());                                     // undo on nothing is harmless
});

test("a double-click's second click is not a corner; a click elsewhere or later is", () => {
  const first = { x: 100, y: 100, t: 1000 };
  assert.equal(isDoubleClickPart(null, first), false);
  assert.equal(isDoubleClickPart(first, { x: 101, y: 100, t: 1200 }), true);
  assert.equal(isDoubleClickPart(first, { x: 101, y: 100, t: 1600 }), false);               // too late
  assert.equal(isDoubleClickPart(first, { x: 160, y: 100, t: 1100 }), false);               // too far
});

test("the blink: bright, dim, bright, dim, bright, then gone, at regular steps", () => {
  const steps = flashSchedule();
  assert.deepEqual(steps.map((s) => s.opacity), [1, 0.15, 1, 0.15, 1, 0]);
  assert.deepEqual(steps.map((s) => s.at), [0, 260, 520, 780, 1040, 1300]);
});

test("the on-map drawing card: top right of the map under the toolbar, about 360 px wide, full width minus margins on a phone, scrollable, never on the left or the bottom", () => {
  const cls = DRAWING_CARD_CLASS.split(/\s+/);
  for (const c of ["absolute", "top-3", "end-3", "sm:end-14", "overflow-hidden", "flex-col", "max-h-[calc(100%-1.5rem)]", "w-[min(22.5rem,calc(100%-1.5rem))]"]) assert.ok(cls.includes(c), c);
  assert.ok(!cls.some((c) => /^(start-|left-|bottom-|fixed)/.test(c)));                 // it is inside the map's box and never docks left or bottom (where the left panels are)
  assert.equal(22.5 * 16, 360);
});

test("drawMove moves one corner and keeps the rest and the closed state", () => {
  const closed = drawFinish([[0, 0], [1, 0], [1, 1]].reduce((st, p) => drawAdd(st, p as [number, number]), drawStart()));
  const moved = drawMove(closed, 1, [2, 0]);
  assert.deepEqual(moved.points, [[0, 0], [2, 0], [1, 1]]);
  assert.equal(moved.finished, true);
  assert.equal(drawMove(closed, 9, [5, 5]), closed);
  assert.equal(drawMove(closed, -1, [5, 5]), closed);
});

test("isCloseClick: near the first corner and with three corners or more", () => {
  const first = { x: 100, y: 100 };
  assert.equal(isCloseClick(first, { x: 105, y: 104 }, 3), true);
  assert.equal(isCloseClick(first, { x: 105, y: 104 }, 2), false);
  assert.equal(isCloseClick(first, { x: 140, y: 100 }, 4), false);
  assert.equal(isCloseClick(null, { x: 100, y: 100 }, 4), false);
});
