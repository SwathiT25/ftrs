import assert from "node:assert/strict";
import { test } from "node:test";
import { ERROR_REASONS, markerChip, markerNote, reasonText, type Marker } from "./marker";
import { areaUsedText, foundText, kindText, pictureText, scanReason, statusChip } from "./scanhistory";

const m = (over: Partial<Marker>): Marker => ({ state: "ok", last_ok_date: "2026-11-12", last_ok_at: "2026-11-12T10:00:00", last_attempt_status: "completed", last_attempt_at: null, last_attempt_error: null, baseline_date: null, ...over });
const fmt = (v: string) => v.split("-").reverse().join("-");

test("every error code the server can send has its plain sentence, and an unknown one shows its code", () => {
  assert.equal(reasonText("planet_auth"), "Planet rejected the API key - an administrator must check it");
  assert.equal(reasonText("planet_quota"), "Planet quota used up - wait for it to renew");
  assert.equal(reasonText("planet_rate_limited"), "Planet is limiting requests - it will try again");
  assert.equal(reasonText("planet_unavailable"), "Planet is having problems - it will try again");
  assert.equal(reasonText("planet_bad_request"), "Planet could not accept the search");
  assert.equal(reasonText("no_imagery"), "No picture for that day yet");
  assert.equal(reasonText("baseline_missing"), "No earlier picture to compare with");
  assert.equal(reasonText("weird_code"), "Problem: weird_code");
  assert.equal(reasonText(null), "");
  assert.equal(Object.keys(ERROR_REASONS).length, 7);
});

test("marker chip: ok green, scanning blue, failing red with the reason, baseline grey, never 'no scan yet'", () => {
  assert.deepEqual(markerChip(m({})), { tone: "ok", label: "Last good scan", detail: "", date: "2026-11-12" });
  assert.equal(markerChip(m({ state: "scanning" })).tone, "info");
  const failing = markerChip(m({ state: "failing", last_attempt_error: "planet_quota" }));
  assert.equal(failing.tone, "bad");
  assert.equal(failing.detail, "Planet quota used up - wait for it to renew");
  assert.equal(failing.date, "2026-11-12");                                        // the last GOOD scan is still the date shown
  assert.equal(markerChip(m({ state: "failing", last_attempt_error: null })).detail, "The newest scan did not finish.");
  const base = markerChip(m({ state: "baseline", last_ok_date: null, baseline_date: "2026-11-03" }));
  assert.deepEqual([base.tone, base.label, base.date], ["neutral", "Pictures only", "2026-11-03"]);
  assert.deepEqual(markerChip(m({ state: "never", last_ok_date: null })), { tone: "neutral", label: "No scan yet", detail: "", date: null });
  assert.equal(markerChip(null).label, "No scan yet");
  assert.equal(markerChip(undefined).label, "No scan yet");
  assert.equal(markerChip(m({ state: "odd" })).label, "odd");
});

test("marker note: the last good date and the reason, or the baseline picture date", () => {
  assert.equal(markerNote(m({}), fmt), "12-11-2026");
  assert.equal(markerNote(m({ state: "failing", last_attempt_error: "no_imagery" }), fmt), "12-11-2026 · No picture for that day yet");
  assert.equal(markerNote(m({ state: "failing", last_ok_date: null, last_attempt_error: "planet_auth" }), fmt), "no good scan yet · Planet rejected the API key - an administrator must check it");
  assert.equal(markerNote(m({ state: "baseline", last_ok_date: null, baseline_date: "2026-11-03" }), fmt), "picture from 03-11-2026");
  assert.equal(markerNote(m({ state: "never", last_ok_date: null }), fmt), "");
});

test("history: kinds, status chips, the reason a scan did not finish", () => {
  assert.equal(kindText("daily"), "Daily scan");
  assert.equal(kindText("regrid"), "Picture re-grid");
  assert.equal(kindText("something"), "something");
  assert.deepEqual(statusChip("completed"), { tone: "ok", label: "Finished" });
  assert.equal(statusChip("failed").tone, "bad");
  assert.equal(statusChip("baseline_missing").tone, "warn");
  assert.equal(statusChip("weird").label, "weird");
  assert.equal(scanReason({ status: "completed", error_code: null, error: null }), "");
  assert.equal(scanReason({ status: "failed", error_code: "planet_quota", error: "HTTP 429" }), "Planet quota used up - wait for it to renew");
  assert.equal(scanReason({ status: "failed", error_code: "RuntimeError", error: "Planet mosaic incomplete: 0 uncovered and 2 failed tiles" }), "Planet mosaic incomplete: 0 uncovered and 2 failed tiles");
  assert.equal(scanReason({ status: "failed", error_code: "weird_code", error: null }), "Problem: weird_code");
  assert.equal(scanReason({ status: "skipped", error_code: "no_imagery", error: "Data not available for 2026-11-13" }), "No picture for that day yet");
});

test("history: the area used, the pictures and what was found", () => {
  assert.equal(areaUsedText({ aoi_id: "a", version: 2, geometry_type: "circle", center_lat: 1, center_lon: 2, radius_m: 3000 }), "Circle, radius 3.0 km (version 2)");
  assert.equal(areaUsedText({ aoi_id: "a", version: 1, geometry_type: "polygon", center_lat: 1, center_lon: 2, radius_m: 1260 }), "Drawn area, about 4.99 km² (version 1)");
  assert.equal(areaUsedText({ aoi_id: null, version: null, geometry_type: null, center_lat: null, center_lon: null, radius_m: null }), "-");
  assert.equal(areaUsedText(null), "-");
  assert.equal(pictureText({ imagery_run_id: "x", provider: "upload", date: "2026-11-12" }, fmt), "12-11-2026 · Uploaded");
  assert.equal(pictureText({ imagery_run_id: "x", provider: "planet", date: "2026-11-12" }, fmt), "12-11-2026 · Planet");
  assert.equal(pictureText({ imagery_run_id: "x", provider: "live", date: "2026-11-12" }, fmt), "12-11-2026 · Stored");
  assert.equal(pictureText(null, fmt), "-");
  const change = { change_run_id: "c", before_date: "2026-11-10", after_date: "2026-11-12", status: "completed", changed_area_sq_m: 12345.6, changed_area_percent: 0.8421, feature_count: 7 };
  assert.equal(foundText(change), "12,346 m² changed (0.84%) · 7 polygons");
  assert.equal(foundText({ ...change, changed_area_sq_m: 2_500_000, feature_count: 1 }), "2.50 km² changed (0.84%) · 1 polygon");
  assert.equal(foundText({ ...change, changed_area_sq_m: null, changed_area_percent: null, feature_count: null }), "Finished");
  assert.equal(foundText(null), "");
});
