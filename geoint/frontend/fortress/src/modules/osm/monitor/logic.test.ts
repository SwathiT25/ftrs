import { test } from "node:test";
import assert from "node:assert/strict";
import { SORTS, KIND_CHIPS, sortChanges, navigation, isCustomPeriod, periodProblem, periodText, isoDay, RUN_STEPS, runProgress, diffShapes, diffText, boxOf, bytesText, retentionText, scheduleProblem, yearEstimate, summariseTags, changeCounts, secondsText, STAGE_WORD, shapeChange, snapshotTime, xmlChangedOnly, xmlDiff, barScale, beacon, changedRows, changeKey, defaultPair, deltaText, deltaTone, diffVersions, distanceText, haversine, moved, objectLabel, periodLabel, pointKind, verdict, versionSummary } from "./logic";

const ch = (o: object) => ({ sensitive: false, tag_changes: "NO TAG CHANGES", ...o }) as never;

test("a change is coloured by how sensitive it is, then by what kind of tag change it was", () => {
  assert.equal(pointKind(ch({ sensitive: true, tag_changes: "ADDED x" })), "sensitive");
  assert.equal(pointKind(ch({ tag_changes: "ADDED highway=track" })), "added");
  assert.equal(pointKind(ch({ tag_changes: "NEW OBJECT" })), "added");
  assert.equal(pointKind(ch({ tag_changes: "CHANGED name: 'a' -> 'b'" })), "changed");
  assert.equal(pointKind(ch({ tag_changes: "REMOVED barrier=fence" })), "removed");
  assert.equal(pointKind(ch({})), "other");
  assert.equal(changeKey({ type: "node", osm_id: 5, version: 3 }), "node/5@3"); assert.equal(objectLabel({ type: "way", osm_id: 9, name: "" }), "way/9"); assert.equal(objectLabel({ type: "way", osm_id: 9, name: "Road" }), "Road");
});

test("the beacon follows the worst alert", () => {
  assert.deepEqual(beacon([]), { tone: "ok", title: "Monitor nominal", sub: "No active threats" });
  assert.deepEqual(beacon([{ sev: "medium" }, { sev: "medium" }]), { tone: "warn", title: "Warning", sub: "2 warnings" });
  assert.deepEqual(beacon([{ sev: "medium" }, { sev: "high" }]), { tone: "bad", title: "High alert", sub: "1 critical threat" });
});

test("the pipeline card reads the health verdict", () => {
  const h = (status: string, reasons: string[] = []) => ({ overall: { status, headline: "H", reasons, counts: {} } }) as never;
  assert.deepEqual(verdict(null), { tone: "neutral", label: "Checking", sub: "" });
  assert.deepEqual(verdict(h("ok")), { tone: "ok", label: "Healthy", sub: "All checks pass" });
  assert.deepEqual(verdict(h("warn", ["Alert e-mails: not set up"])), { tone: "warn", label: "Needs attention", sub: "Alert e-mails: not set up" });
  assert.equal(verdict(h("fail", ["x"])).tone, "bad"); assert.equal(verdict(h("none")).label, "Waiting for first check");
});

test("a change from the past period to now reads plainly, and only 'more' of bad things is bad", () => {
  const d = (now: number, before: number) => ({ now, before, diff: now - before, pct: before ? Math.round((100 * (now - before)) / before) : null });
  assert.equal(deltaText(d(15, 10)), "+5 (+50%)"); assert.equal(deltaText(d(8, 10)), "-2 (-20%)"); assert.equal(deltaText(d(4, 0)), "+4 (new)"); assert.equal(deltaText(d(3, 3)), "no change");
  assert.equal(deltaTone(d(5, 1), "bad"), "bad"); assert.equal(deltaTone(d(1, 5), "bad"), "ok"); assert.equal(deltaTone(d(5, 1), "neutral"), "neutral"); assert.equal(deltaTone(d(2, 2), "bad"), "neutral");
});

