import { test } from "node:test";
import assert from "node:assert/strict";
import type { HubAlertRow } from "./api";
import { LEVEL_META, RADAR_META, focusMapUrl, logPos, logScale, niceLinearScale, pctRatioText, reasonText, sortAlerts } from "./dashboard-logic";

const row = (partial: Partial<HubAlertRow>): HubAlertRow => ({
  event_id: "e1",
  region_id: 1,
  region: "Alpha",
  date: "2026-11-10",
  rule: "surge",
  level: "INFO",
  status: "NEW",
  raw_status: "NEW",
  resolved: false,
  resolved_date: null,
  resolved_mean_nw: null,
  observed_peak_nw: 20,
  observed_mean_nw: 12,
  normal_baseline_nw: 5,
  multiplier: 4,
  change_percent: 140,
  observed_percent: 90,
  total_cells: 100,
  observed_cells: 90,
  satellite: "noaa21",
  confidence: "HIGH",
  cause: "test",
  lat: 30,
  lon: 70,
  alert_id: 1,
  ...partial,
});

test("logScale and logPos map positive radiance cleanly across orders of magnitude", () => {
  const s = logScale([0.4, 10, 240]);
  assert.equal(s.minExp, -1);
  assert.equal(s.maxExp, 3);
  assert.ok(s.ticks.includes(1) && s.ticks.includes(10) && s.ticks.includes(100));
  assert.equal(logPos(0.1, s.minExp, s.maxExp, 400), 0);
  assert.equal(logPos(1000, s.minExp, s.maxExp, 400), 400);
  assert.equal(Math.round(logPos(10, s.minExp, s.maxExp, 400)), 200);
});

test("niceLinearScale produces clean integer ticks", () => {
  const s = niceLinearScale(7, 4);
  assert.equal(s.max, 8);
  assert.deepEqual(s.ticks, [0, 2, 4, 6, 8]);
});

test("sortAlerts sorts by threat level, peak, and date consistently", () => {
  const rows = [
    row({ event_id: "a", region: "Beta", level: "INFO", observed_peak_nw: 10, date: "2026-11-08" }),
    row({ event_id: "b", region: "Alpha", level: "BLACKOUT", observed_peak_nw: 2, date: "2026-11-12" }),
    row({ event_id: "c", region: "Gamma", level: "HIGH", observed_peak_nw: 95, date: "2026-11-11" }),
  ];
  assert.deepEqual(sortAlerts(rows, "level", "desc").map((r) => r.level), ["BLACKOUT", "HIGH", "INFO"]);
  assert.deepEqual(sortAlerts(rows, "observed_peak_nw", "desc").map((r) => r.event_id), ["c", "a", "b"]);
  assert.deepEqual(sortAlerts(rows, "region", "asc").map((r) => r.region), ["Alpha", "Beta", "Gamma"]);
});

test("threat levels, radar badges, and Focus Map deep links are complete", () => {
  for (const k of ["NORMAL", "INFO", "AVERAGE", "HIGH", "BLACKOUT", "FLOOD"] as const) {
    assert.ok(LEVEL_META[k].color.startsWith("#"));
  }
  for (const k of ["CLEAR", "ELEVATED", "CRITICAL", "BLACKOUT"] as const) {
    assert.ok(RADAR_META[k].label && RADAR_META[k].summary);
  }
  assert.equal(focusMapUrl(7, "2026-11-12"), "/#/nightlight?region=7&date=2026-11-12");
  assert.equal(focusMapUrl(7), "/#/nightlight?region=7");
  assert.equal(reasonText("cloud_artifact"), "Cloud artifact");
  assert.equal(reasonText(null), "—");
  assert.equal(pctRatioText(0.754), "75%");
  assert.equal(pctRatioText(null), "—");
});
