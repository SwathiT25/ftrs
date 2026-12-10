import assert from "node:assert/strict";
import { test } from "node:test";
import {
  addMapPoint, addPicturePoint, boxAround, cancelReplace, completePairs, deletePair, emptyPoints, fitLevel, fitText, fitView, gcpsCount, gcpsPayload, insidePicture, isClick, nextHint, numberOf,
  pairCount, panBy, pictureToScreen, positionFromPointsText, readyText, replacePoint, screenToPicture, spreadWarning, worstFromMessage, worstPoint, zoomAt, type GeorefReport, type PointsState,
} from "./georef";

const pic = (px: number, py: number) => ({ px, py });
const map = (lon: number, lat: number) => ({ lon, lat });
function addPair(s: PointsState, p: { px: number; py: number }, m: { lon: number; lat: number }): PointsState { return addMapPoint(addPicturePoint(s, p), m); }

test("a pair is a click on the picture then the same spot on the map; a map click with no picture click waiting changes nothing", () => {
  let s = emptyPoints();
  assert.equal(addMapPoint(s, map(1, 1)), s);
  s = addPicturePoint(s, pic(10, 20));
  assert.equal(s.pairs.length, 1);
  assert.equal(pairCount(s), 0);
  assert.match(nextHint(s), /same spot on the map \(point 1\)/);
  s = addMapPoint(s, map(78, 34));
  assert.equal(pairCount(s), 1);
  assert.match(nextHint(s), /Click a spot you can recognise on the picture/);
});

test("a second picture click before the map click moves the waiting picture point instead of piling up unfinished pairs", () => {
  let s = addPicturePoint(emptyPoints(), pic(1, 1));
  s = addPicturePoint(s, pic(5, 5));
  assert.equal(s.pairs.length, 1);
  assert.deepEqual(s.pairs[0].picture, pic(5, 5));
});

test("delete renumbers the rest, and a deleted pair can be placed again", () => {
  let s = emptyPoints();
  s = addPair(s, pic(1, 1), map(1, 1));
  s = addPair(s, pic(2, 2), map(2, 2));
  s = addPair(s, pic(3, 3), map(3, 3));
  const second = s.pairs[1].id, third = s.pairs[2].id;
  assert.equal(numberOf(s, third), 3);
  s = deletePair(s, second);
  assert.equal(numberOf(s, third), 2);                           // it is point 2 now
  assert.equal(pairCount(s), 2);
  s = addPair(s, pic(9, 9), map(9, 9));
  assert.equal(pairCount(s), 3);
  assert.equal(numberOf(s, s.pairs[2].id), 3);
});

test("re-placing a point: the next click on that side replaces it, on the other side it does nothing special", () => {
  let s = addPair(addPair(emptyPoints(), pic(1, 1), map(1, 1)), pic(2, 2), map(2, 2));
  const id = s.pairs[0].id;
  s = replacePoint(s, id, "picture");
  assert.match(nextHint(s), /new place of point 1 on the picture/);
  s = addPicturePoint(s, pic(7, 7));
  assert.deepEqual(s.pairs[0].picture, pic(7, 7));
  assert.deepEqual(s.pairs[0].map, map(1, 1));                   // its map point is untouched
  s = replacePoint(s, id, "map");
  s = addMapPoint(s, map(5, 5));
  assert.deepEqual(s.pairs[0].map, map(5, 5));
  assert.equal(s.active, null);
  s = cancelReplace(replacePoint(s, id, "map"));
  assert.equal(s.active, null);
  assert.equal(deletePair(replacePoint(s, id, "map"), id).active, null);   // deleting the pair that was being moved clears the move
});

test("the payload is the server's JSON in original picture pixels, complete pairs only, rounded", () => {
  let s = addPair(emptyPoints(), pic(10.123456, 20.987654), map(78.123456789, 34.987654321));
  s = addPicturePoint(s, pic(50, 50));                           // an unfinished pair is not sent
  assert.deepEqual(JSON.parse(gcpsPayload(s)), [{ px: 10.12, py: 20.99, lon: 78.1234568, lat: 34.9876543 }]);
  assert.equal(gcpsCount(gcpsPayload(s)), 1);
  assert.equal(gcpsCount("garbage"), 0);
  assert.equal(completePairs(s).length, 1);
});