test("two versions are compared key by key, not only against their neighbour", () => {
  const v = (tags: Record<string, string>) => ({ tags });
  const rows = diffVersions(v({ name: "Old", place: "village", ele: "5" }), v({ name: "New", ele: "5", disputed: "yes" }));
  assert.deepEqual(rows.map((r) => [r.key, r.op]), [["disputed", "ADDED"], ["ele", "SAME"], ["name", "CHANGED"], ["place", "REMOVED"]]);
  assert.deepEqual(changedRows(rows).map((r) => r.key), ["disputed", "name", "place"]);
  assert.deepEqual(rows.find((r) => r.key === "name"), { key: "name", past: "Old", now: "New", op: "CHANGED" });
  assert.deepEqual(diffVersions(null, v({ a: "1" })), [{ key: "a", past: null, now: "1", op: "ADDED" }]);        // nothing before: everything is new
});

test("how far a point moved between two versions", () => {
  assert.ok(Math.abs(haversine(28, 77, 28.01, 77) - 1111.9) < 2);
  assert.equal(moved({ lat: 28, lon: 77 }, { lat: 28, lon: 77 }), 0);
  assert.equal(moved(null, { lat: 1, lon: 2 }), null); assert.equal(moved({ lat: null, lon: 1 }, { lat: 1, lon: 2 }), null);
  assert.ok((moved({ lat: 28, lon: 77 }, { lat: 28.01, lon: 77 }) ?? 0) > 1100);
  assert.deepEqual([null, 0, 250, 1500, 15000].map(distanceText), ["-", "did not move", "250 m", "1.50 km", "15.0 km"]);
});

test("opening a change puts that version against the one before it", () => {
  const vs = [{ v: 1 }, { v: 4 }, { v: 7 }, { v: 9 }];
  assert.deepEqual(defaultPair(vs), { past: 7, now: 9 });
  assert.deepEqual(defaultPair(vs, 4), { past: 1, now: 4 });
  assert.deepEqual(defaultPair(vs, 1), { past: null, now: 1 });
  assert.deepEqual(defaultPair(vs, 5), { past: 7, now: 9 });          // a version that is not shown: fall back to the newest two
  assert.deepEqual(defaultPair([]), { past: null, now: null });
});

test("a version is summed up in one line", () => {
  const c = (op: "ADDED" | "CHANGED" | "REMOVED") => ({ op, key: "k", old: null, new: null });
  assert.equal(versionSummary({ visible: false, has_previous: true, changes: [], displacement_m: null }), "Object deleted");
  assert.equal(versionSummary({ visible: true, has_previous: false, changes: [], displacement_m: null }), "First version shown");
  assert.equal(versionSummary({ visible: true, has_previous: true, changes: [c("ADDED"), c("ADDED"), c("CHANGED"), c("REMOVED")], displacement_m: 2200 }), "2 added, 1 changed, 1 removed, moved 2.20 km");
  assert.equal(versionSummary({ visible: true, has_previous: true, changes: [], displacement_m: 0 }), "No tag change (shape or members only)");
});

test("the chart puts past and now on one scale, and an empty day stays empty", () => {
  assert.deepEqual(barScale([{ now: 10, before: 5 }, { now: 0, before: 0 }, { now: 1, before: 10 }]), [{ now: 100, before: 50 }, { now: 0, before: 0 }, { now: 10, before: 100 }]);
  assert.deepEqual(barScale([{ now: 0, before: 0 }]), [{ now: 0, before: 0 }]); assert.equal(barScale([{ now: 1, before: 1000 }])[0].now, 4);
  const p = periodLabel({ now_from: "2026-11-16T00:00:00Z", now_to: "2026-11-23T00:00:00Z", before_from: "2026-11-09T00:00:00Z", before_to: "2026-11-16T00:00:00Z" });
  assert.ok(p.now.includes("-") && p.before.includes("-"));
});

