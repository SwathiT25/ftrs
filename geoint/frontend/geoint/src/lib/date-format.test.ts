import assert from "node:assert/strict";
import test from "node:test";
import { formatDate, formatDatesInText, formatDateTime, formatLocalDateTimeValue, maskDateInput, parseDate, parseLocalDateTime } from "./date-format";

test("dates read dd-mm-yyyy, and a plain ISO date is never shifted by the time zone", () => {
  assert.equal(formatDate("2026-09-25"), "25-09-2026");
  assert.equal(formatDate("2026-01-01"), "01-01-2026");
  assert.equal(formatDate(new Date(2026, 8, 5)), "05-09-2026");
  assert.equal(formatDate("not a date", "—"), "—");
  assert.equal(formatDate(null, "—"), "—");
  assert.equal(formatDateTime(new Date(2026, 8, 5, 4, 7)), "05-09-2026 04:07");
});

test("dates inside sentences change, ids and file names do not", () => {
  assert.equal(formatDatesInText("No picture for 2026-10-06 on the NAS (2026-09-25 to 2026-09-27)."), "No picture for 06-10-2026 on the NAS (25-09-2026 to 27-09-2026).");
  assert.equal(formatDatesInText("Mugu_2026-09-25_2026-09-27_mccanet"), "Mugu_2026-09-25_2026-09-27_mccanet");
  assert.equal(formatDatesInText("run-2026-09-25"), "run-2026-09-25");
});

test("typed dates are read back, impossible ones are refused", () => {
  assert.equal(parseDate("25-09-2026"), "2026-09-25");
  assert.equal(parseDate("5/9/2026"), "2026-09-05");
  assert.equal(parseDate("31-02-2026"), null);
  assert.equal(parseDate("2026-09-25"), "2026-09-25");   // an ISO date (pasted or from a date field) is accepted since 2026-10-31
  assert.equal(parseDate("2026-02-30"), null);            // ...but an impossible one is still refused
  assert.equal(parseDate("25-09-26"), null);
});

test("date-time values and the typing mask", () => {
  assert.equal(formatLocalDateTimeValue("2026-09-25T14:05"), "25-09-2026 14:05");
  assert.equal(parseLocalDateTime("25-09-2026 14:05"), "2026-09-25T14:05");
  assert.equal(parseLocalDateTime("25-09-2026"), "2026-09-25T00:00");
  assert.equal(parseLocalDateTime("25-09-2026 25:00"), null);
  assert.equal(maskDateInput("25092026"), "25-09-2026");
  assert.equal(maskDateInput("2509"), "25-09");
  assert.equal(maskDateInput("25-09-20269"), "25-09-2026");
  assert.equal(maskDateInput("1-10-2026"), "1-10-2026");
  assert.equal(maskDateInput("1-"), "1-");
  assert.equal(maskDateInput("01-02-"), "01-02-");
  assert.equal(maskDateInput("01-022"), "01-02-2");
  assert.equal(maskDateInput("01-02-2026"), "01-02-2026");
});

test("the date-time typing mask", async () => {
  const { maskDateTimeInput } = await import("./date-format");
  assert.equal(maskDateTimeInput("250920261405"), "25-09-2026 14:05");
  assert.equal(maskDateTimeInput("2509202614"), "25-09-2026 14");
  assert.equal(maskDateTimeInput("2509"), "25-09");
  assert.equal(maskDateTimeInput("1-10-2026 14:05"), "1-10-2026 14:05");
});

test("every other style of date in a sentence also becomes dd-mm-yyyy", () => {
  assert.equal(formatDatesInText("Detected 2026-09-25T14:05:09Z by the scan"), "Detected 25-09-2026 14:05:09 by the scan");
  assert.equal(formatDatesInText("Between Sep 25, 2026 and October 3rd, 2026"), "Between 25-09-2026 and 03-10-2026");
  assert.equal(formatDatesInText("on 4 February 2026 and 27 May, 2026"), "on 04-02-2026 and 27-05-2026");
  assert.equal(formatDatesInText("09/01/2026 and 09-10-2026"), "09-01-2026 and 09-10-2026");
  assert.equal(formatDatesInText("May the 5 be with you, 5 may be"), "May the 5 be with you, 5 may be");
});
