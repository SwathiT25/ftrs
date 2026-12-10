import assert from "node:assert/strict";
import { test } from "node:test";
import { changeTag, cloudTag, percentText, snowTag } from "./tags";

test("percentages read naturally", () => {
  assert.equal(percentText(0), "0%");
  assert.equal(percentText(0.004), "<0.01%");
  assert.equal(percentText(0.0413), "0.04%");
  assert.equal(percentText(8), "8%");
  assert.equal(percentText(12.46), "12.5%");
});

test("the Change label is the changed share, 0% when computed as none, nothing when not stored", () => {
  assert.equal(changeTag(21000, 2, 5e7, "found")?.text, "0.04%");
  assert.equal(changeTag(0, 0, 5e7, "none")?.text, "0%");                 // computed, and nothing changed
  assert.equal(changeTag(0, 0, null, "unavailable"), null);               // not stored: no label, never "no data"
  assert.equal(changeTag(900, 1, null, "found")?.text, "900 m²");           // no valid area known: show the area instead
});

test("the Cloud label is the cloud share, 0% when clear, nothing when unknown", () => {
  assert.equal(cloudTag(0, "none")?.text, "0%");
  assert.equal(cloudTag(8, "found")?.text, "8%");
  assert.equal(cloudTag(null, "unknown"), null);
  assert.match(cloudTag(12, "not_stored")?.title ?? "", /outline was not kept/);
});

test("the Snow label is the snow share, 0% when snow-free, nothing when it was not measured", () => {
  assert.equal(snowTag(0, "none")?.text, "0%");
  assert.equal(snowTag(10.87, "found")?.text, "10.9%");
  assert.equal(snowTag(null, "unknown"), null);
  assert.match(snowTag(12, "not_stored")?.title ?? "", /outline was not kept/);
});
