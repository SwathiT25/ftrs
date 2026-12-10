import test from "node:test";
import assert from "node:assert/strict";
import { fromApiIso, relativeTime, toApiIso, toLocalInput, validateAttributesJson } from "./format";

test("toApiIso converts a local datetime to the 6-digit-microsecond UTC shape", () => {
  const out = toApiIso("2026-03-04T05:06");
  assert.ok(out);
  assert.match(out, /^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}\.000000Z$/);
  assert.equal(new Date(out).getTime(), new Date(2026, 2, 4, 5, 6, 0).getTime());
});

test("toApiIso accepts seconds and date-only values", () => {
  const a = toApiIso("2026-03-04T05:06:07");
  assert.ok(a);
  assert.equal(new Date(a).getTime(), new Date(2026, 2, 4, 5, 6, 7).getTime());
  const b = toApiIso("2026-03-04");
  assert.ok(b);
  assert.equal(new Date(b).getTime(), new Date(2026, 2, 4, 0, 0, 0).getTime());
});

test("toApiIso rejects empty and invalid input", () => {
  assert.equal(toApiIso(""), null);
  assert.equal(toApiIso(null), null);
  assert.equal(toApiIso("not a date"), null);
  assert.equal(toApiIso("2026-02-31T10:00"), null);
});

test("fromApiIso and toLocalInput round-trip", () => {
  const iso = toApiIso("2026-07-08T09:10");
  assert.ok(iso);
  assert.equal(toLocalInput(iso), "2026-07-08T09:10");
  assert.equal(fromApiIso(iso)?.getTime(), new Date(2026, 6, 8, 9, 10).getTime());
  assert.equal(fromApiIso(null), null);
  assert.equal(fromApiIso("garbage"), null);
  assert.equal(toLocalInput(undefined), "");
});

test("relativeTime formats past and future", () => {
  const now = Date.UTC(2026, 0, 10, 12, 0, 0);
  const at = (ms: number) => new Date(now + ms).toISOString();
  assert.equal(relativeTime(at(-10_000), now), "just now");
  assert.equal(relativeTime(at(-5 * 60_000), now), "5 minutes ago");
  assert.equal(relativeTime(at(3 * 86_400_000), now), "in 3 days");
  assert.equal(relativeTime(at(-2 * 3_600_000), now), "2 hours ago");
  assert.equal(relativeTime(null, now), "");
  assert.equal(relativeTime("nope", now), "");
});

test("validateAttributesJson accepts objects and empty input", () => {
  assert.deepEqual(validateAttributesJson(""), { ok: true, value: {} });
  assert.deepEqual(validateAttributesJson('{"team":"ops"}'), { ok: true, value: { team: "ops" } });
});

test("validateAttributesJson rejects non-objects, bad JSON and oversize input", () => {
  for (const bad of ["[1]", "3", "null", '"x"', "{oops"]) {
    const r = validateAttributesJson(bad);
    assert.equal(r.ok, false, bad);
  }
  const big = JSON.stringify({ k: "x".repeat(4100) });
  const r = validateAttributesJson(big);
  assert.equal(r.ok, false);
  const multi = JSON.stringify({ k: "é".repeat(2100) }); // ~4.2 KB in UTF-8 but < 4096 chars
  assert.equal(validateAttributesJson(multi).ok, false);
});
