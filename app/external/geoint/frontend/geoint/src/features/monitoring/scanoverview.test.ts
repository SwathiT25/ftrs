import assert from "node:assert/strict";
import { test } from "node:test";
import { OUTCOME_TABS, emptyText, overviewQuery, shownText } from "./scanhistory";

const base = { outcome: "all" as const, query: "", since: "", until: "", limit: 50, offset: 0 };

test("the query leaves out every empty filter", () => {
  assert.equal(overviewQuery(base), "limit=50&offset=0");
  assert.equal(overviewQuery({ ...base, outcome: "attention", query: "  Rudok ", since: "2026-11-01", until: "2026-11-15", offset: 100 }), "limit=50&offset=100&outcome=attention&q=Rudok&since=2026-11-01&until=2026-11-15");
});

test("a half typed date is not sent", () => {
  assert.equal(overviewQuery({ ...base, since: "2026-11", until: "15-11-2026" }), "limit=50&offset=0");
});

test("the place name is encoded", () => assert.equal(overviewQuery({ ...base, query: "Amo Chu & co" }), "limit=50&offset=0&q=Amo+Chu+%26+co"));

test("the tabs are the server's outcomes, 'all' first, each with a hint", () => {
  assert.deepEqual(OUTCOME_TABS.map((t) => t.id), ["all", "changes", "finished", "attention", "active"]);
  assert.ok(OUTCOME_TABS.every((t) => t.label && t.hint.length > 10));
});

test("empty and paging texts", () => {
  assert.equal(emptyText(base), "No scans yet.");
  assert.equal(emptyText({ ...base, query: "x" }), "No scans match these filters.");
  assert.equal(emptyText({ ...base, outcome: "active" }), "No scans match these filters.");
  assert.equal(shownText(50, 1635), "Showing 50 of 1,635");
});