test("a version is asked about at its own time; the newest version means now", () => {
  assert.equal(snapshotTime({ v: 2, ts: "2026-01-31T12:00:05Z" }, 3), "2026-01-31T12:00:05Z");
  assert.equal(snapshotTime({ v: 3, ts: "2026-02-01T00:00:00Z" }, 3), undefined);
  assert.equal(snapshotTime({ v: 1, ts: "junk" }, 3), undefined);
});

test("the XML diff marks the lines only in the past, only in now, and keeps the rest", () => {
  const d = xmlDiff("<way>\n<nd 1/>\n<nd 2/>\n<tag a/>\n</way>", "<way>\n<nd 1/>\n<nd 3/>\n<nd 2/>\n<tag b/>\n</way>");
  assert.deepEqual(d.map((l) => `${l.op[0]}:${l.text}`), ["s:<way>", "s:<nd 1/>", "a:<nd 3/>", "s:<nd 2/>", "d:<tag a/>", "a:<tag b/>", "s:</way>"]);
  assert.equal(d[2].past, null); assert.equal(d[2].now, 3); assert.equal(d[4].past, 4);
  assert.ok(xmlDiff("x", "x").every((l) => l.op === "same"));
  assert.deepEqual(xmlDiff("", "a").map((l) => l.op), ["add"]);
});

test("only the changed XML lines are kept, with a little context and a gap marker", () => {
  const lines = Array.from({ length: 20 }, (_, i) => `l${i}`).join("\n");
  const d = xmlDiff(lines, lines.replace("l10", "L10"));
  const c = xmlChangedOnly(d, 1);
  assert.deepEqual(c.map((l) => (l ? l.text : "…")), ["…", "l9", "l10", "L10", "l11", "…"]);
  assert.equal(xmlChangedOnly(xmlDiff("a\nb", "a\nb")).length, 0);
});

test("how much of a shape is new: positions in now that were not in the past, and the other way round", () => {
  const line = (c: number[][]) => [{ type: "Feature", geometry: { type: "LineString", coordinates: c }, properties: { role: "" } }] as never;
  assert.deepEqual(shapeChange(line([[1, 1], [2, 2], [3, 3]]), line([[1, 1], [2, 2], [4, 4], [5, 5]])), { added: 2, removed: 1, same: 2 });
});

test("a changeset's counts are put in words with their types", () => {
  const r = changeCounts({ create: { node: 1, way: 0, relation: 0 }, modify: { node: 0, way: 2, relation: 1 }, delete: { node: 0, way: 0, relation: 0 } });
  assert.deepEqual(r.map((x) => [x.action, x.word, x.total, x.detail]), [["create", "created", 1, "1 node"], ["modify", "modified", 3, "2 ways, 1 relation"], ["delete", "deleted", 0, ""]]);
});

test("run and stage durations read in plain words, and every stage of the OSM feed has a name", () => {
  assert.deepEqual([null, 0.2, 12, 95, 7200].map(secondsText), ["running", "<1 s", "12 s", "2 min", "2.0 h"]);
  for (const s of ["fetch_areas", "fetch_changes", "deliver_events", "deliver_status", "health"]) assert.ok(STAGE_WORD[s]);
});

test("a long tag text is summarised: the first changes shown, translated names counted, the rest hidden", () => {
  const long = ["ADDED admin_level=6", "ADDED boundary=administrative", "ADDED disputed=yes", "ADDED name=Central Sector", "ADDED name:ar=الهند", "ADDED name:zh=中国", "CHANGED source: 'a' -> 'b'", "REMOVED fixme=x"].join(" | ");
  const t = summariseTags(long, 4);
  assert.equal(t.shown.length, 4);
  assert.equal(t.translations.length, 2);
  assert.deepEqual(t.hidden, ["CHANGED source: 'a' -> 'b'", "REMOVED fixme=x"]);
  assert.deepEqual(t.counts, { ADDED: 6, CHANGED: 1, REMOVED: 1 });
  assert.deepEqual(summariseTags("NO TAG CHANGES").shown, ["NO TAG CHANGES"]);
});


