import assert from "node:assert/strict";
import { test } from "node:test";
import type { RgbPlan } from "./api";
import { pickProblem, setsFor, startPick, withPick } from "./rgb-logic";

const plan: RgbPlan = { region_id: 1, name: "R", nights: [], usable: ["2026-11-01", "2026-11-03", "2026-11-05", "2026-11-09"], triplets: [["a", "b", "c"], ["b", "c", "d"]], random: [["a", "c", "d"]], min_coverage: 0.4 };

test("each mode steps through its own sets", () => {
  assert.equal(setsFor("sliding", plan, []).length, 2);
  assert.deepEqual(setsFor("random", plan, []), [["a", "c", "d"]]);
  assert.deepEqual(setsFor("choose", plan, ["x", "y", "z"]), [["x", "y", "z"]]);
  assert.deepEqual(setsFor("choose", plan, ["x", "x", "z"]), []);
  assert.deepEqual(setsFor("sliding", null, []), []);
});
test("choose starts from the newest three usable nights (Red=T, Green=T-1, Blue=T-2)", () => {
  assert.deepEqual(startPick(plan), ["2026-11-09", "2026-11-05", "2026-11-03"]);
  assert.deepEqual(startPick({ ...plan, usable: ["a", "b"] }), []);
});
test("the same night twice is a problem, one pick replaces one slot", () => {
  assert.equal(pickProblem(["a", "b", "c"]), "");
  assert.match(pickProblem(["a", "a", "c"]), /different/);
  assert.match(pickProblem([]), /three/);
  assert.deepEqual(withPick(["a", "b", "c"], 1, "z"), ["a", "z", "c"]);
});
