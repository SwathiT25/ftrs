import assert from "node:assert/strict";
import { test } from "node:test";
import {
  DATE_PRESETS, dayChoices, dayDetail, datesProblem, defaultChangeName, defaultDay, offsetText, picksProblem, presetDates, stageText, todayIso, type DayInfo, type SideCheck,
} from "./changescan";
import { pickSide } from "./uploads";

const now = new Date(2026, 10, 15);
const day = (date: string, offset: number, coverage = 100, scenes = 2, cloud = 3.4): DayInfo => ({ date, scenes, best_cloud_percent: cloud, coverage_percent: coverage, offset_days: offset });
const side = (over: Partial<SideCheck> = {}): SideCheck => ({ requested: "2026-03-10", window_days: 10, exact: day("2026-03-10", 0), days: [], usable: true, ...over });

test("todayIso is the local calendar day", () => assert.equal(todayIso(now), "2026-11-15"));

test("datesProblem: both dates, past before present, not in the future, not before the archive", () => {
  assert.equal(datesProblem("", "2026-11-01", now), "Choose the past date.");
  assert.equal(datesProblem("2026-01-01", "", now), "Choose the present date.");
  assert.equal(datesProblem("2026-01-01", "2026-11-01", now), "");
  assert.match(datesProblem("2026-11-01", "2026-11-01", now), /earlier than the present/);
  assert.match(datesProblem("2026-11-02", "2026-11-01", now), /earlier than the present/);
  assert.match(datesProblem("2026-01-01", "2026-11-16", now), /present date cannot be in the future/);
  assert.match(datesProblem("2015-12-31", "2026-11-01", now), /past date is before 2016-01-01/);
});

test("presetDates: today and that many months before, clamped at month ends and at the archive start", () => {
  assert.deepEqual(presetDates("month", now), { past: "2026-10-15", present: "2026-11-15" });
  assert.deepEqual(presetDates("quarter", now), { past: "2026-08-15", present: "2026-11-15" });
  assert.deepEqual(presetDates("year", now), { past: "2025-11-15", present: "2026-11-15" });
  assert.deepEqual(presetDates("quarter", new Date(2026, 4, 31)), { past: "2026-02-28", present: "2026-05-31" });
  assert.equal(presetDates("year", new Date(2016, 5, 1)).past, "2016-01-01");
  for (const p of DATE_PRESETS) assert.equal(datesProblem(presetDates(p.id, now).past, presetDates(p.id, now).present, now), "");
});

test("defaultChangeName reads like a label", () => assert.equal(defaultChangeName(new Date(2026, 10, 5, 9, 7)), "Change check 5 Nov 2026 09:07"));

test("offsetText and dayDetail say how far a day is and what it holds", () => {
  assert.equal(offsetText(0), "same day");
  assert.equal(offsetText(1), "1 day later");
  assert.equal(offsetText(-3), "3 days earlier");
  assert.equal(dayDetail(day("2026-03-12", 2, 62.4, 1, 0.4)), "1 picture · 0% cloud · covers 62% of the area");
  assert.equal(dayDetail(day("2026-03-12", 2)), "2 pictures · 3% cloud · covers 100% of the area");
});

test("the requested day is the default when it has a picture of the area", () => {
  const s = side({ days: [day("2026-03-11", 1)] });
  assert.equal(defaultDay(s, 50), "2026-03-10");
  assert.deepEqual(dayChoices(s, 50).map((c) => [c.date, c.enough]), [["2026-03-10", true], ["2026-03-11", true]]);       // the requested day first, then the nearby days
});

test("when the requested day has no picture the nearest day that covers enough is offered and selected", () => {
  const s = side({ exact: null, usable: false, days: [day("2026-03-11", 1, 20), day("2026-03-12", 2, 90), day("2026-03-08", -2, 100)] });
  assert.equal(defaultDay(s, 50), "2026-03-12");                                                   // nearest first, skipping the day that covers only 20%
  assert.deepEqual(dayChoices(s, 50).map((c) => [c.date, c.enough]), [["2026-03-11", false], ["2026-03-12", true], ["2026-03-08", true]]);   // the weak day is still offered, marked partial
});

test("a requested day that only partly covers the area is not the default when a better nearby day exists", () => {
  const s = side({ exact: day("2026-03-10", 0, 30), usable: false, days: [day("2026-03-09", -1, 95)] });
  assert.equal(defaultDay(s, 50), "2026-03-09");
});

test("nothing to select when no day nearby covers enough: the person must choose other dates", () => {
  assert.equal(defaultDay(side({ exact: null, usable: false, days: [day("2026-03-11", 1, 10)] }), 50), null);
  assert.equal(defaultDay(side({ exact: null, usable: false, days: [] }), 50), null);
  assert.deepEqual(dayChoices(side({ exact: null, usable: false, days: [] }), 50), []);
});

test("picksProblem: both sides chosen and the past picture from an earlier day", () => {
  assert.match(picksProblem(null, "2026-06-01"), /both sides/);
  assert.match(picksProblem("2026-06-01", null), /both sides/);
  assert.match(picksProblem("2026-06-01", "2026-06-01"), /earlier day/);
  assert.match(picksProblem("2026-06-02", "2026-06-01"), /earlier day/);
  assert.equal(picksProblem("2026-01-12", "2026-06-01"), "");
});

test("stageText follows the server's stage, then the end state", () => {
  assert.equal(stageText({ status: "running", stats: {} }), "Starting…");
  assert.equal(stageText({ status: "running", stats: { stage: "downloading the before picture (2026-01-10)" } }), "Downloading the before picture (2026-01-10)…");
  assert.equal(stageText({ status: "completed", stats: {} }), "Done");
  assert.equal(stageText({ status: "failed", stats: {}, error: "There is no satellite picture of this area on 2026-01-10." }), "There is no satellite picture of this area on 2026-01-10.");
  assert.equal(stageText({ status: "failed", stats: {} }), "The comparison failed.");
});

test("pickSide: one picture plus its world file and .prj; anything else is said in plain words", () => {
  const n = (...names: string[]) => names.map((name) => ({ name }));
  assert.deepEqual(pickSide(n("a.png", "a.pgw")), { side: { picture: 0, world: 1, prj: null }, problem: "" });
  assert.deepEqual(pickSide(n("a.pgw", "a.png", "a.prj")), { side: { picture: 1, world: 0, prj: 2 }, problem: "" });
  assert.deepEqual(pickSide(n("site.tif")), { side: { picture: 0, world: null, prj: null }, problem: "" });
  assert.deepEqual(pickSide([]), { side: null, problem: "" });
  assert.match(pickSide(n("a.pgw")).problem, /Choose the picture itself/);
  assert.match(pickSide(n("a.png", "b.png")).problem, /one picture/);
  assert.match(pickSide(n("a.png", "a.pgw", "a.wld")).problem, /one world file/);
  assert.match(pickSide(n("a.png", "notes.txt")).problem, /notes\.txt/);
});
