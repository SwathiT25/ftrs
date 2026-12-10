import assert from "node:assert/strict";
import { test } from "node:test";
import { describeActivity, operationNameIndex, type Activity } from "./activity";

const event = (action: string, details: Record<string, unknown> = {}): Activity => ({
  audit_id: "audit-1", action, actor: "user:reviewer@example.org", entity_type: "operation", entity_id: "op-42", details, created_at: null,
});

test("activity descriptions give place and operation deletes useful names and counts", () => {
  assert.equal(describeActivity(event("location.delete", { name: "Torsa Valley" })), "Removed place “Torsa Valley”");
  assert.equal(describeActivity(event("operation.delete", { name: "Border north", targets: 3 })), "Removed scan operation “Border north” · 3 targets released");
});

test("operation runs identify the operation, queue size, and scan run", () => {
  assert.equal(describeActivity(event("operation.run", { name: "Upper region", targets: 4, run_id: "run-5" })), "Started “Upper region” · 4 targets queued · scan run run-5");
});

test("older operation audit rows reuse the name from the operation creation event", () => {
  const olderRun = event("operation.run", { targets: 2, run_id: "run-4" });
  const created = { ...event("operation.create", { name: "Western corridor" }), created_at: "2026-10-22T10:00:00Z" };
  const names = operationNameIndex([olderRun, created]);
  assert.equal(describeActivity(olderRun, names), "Started “Western corridor” · 2 targets queued · scan run run-4");
});

test("a pending cancellation explains why the active place is allowed to finish", () => {
  assert.equal(describeActivity(event("scan.cancel", { stopping: true })), "Asked scan run #op-42 to stop · the place already in progress will finish first");
});
