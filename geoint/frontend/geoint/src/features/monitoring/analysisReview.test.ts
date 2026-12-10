import assert from "node:assert/strict";
import { test } from "node:test";
import { hasAnalysisReview, openAnalysisReview, reviewable } from "./analysisReview";
import { setActiveCustomer } from "../../modules/registry";

const done = (located: boolean, status = "completed") => ({ status, stats: { located } });

test("only a finished comparison whose pictures have a position can be reviewed on the map", () => {
  assert.equal(reviewable(done(true)), true);
  assert.equal(reviewable(done(false)), false);                  // plain pictures: pixels, not map coordinates
  assert.equal(reviewable(done(true, "running")), false);
  assert.equal(reviewable(done(true, "failed")), false);
});

test("without a customer hook nothing opens; with one, the key is passed and 'false' means the person stayed", async () => {
  setActiveCustomer(null as never);
  assert.equal(hasAnalysisReview(), false);
  assert.equal(await openAnalysisReview("a1"), false);
  const seen: string[] = [];
  setActiveCustomer({ id: "t", featureHooks: { openAnalysisReview: (id: string) => { seen.push(id); } } } as never);
  assert.equal(hasAnalysisReview(), true);
  assert.equal(await openAnalysisReview("a1"), true);
  setActiveCustomer({ id: "t", featureHooks: { openAnalysisReview: async () => false } } as never);
  assert.equal(await openAnalysisReview("a2"), false);
  assert.deepEqual(seen, ["a1"]);
  setActiveCustomer(null as never);
});
