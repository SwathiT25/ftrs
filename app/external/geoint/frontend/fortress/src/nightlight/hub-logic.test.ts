import assert from "node:assert/strict";
import { test } from "node:test";
import { aoiProblem, areaKm2, boxAround, buildOptions, filterRetentionDates, formProblem, latestFinishedNight, presetRange, retentionStatusMeta, SATELLITES, sizeText, type HubForm, INDIA_AOI } from "./hub-logic";

const form = (o: Partial<HubForm> = {}): HubForm => ({ mode: "all_data", preset: "p3", start: "", end: "", aoi: [...INDIA_AOI], polygon: "", satellites: ["NOAA21"], products: ["dnb", "cld"], noFire: false, ...o });

test("the latest finished night depends on the IST clock (a night ends 05:30)", () => {
  assert.equal(latestFinishedNight(new Date("2026-11-12T03:00:00Z")), "2026-11-11");    // 08:30 IST on the 12th: the night of the 11th is over
  assert.equal(latestFinishedNight(new Date("2026-11-11T20:00:00Z")), "2026-11-10");    // 01:30 IST on the 12th: the night of the 11th is still going
});
test("presets are inclusive ranges ending at the latest finished night (yesterday ends yesterday)", () => {
  const now = new Date("2026-11-12T03:00:00Z");
  assert.deepEqual(presetRange("latest", now), { start: "2026-11-11", end: "2026-11-11" });
  assert.deepEqual(presetRange("p3", now), { start: "2026-11-09", end: "2026-11-11" });
  assert.deepEqual(presetRange("pilot", now), { start: "2026-10-31", end: "2026-11-11" });
  assert.deepEqual(presetRange("yesterday", now), { start: "2026-11-11", end: "2026-11-11" });
});
test("a box around a point widens with latitude", () => {
  const eq = boxAround(0, 10, 100), hi = boxAround(60, 10, 100);
  assert.ok(Math.abs((eq[2] - eq[0]) - 1.7966) < 0.01);
  assert.ok((hi[2] - hi[0]) > 3.4 * 0.99 * 0.5 * 2 / 1.7 && (hi[2] - hi[0]) > (eq[2] - eq[0]) * 1.9);
});
test("area problems are said in words", () => {
  assert.equal(aoiProblem([67.5, 5.5, 98.5, 38]), "");
  assert.match(aoiProblem([1, 2, 3]), /four numbers/);
  assert.match(aoiProblem([1, 50, 3, 40]), /South must be below north/);
  assert.match(aoiProblem([1, -95, 3, 40]), /Latitude/);
  assert.match(aoiProblem([-200, 1, 3, 40]), /Longitude/);
});
test("the India box is about 11 million km2", () => assert.ok(Math.abs(areaKm2([...INDIA_AOI]) - 11.4e6) < 0.6e6));
test("options carry the download switch, the preset dates and only what the mode uses", () => {
  const now = new Date("2026-11-12T03:00:00Z");
  const o = buildOptions(form(), false, now);
  assert.deepEqual(o, { acquire: true, mode: "all_data", satellites: ["NOAA21"], aoi: "67.5,5.5,98.5,38", products: ["dnb", "cld"], start: "2026-11-09", end: "2026-11-11" });
  const d = buildOptions(form({ mode: "download", noFire: true, preset: "latest" }), true, now);
  assert.equal(d.dry_run, true); assert.equal(d.latest, true); assert.equal(d.no_fire, true); assert.equal("products" in d, false); assert.equal("start" in d, false);
  const c = buildOptions(form({ preset: "custom", start: "2026-11-01", end: "" }), false, now);
  assert.equal(c.start, "2026-11-01"); assert.equal(c.end, "2026-11-01");
  assert.equal(buildOptions(form({ polygon: "[[1,2],[3,4],[5,6]]" }), false, now).polygon, "[[1,2],[3,4],[5,6]]");
});
test("the form says why it cannot be sent", () => {
  assert.equal(formProblem(form()), "");
  assert.match(formProblem(form({ satellites: [] })), /satellite/);
  assert.match(formProblem(form({ products: [] })), /product/);
  assert.equal(formProblem(form({ mode: "download", products: [] })), "");
  assert.match(formProblem(form({ preset: "custom", start: "" })), /first night/);
  assert.match(formProblem(form({ preset: "custom", start: "2026-11-05", end: "2026-11-01" })), /before/);
  assert.match(formProblem(form({ preset: "custom", start: "2026-01-01", end: "2026-06-01" })), /61 nights/);
  assert.match(formProblem(form({ polygon: "{nope" })), /not valid JSON/);
  assert.match(formProblem(form({ aoi: [1, 2, 3, NaN] })), /four numbers/);
});
test("sizes", () => { assert.equal(sizeText(0), "0"); assert.equal(sizeText(2_500_000_000), "2.5 GB"); assert.equal(sizeText(4_000_000), "4 MB"); });

test("processing only asks for the nights, never NASA; a download can ask for processing after", () => {
  const now = new Date("2026-11-12T03:00:00Z");
  assert.deepEqual(buildOptions(form(), false, now, "process"), { process: true, start: "2026-11-09", end: "2026-11-11" });
  assert.deepEqual(buildOptions(form({ preset: "latest" }), true, now, "process"), { process: true, latest: true, dry_run: true });
  assert.deepEqual(buildOptions(form({ preset: "custom", start: "" }), false, now, "process"), { process: true });                // no dates: every night on disk
  assert.equal(buildOptions(form(), false, now, "download", true).process, true);
  assert.equal("process" in buildOptions(form(), false, now, "download", false), false);
});

test("Suomi-NPP is listed in Data Hub satellites and retention helpers filter/format cleanly", () => {
  assert.deepEqual(SATELLITES.map((s) => s.id), ["NOAA20", "NOAA21", "SNPP"]);
  const rows = [
    { date: "2026-01-01", status: "pending" as const, raw_files: 3 },
    { date: "2026-11-20", status: "active" as const, raw_files: 2 },
    { date: "2026-02-01", status: "kept" as const, raw_files: 1 },
  ];
  assert.deepEqual(filterRetentionDates(rows, "pending").map((r) => r.date), ["2026-01-01"]);
  assert.equal(filterRetentionDates(rows, "all").length, 3);
  assert.equal(retentionStatusMeta("pending").tone, "warn");
  assert.equal(retentionStatusMeta("kept").tone, "ok");
});