test("sizes, retention times and schedule problems read in plain words", () => {
  assert.deepEqual([500, 2048, 5 * 1048576, 3 * 1073741824].map(bytesText), ["500 B", "2.0 KB", "5.0 MB", "3.00 GB"]);
  assert.deepEqual([0, 90, 365, 730, 45].map(retentionText), ["Keep for ever", "3 months", "1 year", "2 years", "45 days"]);
  assert.equal(yearEstimate(1000, 0), 365000); assert.equal(yearEstimate(1000, 90), 90000); assert.equal(yearEstimate(1000, 730), 365000);
  assert.equal(scheduleProblem("daily", [], 6), "Add at least one time of day."); assert.equal(scheduleProblem("daily", ["02:30"], 6), "");
  assert.equal(scheduleProblem("interval", [], 0.1), "Choose an interval between 15 minutes and 7 days."); assert.equal(scheduleProblem("manual", [], 0), "");
});

const line = (c: [number, number][]) => ({ type: "Feature", geometry: { type: "LineString", coordinates: c }, properties: { role: "" } }) as never;
const pt = (c: [number, number]) => ({ type: "Feature", geometry: { type: "Point", coordinates: c }, properties: { role: "" } }) as never;

test("a line against its edited self: unchanged, added and removed parts are told apart", () => {
  const past = [line([[0, 0], [1, 0], [2, 0], [3, 0]])];
  const now = [line([[0, 0], [1, 0], [2, 1], [3, 1]])];               // the first segment is kept; the rest was re-drawn
  const d = diffShapes(past, now);
  assert.equal(d.stats.same, 1); assert.equal(d.stats.added, 2); assert.equal(d.stats.removed, 2);
  assert.equal(d.same.length, 1); assert.equal(d.added.length, 1); assert.equal(d.removed.length, 1);        // consecutive segments of a kind are merged into one line
  assert.equal(diffText(d, true), "2 parts added · 2 removed · 1 unchanged");
  const same = diffShapes(past, past);
  assert.equal(same.stats.added + same.stats.removed, 0); assert.equal(diffText(same, true), "The shape did not change (tags or members only).");
  assert.equal(diffShapes([], now).stats.added, 3); assert.equal(diffText(diffShapes([], now), false), "No earlier version: everything here is new.");
});

test("a point that is somewhere else has moved, with a line between the two places", () => {
  const d = diffShapes([pt([77, 28])], [pt([77.001, 28])]);
  assert.equal(d.stats.movedPoints, 1); assert.equal(d.moved.length, 1);
  assert.ok(d.stats.movedMetres > 90 && d.stats.movedMetres < 110);
  assert.match(diffText(d, true), /^Moved 9\d m|^Moved 1\d\d m/);
  assert.equal(diffShapes([pt([1, 1])], [pt([1, 1])]).stats.movedPoints, 0);
  assert.deepEqual(boxOf([[1, 2], [3, 4], [0, 9]]), [[0, 2], [3, 9]]); assert.equal(boxOf([]), null);
});


test("a running check's progress: percentage, step, time gone and a time left once there is enough to guess", () => {
  const t0 = Date.parse("2026-11-24T10:00:00Z");
  assert.deepEqual(runProgress({ pct: 4, stage: "fetch_changes", since: "2026-11-24T10:00:00Z" }, t0 + 60_000), { pct: 4, step: 1, elapsedS: 60, etaS: null });           // too early to guess
  assert.deepEqual(runProgress({ pct: 50, stage: "deliver_events", since: "2026-11-24T10:00:00+00:00" }, t0 + 600_000), { pct: 50, step: 2, elapsedS: 600, etaS: 600 });
  assert.deepEqual(runProgress({ pct: 140, stage: null, since: null }), { pct: 100, step: 0, elapsedS: null, etaS: null });
  assert.equal(RUN_STEPS.length, 4);
});

