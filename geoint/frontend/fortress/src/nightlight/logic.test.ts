import { test } from "node:test";
import assert from "node:assert/strict";
import type { NightDay, Point } from "./api";
import { layerStamp, registeredText, bytesText, compact, METRICS, dayText, changeText, changeTone, classShares, defaultDate, filterRegions, fromHash, nightLine, radianceText, satLabel, sparkPaths, stepDate, timeline } from "./logic";

const day = (date: string, state: NightDay["state"] = "accepted", valid = 100): NightDay => ({ date, state, registered_at: null, satellites: ["noaa21"], used_satellite: "noaa21", valid_cells: valid, mean_radiance: 1.234, has_display: true, has_cloud: false, has_quality: false });
const D = [day("2026-11-20"), day("2026-11-18"), day("2026-11-19", "no_light", 0)];
const pt = (date: string, mean: number | null): Point => ({ date, satellite: "noaa21", observed_cells: 1, total_cells: 1, observed_percent: 100, mean, median: mean, p90: mean, max: mean, sum: mean, low: 0, average: 0, high: 0, change_percent: null });

test("formats radiance and change without ever hiding a missing value", () => {
  assert.deepEqual([radianceText(null), radianceText(0.456), radianceText(12.34), radianceText(456.7)], ["-", "0.46", "12.3", "457"]);
  assert.deepEqual([changeText(null), changeText(50), changeText(-12.5), changeText(0)], ["no earlier night", "+50%", "-12.5%", "0%"]);
  assert.deepEqual([changeTone(null), changeTone(-40), changeTone(-10), changeTone(100), changeTone(99)], ["neutral", "bad", "ok", "warn", "ok"]);
});
test("says a night with no accepted light is a gap, not darkness", () => {
  assert.ok(String(nightLine(D[2])).includes("not darkness"));
  assert.ok(String(nightLine(D[0])).includes("100 accepted cells"));
  assert.equal(nightLine(undefined), "No night chosen.");
});
test("orders the timeline and steps inside it, optionally skipping gaps", () => {
  assert.deepEqual(timeline(D).map((d) => d.date), ["2026-11-18", "2026-11-19", "2026-11-20"]);
  assert.equal(stepDate(D, "2026-11-18", 1), "2026-11-19");
  assert.equal(stepDate(D, "2026-11-18", 1, true), "2026-11-20");
  assert.equal(stepDate(D, "2026-11-18", -1), "2026-11-18");
  assert.equal(stepDate(D, "2026-11-20", 1), "2026-11-20");
  assert.equal(stepDate(D, "unknown", 1), "2026-11-20");
});
test("opens on the asked night, else the newest with light, else the newest", () => {
  assert.equal(defaultDate(D, "2026-11-19"), "2026-11-19");
  assert.equal(defaultDate(D, "2030-01-01"), "2026-11-20");
  assert.equal(defaultDate([day("2026-11-01", "no_light", 0), day("2026-11-02", "no_light", 0)]), "2026-11-02");
  assert.equal(defaultDate([]), "");
});
test("reads the deep link of an alert", () => {
  assert.deepEqual(fromHash("#/nightlight?region=12&date=2026-11-20"), { region: 12, date: "2026-11-20" });
  assert.deepEqual(fromHash("#/nightlight?region=x&date=nope"), { region: null, date: null });
  assert.deepEqual(fromHash("#/nightlight"), { region: null, date: null });
});
test("draws a line that breaks at a missing night instead of dropping to zero", () => {
  const s = sparkPaths([pt("a", 1), pt("b", null), pt("c", 3)], 100, 40);
  assert.equal((s.line.match(/M/g) ?? []).length, 2);
  assert.deepEqual(s.dots.map((d) => d.date), ["a", "c"]);
  assert.equal(s.max, 3);
  assert.equal(sparkPaths([], 100, 40).line, "");
  assert.equal(sparkPaths([pt("a", 2)], 100, 40).dots[0].x, 50);
});
test("splits the brightness classes into shares that read right", () => {
  assert.deepEqual(classShares({ low: 1, average: 1, high: 2 }), [{ key: "low", share: 25 }, { key: "average", share: 25 }, { key: "high", share: 50 }]);
  assert.equal(classShares({ low: 0, average: 0, high: 0 }).every((c) => c.share === 0), true);
});
test("lists watched regions first and filters by name", () => {
  const rows = [{ name: "Beta", watched: false, latest: null }, { name: "Alpha", watched: false, latest: {} }, { name: "Gamma", watched: true, latest: null }];
  assert.deepEqual(filterRegions(rows, "").map((r) => r.name), ["Gamma", "Alpha", "Beta"]);
  assert.deepEqual(filterRegions(rows, " ALP ").map((r) => r.name), ["Alpha"]);
});