test("screen and picture pixels convert both ways and a zoom keeps the spot under the pointer", () => {
  const v = fitView(800, 400, 4000, 2000);
  assert.equal(v.scale, 0.2);
  assert.deepEqual([v.tx, v.ty], [0, 0]);
  const centred = fitView(800, 800, 4000, 2000);
  assert.equal(centred.ty, 200);                                  // letter-boxed, centred
  const p = screenToPicture(v, 400, 200);
  assert.deepEqual(p, { px: 2000, py: 1000 });                    // the middle of the screen is the middle of the original picture
  const back = pictureToScreen(v, p);
  assert.deepEqual(back, { x: 400, y: 200 });
  const z = zoomAt(v, 400, 200, 2, v.scale);
  assert.equal(z.scale, 0.4);
  assert.deepEqual(screenToPicture(z, 400, 200), p);              // the spot under the pointer did not move
  assert.equal(zoomAt(v, 400, 200, 1000, v.scale).scale, 16);     // upper limit
  assert.equal(zoomAt(v, 400, 200, 0.0001, v.scale).scale, 0.1);  // lower limit: half the fitted scale
  assert.deepEqual(panBy(v, 5, -3), { scale: 0.2, tx: 5, ty: -3 });
  assert.deepEqual(fitView(0, 0, 10, 10), { scale: 1, tx: 0, ty: 0 });
});

test("a click on the picture is stored in original pixels at any zoom and pan", () => {
  let v = fitView(500, 500, 2000, 2000);
  v = zoomAt(v, 100, 100, 4, fitView(500, 500, 2000, 2000).scale);
  v = panBy(v, -37, 12);
  const clickOn = pictureToScreen(v, pic(321.5, 88.25));
  const stored = screenToPicture(v, clickOn.x, clickOn.y);
  assert.ok(Math.abs(stored.px - 321.5) < 1e-9 && Math.abs(stored.py - 88.25) < 1e-9);
});

test("insidePicture refuses clicks beside the picture and clamps the edge", () => {
  assert.equal(insidePicture(pic(-5, 10), 100, 100), null);
  assert.equal(insidePicture(pic(50, 101), 100, 100), null);
  assert.deepEqual(insidePicture(pic(100.4, 0.2), 100, 100), { px: 100, py: 0.2 });
  assert.equal(isClick(1, 2), true);
  assert.equal(isClick(5, 5), false);
});

test("how many points, and the advice about their spread", () => {
  let s = emptyPoints();
  assert.match(readyText(s), /^0 of at least 3 matched points\. Add 3 more/);
  s = addPair(s, pic(100, 100), map(1, 1));
  s = addPair(s, pic(150, 120), map(1.1, 1));
  assert.match(readyText(s), /^2 of at least 3/);
  s = addPair(s, pic(120, 160), map(1.1, 1.1));
  assert.equal(readyText(s), "3 matched points is the minimum; a fourth lets the fit be checked.");
  assert.match(spreadWarning(s, 4000, 3000), /close together/);
  s = addPair(s, pic(3900, 2900), map(2, 2));
  assert.equal(readyText(s), "4 matched points.");
  assert.equal(spreadWarning(s, 4000, 3000), "");
  assert.equal(spreadWarning(emptyPoints(), 100, 100), "");
});

const report = (over: Partial<GeorefReport> = {}): GeorefReport => ({
  points: 4, rmse_m: 3.2, rmse_px: 0.6, per_point: [{ n: 1, error_m: 1, error_px: 0.2 }, { n: 2, error_m: 6, error_px: 1.2 }, { n: 3, error_m: 2, error_px: 0.4 }], gsd_m: 5, rotation_deg: 0.3,
  bounds: [1, 2, 3, 4], warnings: [], width: 100, height: 100, max_rmse_px: 3, ...over,
});

test("the report: the worst point, its level and the sentence", () => {
  assert.equal(worstPoint(report()), 2);
  assert.equal(worstPoint({ per_point: [] }), null);
  assert.equal(worstPoint(null), null);
  assert.equal(fitLevel(report({ rmse_px: 0.6 })), "good");
  assert.equal(fitLevel(report({ rmse_px: 2 })), "fair");
  assert.equal(fitLevel(report({ rmse_px: 3.5 })), "poor");
  assert.equal(fitText(report()), "The points agree to about 0.6 picture pixels (3.2 m). One picture pixel is about 5.0 m on the ground.");
  assert.equal(fitText(report({ gsd_m: 0.3 })), "The points agree to about 0.6 picture pixels (3.2 m). One picture pixel is about 30 cm on the ground.");
  assert.equal(positionFromPointsText(4, 0.62), "Position from 4 matched points (about 0.6 px error)");
  assert.equal(positionFromPointsText(1, 0), "Position from 1 matched point (about 0.0 px error)");
});

test("the server's refusal names the worst point", () => {
  assert.equal(worstFromMessage("The matched points disagree by 9.1 picture pixels on average (the limit is 3); point 3 is the worst. Match it again."), 3);
  assert.equal(worstFromMessage("Match at least 3 points between the picture and the map (4 or more is better)."), null);
  assert.equal(worstFromMessage(null), null);
});

test("boxAround is a small box on the typed position", () => {
  assert.deepEqual(boxAround(34, 78, 0.01), [77.99, 33.99, 78.01, 34.01]);
});
