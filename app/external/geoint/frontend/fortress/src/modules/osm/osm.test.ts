import { test } from "node:test";
import assert from "node:assert/strict";
import { ago, areaCounts, areaFromHash, areaTitle, filterAreas, nameProblem, readLine, relationProblem, AREA_GROUPS, ORIGIN_LABEL } from "./osm";


const area = (o: Partial<import("./osm").OsmArea>) => ({ area_id: "x", name: "A", kind: "polygon" as const, geometry: null, relation_id: null, bbox: null, active: true, created_by: null, created_at: null, changes: 0, sensitive: 0, latest_change: null, origin: "user" as const, last_read: null, last_found: null, last_error: null, ...o });

test("an alert link selects its area, and nothing else is accepted from the hash", () => {
  assert.equal(areaFromHash("#/osm?area=0123456789ab&run=7"), "0123456789ab");
  assert.equal(areaFromHash("#/osm?area=../../x"), "");
  assert.equal(areaFromHash("#/osm"), "");
});

test("input problems are said in plain words", () => {
  assert.equal(relationProblem("2027346"), ""); assert.notEqual(relationProblem("abc"), ""); assert.notEqual(relationProblem("0"), ""); assert.notEqual(relationProblem("12345678901234"), "");
  assert.equal(nameProblem("ab"), ""); assert.notEqual(nameProblem(" a "), "");
  assert.equal(areaTitle({ name: "Arunachal", kind: "relation", relation_id: 2027346 }), "Arunachal (OSM relation 2027346)");
  assert.equal(areaTitle({ name: "Mine", kind: "polygon", relation_id: null }), "Mine");
});

test("ago", () => {
  const now = Date.parse("2026-11-22T12:00:00Z");
  assert.equal(ago(null, now), "never"); assert.equal(ago("2026-11-22T11:59:30Z", now), "just now"); assert.equal(ago("2026-11-22T11:30:00Z", now), "30 min ago");
  assert.equal(ago("2026-11-22T06:00:00Z", now), "6 h ago"); assert.equal(ago("2026-11-19T12:00:00Z", now), "3 d ago");
});

test("the area list: groups, search, and the ones with news first", () => {
  const list = [area({ area_id: "1", name: "Zeta", origin: "place" }), area({ area_id: "2", name: "Alpha", origin: "place", changes: 3 }), area({ area_id: "3", name: "Beta", origin: "default", changes: 3, sensitive: 2 }), area({ area_id: "4", name: "Mine" })];
  assert.deepEqual(filterAreas(list, "all", "").map((a) => a.name), ["Beta", "Alpha", "Mine", "Zeta"]);
  assert.deepEqual(filterAreas(list, "changes", "").map((a) => a.name), ["Beta", "Alpha"]);
  assert.deepEqual(filterAreas(list, "place", "").map((a) => a.name), ["Alpha", "Zeta"]);
  assert.deepEqual(filterAreas(list, "default", "").map((a) => a.name), ["Beta"]);
  assert.deepEqual(filterAreas(list, "user", "").map((a) => a.name), ["Mine"]);
  assert.deepEqual(filterAreas(list, "all", "  ZE ").map((a) => a.name), ["Zeta"]);
  assert.equal(areaCounts(list), "4 watched: 2 monitored places, 1 region, 1 added by people");
  assert.equal(areaCounts([]), "0 watched: 0 monitored places, 0 regions, 0 added by people");
  assert.equal(AREA_GROUPS.length, 5); assert.equal(ORIGIN_LABEL.place, "Monitored place");
});


test("an area says whether it was ever read, so 0 changes never means never looked", () => {
  const now = Date.parse("2026-11-23T06:00:00Z");
  assert.deepEqual(readLine({ last_read: null, last_found: null, last_error: null }, now), { tone: "neutral", text: "Not read yet. The next check reads it." });
  assert.equal(readLine({ last_read: null, last_found: null, last_error: "Overpass timed out" }, now).tone, "bad");
  assert.equal(readLine({ last_read: "2026-11-23T05:50:00Z", last_found: 1223, last_error: null }, now).text, "Read 10 min ago: 1,223 objects edited in the window.");
  assert.equal(readLine({ last_read: "2026-11-23T05:59:30Z", last_found: 1, last_error: null }, now).text, "Read just now: 1 object edited in the window.");
  assert.equal(readLine({ last_read: "2026-11-23T05:50:00Z", last_found: 0, last_error: null }, now).text, "Read 10 min ago: 0 objects edited in the window.");
  const w = readLine({ last_read: "2026-11-23T05:00:00Z", last_found: 5, last_error: "HTTP 504" }, now);
  assert.equal(w.tone, "warn"); assert.match(w.text, /HTTP 504.*Last good read 60 min ago/);
});