test("a chosen date range: wins over the days, is checked, and reads in words", () => {
  const today = new Date("2026-11-24T10:00:00Z");
  assert.equal(isCustomPeriod({ from: "", to: "" }), false); assert.equal(isCustomPeriod({ from: "2026-11-01", to: "" }), true);
  assert.equal(periodProblem({ days: 7, from: "", to: "" }, today), "");
  assert.equal(periodProblem({ days: 0, from: "2026-11-20", to: "2026-11-10" }, today), "The start date is after the end date.");
  assert.equal(periodProblem({ days: 0, from: "2026-12-01", to: "" }, today), "The start date is in the future.");
  assert.equal(periodProblem({ days: 0, from: "2026-11-01", to: "2026-11-10" }, today), "");
  assert.deepEqual([{ days: 7, from: "", to: "" }, { days: 0, from: "2026-11-01", to: "2026-11-10" }, { days: 0, from: "2026-11-05", to: "2026-11-05" }, { days: 0, from: "2026-11-01", to: "" }, { days: 0, from: "", to: "2026-11-01" }].map(periodText),
    ["last 7 days", "2026-11-01 to 2026-11-10", "2026-11-05", "since 2026-11-01", "until 2026-11-01"]);
  assert.equal(isoDay(today), "2026-11-24");
});

test("changes can be ordered by time, movement, editor or name, and the arrows know their neighbours", () => {
  const c = (id: number, ts: string, editor: string, name: string, displacement = 0) => ({ type: "node" as const, osm_id: id, ts, editor, name, displacement });
  const rows = [c(1, "2026-11-20T10:00:00Z", "zed", "Beta", 5), c(2, "2026-11-22T10:00:00Z", "amy", "alpha", 900), c(3, "2026-11-21T10:00:00Z", "", "", 0)];
  const ids = (k: Parameters<typeof sortChanges>[1]) => sortChanges(rows, k).map((r) => r.osm_id);
  assert.deepEqual(ids("newest"), [2, 3, 1]); assert.deepEqual(ids("oldest"), [1, 3, 2]); assert.deepEqual(ids("moved"), [2, 1, 3]);
  assert.deepEqual(ids("editor"), [2, 1, 3]);                                     // no editor sorts last
  assert.deepEqual(ids("object"), [2, 1, 3]);                                     // alpha, Beta, then node/3 ("node/3" sorts after the names)
  assert.deepEqual(rows.map((r) => r.osm_id), [1, 2, 3]);                          // the loaded list itself is untouched
  assert.deepEqual(SORTS.map(([k]) => k), ["newest", "oldest", "moved", "editor", "object"]);
  assert.deepEqual(KIND_CHIPS.map((k) => k.id), ["All", "Sensitive", "ADDED", "CHANGED", "REMOVED"]);
  const nav = navigation(rows, (r) => String(r.osm_id), "2");
  assert.deepEqual([nav.index, nav.total, nav.prev?.osm_id, nav.next?.osm_id], [1, 3, 1, 3]);
  assert.deepEqual([navigation(rows, (r) => String(r.osm_id), "1").prev, navigation(rows, (r) => String(r.osm_id), "3").next], [null, null]);
  assert.equal(navigation(rows, (r) => String(r.osm_id), null).index, -1);
});

import { feasiblePadding, safeFit } from "./mapfit";
import { clampDockHeight, clampPanelWidth, structureDiff, structureOf, structureText } from "./logic";

