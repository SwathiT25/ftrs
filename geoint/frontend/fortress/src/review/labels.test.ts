import assert from "node:assert/strict";
import test from "node:test";
import { FEEDBACK_STATUS_COLORS, feedbackMapStyle, GIAS_FEEDBACK_LABELS, UNLABELED_FEEDBACK_COLOR } from "./labels";

test("unlabeled model shapes remain visibly green without assigning a GIAS class", () => {
  const style = feedbackMapStyle({ status: "kept" });
  assert.equal(style.fill, UNLABELED_FEEDBACK_COLOR);
  assert.equal(style.stroke, FEEDBACK_STATUS_COLORS.unchanged);
});

test("an Infrastructure correction keeps its GIAS colour visible on edited geometry", () => {
  const style = feedbackMapStyle({ label_id: "infrastructure", label: "Infrastructure", status: "edited" });
  assert.equal(style.fill, "#b91c1c");
  assert.equal(style.stroke, "#b91c1c");
  assert.ok(style.strokeWidth < 1.5);
});

test("a shape keeps its class colour whatever its status; only the deleted outline is red", () => {
  for (const status of ["unchanged", "edited", "added"]) {
    assert.equal(feedbackMapStyle({ status, label_id: "road" }).stroke, GIAS_FEEDBACK_LABELS[0].color);
    assert.equal(feedbackMapStyle({ status }).stroke, UNLABELED_FEEDBACK_COLOR);          // no class yet: one constant colour, not a status colour
  }
  const removed = feedbackMapStyle({ status: "ghost-removed" });
  assert.equal(removed.fill, FEEDBACK_STATUS_COLORS.removed);
  assert.equal(removed.stroke, FEEDBACK_STATUS_COLORS.removed);
});
