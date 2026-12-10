import { test } from "node:test";
import assert from "node:assert/strict";
import { boxStyle, boxesBounds, bulkIds, confidenceText, countText, detectionShapes, isRunning, modelLine, parseSetting, runStatusText, timeline, trendTone, visibleText, type FlightStatus, type PlaceRow } from "./flight";

const place = (latest: number | null, previous: number | null): Pick<PlaceRow, "latest" | "previous"> => ({
  latest: latest == null ? null : { flight_run_id: "r", picture_date: "2026-11-22", count: latest, visible_percent: 90, model: "m" },
  previous: previous == null ? null : { picture_date: "2026-11-21", count: previous },
});

test("count text says what changed and never calls a first count an increase", () => {
  assert.equal(countText(place(null, null)), "not counted yet");
  assert.equal(countText(place(3, null)), "3 aircraft (no earlier count)");
  assert.equal(countText(place(5, 3)), "5 aircraft (+2 since 2026-11-21)");
  assert.equal(countText(place(1, 3)), "1 aircraft (-2 since 2026-11-21)");
  assert.equal(countText(place(3, 3)), "3 aircraft (same as 2026-11-21)");
  assert.equal(countText(place(0, 2)), "no aircraft (-2 since 2026-11-21)");
  assert.equal(trendTone(place(5, 3)), "bad"); assert.equal(trendTone(place(1, 3)), "ok"); assert.equal(trendTone(place(3, null)), "neutral");
});

test("visibility warns when 'none found' cannot be trusted", () => {
  assert.match(visibleText(95), /95% of the ground visible/); assert.match(visibleText(70), /some cloud/); assert.match(visibleText(20), /low count may be wrong/); assert.equal(visibleText(null), "visibility not measured");
});

test("run status text covers every state", () => {
  assert.equal(runStatusText({ status: "running", error: null, count: 0 }), "Counting…");
  assert.equal(runStatusText({ status: "completed", error: null, count: 0 }), "No aircraft found");
  assert.equal(runStatusText({ status: "completed", error: null, count: 4 }), "4 aircraft");
  assert.match(runStatusText({ status: "no_model", error: "no file", count: 0 }), /No model: no file/);
  assert.match(runStatusText({ status: "failed", error: "boom", count: 0 }), /Failed: boom/);
  assert.equal(isRunning([{ status: "completed" }, { status: "running" }]), true); assert.equal(isRunning([]), false);
});

test("the model line tells an operator what to do", () => {
  const base: FlightStatus = { model: { reachable: true, loaded: true, name: "yolo", version: "v3", backend: "onnx", cloud_aware: true }, settings: { enabled: true, min_confidence: 0.4, alert_enabled: true, alert_increase: 1, alert_min_count: 0, min_visible_percent: 50, alert_recent_days: 3 }, places_enabled: 4, places_total: 20 };
  assert.equal(modelLine(null).tone, "neutral");
  assert.equal(modelLine({ ...base, model: { ...base.model, reachable: false } }).tone, "bad");
  assert.match(modelLine({ ...base, model: { reachable: true, loaded: false, error: "No aircraft model found" } }).text, /No aircraft model found/);
  const ok = modelLine(base); assert.equal(ok.tone, "ok"); assert.match(ok.text, /yolo v3 \(onnx\) is loaded, cloud aware\. 4 of 20/);
  assert.equal(modelLine({ ...base, settings: { ...base.settings, enabled: false } }).tone, "warn");
});

test("a box keeps its place at any display size", () => {
  assert.deepEqual(boxStyle([64, 48, 128, 96], 640, 480), { left: "10.000%", top: "10.000%", width: "10.000%", height: "10.000%" });
});

test("map rings skip rejected boxes and colour confirmed, cloudy and plain ones", () => {
  const ring = [[78, 30], [78, 31], [79, 31], [79, 30], [78, 30]];
  const s = detectionShapes([
    { detection_id: "a", polygon: ring, review: "", in_cloud: false }, { detection_id: "b", polygon: ring, review: "confirmed", in_cloud: false },
    { detection_id: "c", polygon: ring, review: "rejected", in_cloud: false }, { detection_id: "d", polygon: ring, review: "", in_cloud: true }, { detection_id: "e", polygon: null, review: "", in_cloud: false },
  ]);
  assert.deepEqual(s.map((x) => [x.id, x.tone]), [["a", "bad"], ["b", "good"], ["d", "other"]]);
  assert.equal(boxesBounds([{ lon: null, lat: null }]), null);
  assert.deepEqual(boxesBounds([{ lon: 78, lat: 30 }, { lon: 78.1, lat: 30.2 }]), [77.997, 29.997, 78.103, 30.203]);
});

test("the timeline orders by date, ignores failed runs and marks cloudy points", () => {
  const t = timeline([{ picture_date: "2026-11-22", count: 4, status: "completed", visible_percent: 90 }, { picture_date: "2026-11-20", count: 2, status: "completed", visible_percent: 20 },
                      { picture_date: "2026-11-21", count: 9, status: "failed", visible_percent: null }]);
  assert.deepEqual(t.points.map((p) => [p.date, p.count, p.clear]), [["2026-11-20", 2, false], ["2026-11-22", 4, true]]);
  assert.match(t.path, /^M4\.0,.* L236\.0,4\.0$/); assert.equal(timeline([]).path, "");
});

test("bulk selection only touches places whose switch would change; settings are parsed strictly", () => {
  const rows = [{ location_id: 1, enabled: true }, { location_id: 2, enabled: false }, { location_id: 3, enabled: false }] as PlaceRow[];
  assert.deepEqual(bulkIds(rows, new Set([1, 2, 3]), true), [2, 3]); assert.deepEqual(bulkIds(rows, new Set([1, 2]), false), [1]);
  assert.equal(parseSetting("alert_increase", "3"), 3); assert.equal(parseSetting("alert_increase", ""), null); assert.equal(parseSetting("alert_increase", "x"), null);
  assert.equal(parseSetting("min_confidence", "5"), 0.99); assert.equal(parseSetting("min_confidence", "0"), 0.05); assert.equal(confidenceText(0.926), "93%");
});

import { aircraftPageUrl, isAircraftAlert, isMissingImageryNotice, isNoticeAlert, isOsmChangeAlert } from "../../../lib/alerts";

test("aircraft alerts are notices: no area, no picture review, and they link to their own page", () => {
  assert.equal(isAircraftAlert({ source: "aircraft" }), true); assert.equal(isAircraftAlert({ source: "fortress" }), false);
  assert.equal(isNoticeAlert({ source: "aircraft" }) && isNoticeAlert({ source: "osm_change" }) && isNoticeAlert({ source: "imagery_missing" }), true);
  assert.equal(isNoticeAlert({ source: "fortress" }), false); assert.equal(isNoticeAlert({}), false);
  assert.equal(isOsmChangeAlert({ source: "aircraft" }) || isMissingImageryNotice({ source: "aircraft" }), false);
  assert.equal(aircraftPageUrl("/#/aircraft?place=7&run=abc"), "#/aircraft?place=7&run=abc");
  assert.equal(aircraftPageUrl("/#/evil"), "#/aircraft"); assert.equal(aircraftPageUrl(null), "#/aircraft");
});
