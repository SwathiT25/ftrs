import assert from "node:assert/strict";
import { test } from "node:test";
import { percent, value } from "./ScanProgress";

// ---------------------------------------------------------------------------
// value
// ---------------------------------------------------------------------------
test("value: returns empty string for null/undefined run", () => {
  assert.equal(value(null, "key"), "");
  assert.equal(value(undefined, "key"), "");
});

test("value: returns string value for existing key", () => {
  const run = { key: "test-value", other: "other-value" };
  assert.equal(value(run, "key"), "test-value");
  assert.equal(value(run, "other"), "other-value");
});

test("value: returns empty string for missing key", () => {
  const run = { key: "test-value" };
  assert.equal(value(run, "missing"), "");
});

test("value: converts numbers to strings", () => {
  const run = { count: 42, progress: 75.5 };
  assert.equal(value(run, "count"), "42");
  assert.equal(value(run, "progress"), "75.5");
});

// ---------------------------------------------------------------------------
// percent
// ---------------------------------------------------------------------------
test("percent: returns 0 for null/undefined run", () => {
  assert.equal(percent(null), 0);
  assert.equal(percent(undefined), 0);
});

test("percent: returns 0 for missing progress_percent", () => {
  const run = {};
  assert.equal(percent(run), 0);
});

test("percent: returns 0 for invalid progress_percent", () => {
  const run = { progress_percent: "invalid" };
  assert.equal(percent(run), 0);
});

test("percent: returns 0 for negative progress_percent", () => {
  const run = { progress_percent: -10 };
  assert.equal(percent(run), 0);
});

test("percent: returns 100 for progress_percent over 100", () => {
  const run = { progress_percent: 150 };
  assert.equal(percent(run), 100);
});

test("percent: returns exact value for valid progress_percent", () => {
  const run = { progress_percent: 50 };
  assert.equal(percent(run), 50);
  const run2 = { progress_percent: 75.5 };
  assert.equal(percent(run2), 75.5);
});

test("percent: returns 100 for exactly 100", () => {
  const run = { progress_percent: 100 };
  assert.equal(percent(run), 100);
});

// ---------------------------------------------------------------------------
// Edge cases
// ---------------------------------------------------------------------------
test("percent: handles very small values", () => {
  const run = { progress_percent: 0.001 };
  assert.equal(percent(run), 0.001);
});

test("percent: handles very large values", () => {
  const run = { progress_percent: 999999 };
  assert.equal(percent(run), 100);
});

test("percent: handles NaN", () => {
  const run = { progress_percent: NaN };
  assert.equal(percent(run), 0);
});

test("percent: handles Infinity", () => {
  const run = { progress_percent: Infinity };
  assert.equal(percent(run), 100);
});

test("percent: handles negative Infinity", () => {
  const run = { progress_percent: -Infinity };
  assert.equal(percent(run), 0);
});

