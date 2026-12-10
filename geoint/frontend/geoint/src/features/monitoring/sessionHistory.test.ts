import assert from "node:assert/strict";
import { test } from "node:test";
import { inThisSession, rememberComparison, sessionComparisonIds } from "./sessionHistory";

function fakeStorage() {
  const data = new Map<string, string>();
  return { getItem: (k: string) => data.get(k) ?? null, setItem: (k: string, v: string) => { data.set(k, v); }, removeItem: (k: string) => { data.delete(k); } };
}

test("a comparison started in this session is remembered once, newest last", () => {
  (globalThis as unknown as { window: unknown }).window = { sessionStorage: fakeStorage() };
  assert.equal(inThisSession("a"), false);
  rememberComparison("a"); rememberComparison("b"); rememberComparison("a");
  assert.deepEqual([...sessionComparisonIds()], ["b", "a"]);
  assert.equal(inThisSession("b"), true);
});

test("blocked or broken storage never throws", () => {
  (globalThis as unknown as { window: unknown }).window = { sessionStorage: { getItem: () => { throw new Error("blocked"); }, setItem: () => { throw new Error("blocked"); } } };
  assert.doesNotThrow(() => rememberComparison("x"));
  assert.deepEqual([...sessionComparisonIds()], []);
  (globalThis as unknown as { window: unknown }).window = { sessionStorage: { getItem: () => "{not json", setItem: () => undefined } };
  assert.deepEqual([...sessionComparisonIds()], []);
});
