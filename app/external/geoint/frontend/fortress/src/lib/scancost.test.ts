import assert from "node:assert/strict";
import { test } from "node:test";
import { FIRST_ARCHIVE_DAY, dateWindowProblem, missingLine, tilesNote, todayIso, totalTiles } from "./scancost";

const fmt = (v: string) => v.split("-").reverse().join("-");

test("scan cost: tiles for the missing pictures and the date limits", () => {
  const missing = [
    { location_id: 1, location_name: "A", role: "after", date: "2026-11-12", estimated_tiles: 56 },
    { location_id: 1, location_name: "A", role: "before", date: "2026-11-10", estimated_tiles: 56 },
    { location_id: 2, location_name: "B", role: "after", date: "2026-11-12", estimated_tiles: 49 },
  ];
  assert.equal(totalTiles(missing), 161);
  assert.equal(tilesNote(missing), "About 161 tiles would be downloaded for these dates.");
  assert.equal(tilesNote([{ location_id: 1, location_name: "A", role: "after", date: "2026-11-12", estimated_tiles: 1 }]), "About 1 tile would be downloaded for these dates.");
  assert.equal(tilesNote([...missing, { location_id: 3, location_name: "C", role: "after", date: "2026-11-12", estimated_tiles: null }]), "About 161 tiles would be downloaded for these dates (not counting 1 picture whose size is not known).");
  assert.equal(tilesNote([{ location_id: 3, location_name: "C", role: "after", date: "2026-11-12" }]), "");
  assert.equal(missingLine(missing[1], fmt), "A · earlier picture · 10-11-2026 · about 56 tiles");
  assert.equal(missingLine({ location_id: 3, location_name: "C", role: "after", date: "2026-11-12" }, fmt), "C · scan date picture · 12-11-2026");
  const now = new Date(2026, 10, 13, 12);
  assert.equal(todayIso(now), "2026-11-13");
  assert.equal(dateWindowProblem("2026-11-13", null, now), "");
  assert.equal(dateWindowProblem("2026-11-14", null, now), "The scan date cannot be in the future.");
  assert.equal(dateWindowProblem("2026-11-12", "2026-11-20", now), "The earlier date cannot be in the future.");
  assert.equal(dateWindowProblem("2015-12-31", null, now), `The scan date is before ${FIRST_ARCHIVE_DAY}: the satellite archive starts in 2016.`);
  assert.equal(dateWindowProblem("2026-11-12", "2015-01-01", now), `The earlier date is before ${FIRST_ARCHIVE_DAY}: the satellite archive starts in 2016.`);
});
