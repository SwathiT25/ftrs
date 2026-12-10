import { test } from "node:test";
import assert from "node:assert/strict";
import { popupHtml } from "./popups";

test("a click on a platform, a sea zone, a light at sea, a spike and a region each say what they are", () => {
  assert.match(popupHtml({ ASSET_NAME: "Jindal Supreme", ASSET_TYPE: "Offshore Oil Rig / Drilling Unit", REGION: "Arabian Sea / West Coast", GE_COORD: "18.1, 70.99" })!, /Jindal Supreme.*Offshore Oil Rig/s);
  assert.match(popupHtml({ GEONAME: "Sri Lankan Exclusive Economic Zone", SOVEREIGN1: "Sri Lanka", AREA_KM2: 533559 })!, /533,559 km²/);
  assert.match(popupHtml({ class: "no_ais", radiance: 41.234 })!, /41\.2 nW.*Nobody was reporting/s);
  assert.match(popupHtml({ status: "NEW_HIGH", rad_bef: 5, rad_aft: 90, ratio: 18, date_bef: "2026-11-10", date_aft: "2026-11-12", region: "Korla-1", note: "much brighter" })!, /Much brighter than before.*x18\.00/s);
  assert.match(popupHtml({ status: "NEW_SPIKE", rad_bef: null, rad_aft: 20, date_bef: "a", date_aft: "b" })!, /not seen/);
  assert.match(popupHtml({ region_id: 3, name: "Drawn one", kind: "drawn", watched: false })!, /Area you drew/);
});

test("anything else says nothing, and every value is escaped", () => {
  assert.equal(popupHtml(null), null);
  assert.equal(popupHtml({ foo: "bar" }), null);
  const h = popupHtml({ ASSET_NAME: "<img src=x onerror=alert(1)>" })!;
  assert.ok(!h.includes("<img") && h.includes("&lt;img"));
});
