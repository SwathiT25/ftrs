import assert from "node:assert/strict";
import test from "node:test";
import { guardQueryRenderedFeatures, isStaleTileLookupError } from "./safe-query";

test("a stale label tile lookup answers 'no features' instead of throwing", () => {
  const map = { queryRenderedFeatures: () => { throw new Error("Out of bounds. Index requested n=0 can't be >= this._numberToString.length 0"); } };
  assert.deepEqual(guardQueryRenderedFeatures(map).queryRenderedFeatures([0, 0]), []);
});

test("normal results pass through and other errors still throw", () => {
  const ok = guardQueryRenderedFeatures({ queryRenderedFeatures: (_p: unknown, o: unknown) => [{ o }] });
  assert.deepEqual(ok.queryRenderedFeatures([1, 1], { layers: ["a"] }), [{ o: { layers: ["a"] } }]);
  const bad = guardQueryRenderedFeatures({ queryRenderedFeatures: () => { throw new Error("boom"); } });
  assert.throws(() => bad.queryRenderedFeatures([0, 0]), /boom/);
  assert.equal(isStaleTileLookupError(new Error("boom")), false);
});