test("writes a date day first", () => {
  assert.equal(dayText("2026-11-12"), "12-11-26");
  assert.equal(dayText("junk"), "junk");
});

test("the region chart can plot each JPSS metric, and big numbers are written short", () => {
  const p = { ...pt("a", 2), sum: 5000, max: 40, high: 7, observed_percent: 55 };
  assert.deepEqual(METRICS.map((m) => m.pick(p)), [2, 2, 5000, 55, 40, 7]);
  assert.equal(sparkPaths([pt("a", 1), pt("b", 3)], 100, 40, 4, (q) => (q.date === "a" ? null : q.mean)).dots.length, 1);
  assert.deepEqual([compact(null), compact(0.456), compact(1234), compact(25000), compact(3_400_000)], ["-", "0.46", "1.2k", "25k", "3.4M"]);
});

test("file sizes are written the way a person reads them", () => {
  assert.deepEqual([bytesText(0), bytesText(512), bytesText(1536), bytesText(230 * 1024 ** 2), bytesText(1.5 * 1024 ** 3)], ["0 B", "512 B", "1.5 KB", "230 MB", "1.5 GB"]);
});

test("a delivery time is written in IST and a missing one says nothing", () => {
  assert.equal(registeredText("2026-11-24T12:35:00Z"), "24-11-26 18:05");                 // IST = UTC+5:30
  assert.equal(registeredText("2026-11-24T20:00:00"), "25-11-26 01:30");                   // a bare stamp is UTC; the day rolls over in IST
  assert.equal(layerStamp("2026-11-12", "2026-11-12T12:35:00Z"), "12-11-26 18:05");
  assert.equal(layerStamp("2026-11-12", null), "12-11-26");
  assert.equal(registeredText(null), "");
  assert.equal(registeredText("junk"), "");
});


import { inRange, trendRange, trendRangeProblem } from "./logic";

test("a trend preset counts back from the newest night, custom uses the typed dates", () => {
  assert.deepEqual(trendRange("30", "2026-11-12", "", ""), { from: "2026-10-13", to: "2026-11-12" });
  assert.deepEqual(trendRange("all", "2026-11-12", "", ""), { from: "", to: "2026-11-12" });
  assert.deepEqual(trendRange("custom", "2026-11-12", "2026-11-03", "2026-11-08"), { from: "2026-11-03", to: "2026-11-08" });
  assert.deepEqual(trendRange("custom", "2026-11-12", "", "2026-11-08"), { from: "", to: "2026-11-08" });
});
test("a backwards range is a problem, an open one is not", () => {
  assert.match(trendRangeProblem({ from: "2026-11-09", to: "2026-11-08" }), /on or before/);
  assert.equal(trendRangeProblem({ from: "", to: "2026-11-08" }), "");
  assert.equal(trendRangeProblem({ from: "2026-11-03", to: "2026-11-03" }), "");
});
test("points are cut to the range, both ends in", () => {
  const pts = ["2026-11-01", "2026-11-03", "2026-11-05", "2026-11-09"].map((date) => ({ date }));
  assert.deepEqual(inRange(pts, { from: "2026-11-03", to: "2026-11-05" }).map((p) => p.date), ["2026-11-03", "2026-11-05"]);
  assert.equal(inRange(pts, { from: "", to: "" }).length, 4);
  assert.deepEqual(inRange(pts, { from: "", to: "2026-11-01" }).map((p) => p.date), ["2026-11-01"]);
});

test("satLabel formats NOAA-20, NOAA-21 and Suomi-NPP cleanly", () => {
  assert.equal(satLabel("snpp"), "Suomi-NPP");
  assert.equal(satLabel("noaa20"), "NOAA-20");
  assert.equal(satLabel("noaa21"), "NOAA-21");
});
