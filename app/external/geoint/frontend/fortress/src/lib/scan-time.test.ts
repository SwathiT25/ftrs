import assert from "node:assert/strict";
import { test } from "node:test";
import { elapsedText, utcMillis } from "./scan-time";

test("utcMillis: a timestamp without a zone is UTC, one with a zone is left alone", () => {
  assert.equal(utcMillis("2026-11-12T05:48:59"), Date.parse("2026-11-12T05:48:59Z"));
  assert.equal(utcMillis("2026-11-12 05:48:59.261804"), Date.parse("2026-11-12T05:48:59.261Z"));
  assert.equal(utcMillis("2026-11-12T05:48:59Z"), Date.parse("2026-11-12T05:48:59Z"));
  assert.equal(utcMillis("2026-11-12T11:18:59+05:30"), Date.parse("2026-11-12T05:48:59Z"));
});

test("elapsedText: a place running for 58 s reads 58 s whatever the browser's time zone (it showed 329m 58s in India)", () => {
  const savedZone = process.env.TZ;
  const savedNow = Date.now;
  try {
    Date.now = () => Date.parse("2026-11-12T05:49:57Z");
    for (const zone of ["Asia/Kolkata", "America/Los_Angeles", "UTC"]) {
      process.env.TZ = zone;
      assert.equal(elapsedText("2026-11-12T05:48:59.261804"), "58s", zone);
    }
  } finally {
    Date.now = savedNow;
    if (savedZone === undefined) delete process.env.TZ; else process.env.TZ = savedZone;
  }
});

test("elapsedText: a finished place shows its own duration; no start shows nothing; garbage shows nothing", () => {
  assert.equal(elapsedText("2026-11-12T05:48:59", "2026-11-12T05:51:04"), "2m 5s");
  assert.equal(elapsedText(null), "");
  assert.equal(elapsedText("not a date"), "");
});