test("zooming to a box never throws, even when MapLibre cannot fit it (the 'reading center' crash)", () => {
  const eased: { center: [number, number]; zoom: number }[] = [];
  const mapThat = (okAfter: number) => {
    let calls = 0;
    return { cameraForBounds: () => (++calls > okAfter ? { center: [78, 28] as [number, number], zoom: 9, bearing: 0 } : undefined), easeTo: (o: { center: [number, number]; zoom: number }) => { eased.push(o); } } as never;
  };
  const box: [[number, number], [number, number]] = [[77, 27], [79, 29]];
  assert.equal(safeFit(mapThat(0), box, { padding: { top: 80, left: 80, right: 80, bottom: 600 } }), true); assert.deepEqual(eased.pop()?.center, [78, 28]);       // fits at once
  assert.equal(safeFit(mapThat(2), box, { padding: { top: 80, left: 80, right: 80, bottom: 600 } }), true); assert.deepEqual(eased.pop()?.center, [78, 28]);       // after two smaller paddings
  assert.equal(safeFit(mapThat(99), box, { padding: 50, maxZoom: 9 }), true); assert.deepEqual(eased.pop(), { center: [78, 28], zoom: 9, duration: 0 } as never);   // last resort: centre on the box
  const throwing = { cameraForBounds: () => { throw new TypeError("Cannot read properties of undefined (reading 'center')"); }, easeTo: (o: { center: [number, number] }) => { eased.push(o as never); } } as never;
  assert.equal(safeFit(throwing, box), true);                                                                                                                   // even a throwing map is survived
  assert.equal(safeFit(null, box), false); assert.equal(safeFit(mapThat(0), null), false); assert.equal(safeFit(mapThat(0), [[NaN, 1], [2, 3]]), false);
});


test("padding is made feasible before MapLibre is asked, so it never logs 'cannot fit within canvas'", () => {
  const map = { getContainer: () => ({ clientWidth: 800, clientHeight: 500 }) } as never;
  assert.deepEqual(feasiblePadding(map, 50), { top: 50, left: 50, right: 50, bottom: 50 });                                  // small padding is untouched
  const p = feasiblePadding(map, { top: 90, left: 90, right: 90, bottom: 900 });                                              // a tall table over a short map
  assert.ok(p.bottom <= 500 * 0.45 && p.top + p.bottom <= 500 * 0.8 && p.left + p.right <= 800 * 0.8, JSON.stringify(p));
  assert.equal(feasiblePadding({ getContainer: () => ({ clientWidth: 0, clientHeight: 0 }) } as never, 80).left <= 0.25, true);  // a canvas with no size at all still gives something valid
});


test("the panel and the table keep to sensible sizes when dragged", () => {
  assert.equal(clampPanelWidth(100, 1600), 340); assert.equal(clampPanelWidth(448, 1600), 448); assert.equal(clampPanelWidth(2000, 1600), 900); assert.equal(clampPanelWidth(2000, 800), 680);
  assert.equal(clampDockHeight(10, 1000), 160); assert.equal(clampDockHeight(300, 1000), 300); assert.equal(clampDockHeight(900, 1000), 720);
});


test("the structure change of a way or relation is read from its XML at once, with no geometry", () => {
  const way = (refs: number[]) => `<osm><way id="9">${refs.map((r) => `<nd ref="${r}"/>`).join("")}<tag k="a" v="b"/></way></osm>`;
  assert.deepEqual(structureOf(way([1, 2, 3])), ["n1", "n2", "n3"]);
  const d = structureDiff(way([1, 2, 3, 4]), way([1, 2, 5, 6, 7]));
  assert.deepEqual(d, { unit: "nodes", past: 4, now: 5, added: 3, removed: 2, reordered: false });
  assert.equal(structureText(d!), "4 → 5 nodes: 3 added, 2 removed");
  assert.equal(structureText(structureDiff(way([1, 2, 3]), way([3, 2, 1]))!), "Same nodes, in a different order");
  assert.equal(structureText(structureDiff(way([1, 2]), way([1, 2]))!), "Same 2 nodes");
  assert.equal(structureText(structureDiff(null, way([1, 2, 3]))!), "3 nodes (created here)");
  const rel = `<osm><relation id="5"><member type="way" ref="10" role="outer"/><member type="node" ref="4" role="admin_centre"/></relation></osm>`;
  assert.deepEqual(structureOf(rel), ["w10", "n4"]); assert.equal(structureDiff(rel, rel)?.unit, "members");
  assert.equal(structureDiff('<osm><node id="1" lat="1" lon="2"/></osm>', '<osm><node id="1" lat="1" lon="3"/></osm>'), null);       // a point has no structure
});
