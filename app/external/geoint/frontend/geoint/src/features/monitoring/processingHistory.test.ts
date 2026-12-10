import assert from "node:assert/strict";
import { test } from "node:test";
import { inScope } from "./processingHistory";
import { daysText, madeByText, type Analysis } from "./uploads";

const row = (id: string, created: string | null, over: Partial<Analysis> = {}): Analysis => ({ analysis_id: id, owner: "user:a", kind: "area", label: id, status: "completed", model: null, threshold: null, file_id: null, stats: {}, error: null, created_at: created, expires_at: null, ...over });

test("This session shows only the comparisons started in it, newest first", () => {
  const rows = [row("old", "2026-11-10 09:00:00"), row("mine1", "2026-11-17 10:00:00"), row("mine2", "2026-11-17 12:00:00")];
  const mine = new Set(["mine1", "mine2"]);
  assert.deepEqual(inScope(rows, "session", (id) => mine.has(id)).map((r) => r.analysis_id), ["mine2", "mine1"]);
  assert.deepEqual(inScope(rows, "kept", (id) => mine.has(id)).map((r) => r.analysis_id), ["mine2", "mine1", "old"]);
  assert.deepEqual(inScope(rows, "everyone", () => false).map((r) => r.analysis_id), ["mine2", "mine1", "old"]);
  assert.deepEqual(inScope([], "session", () => true), []);
});

test("a row with no time sorts last and nothing is mutated", () => {
  const rows = [row("none", null), row("t", "2026-11-17 10:00:00")];
  assert.deepEqual(inScope(rows, "kept", () => false).map((r) => r.analysis_id), ["t", "none"]);
  assert.deepEqual(rows.map((r) => r.analysis_id), ["none", "t"]);
});

test("how a comparison was made, in words", () => {
  assert.equal(madeByText(row("a", null, { stats: { source: "drawn" } })), "Drawn polygon");
  assert.equal(madeByText(row("a", null, { stats: { source: "file" } })), "Uploaded shape");
  assert.equal(madeByText(row("a", null, { kind: "located", stats: {} })), "Uploaded pictures");
  assert.equal(madeByText(row("a", null, { kind: "area", stats: {} })), "Drawn polygon");               // an older record with no source
});

test("the days a comparison used", () => {
  const f = (v: string) => v.slice(5);
  assert.equal(daysText(row("a", null, { stats: { before_date: "2026-01-10", after_date: "2026-06-10" } }), f), "01-10 → 06-10");
  assert.equal(daysText(row("a", null, { stats: { before_date: "2026-01-10" } }), f), "01-10");
  assert.equal(daysText(row("a", null, { stats: {} }), f), "");
});
