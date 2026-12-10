import assert from "node:assert/strict";
import { test } from "node:test";
import { formatDate, parseDate, maskDateInput } from "./DateInput";

// ---------------------------------------------------------------------------
// formatDate
// ---------------------------------------------------------------------------
test("formatDate: formats ISO date to dd-mm-yyyy", () => {
  assert.equal(formatDate("2025-10-31"), "31-10-2025");
  assert.equal(formatDate("2025-01-01"), "01-01-2025");
  assert.equal(formatDate("2025-12-31"), "31-12-2025");
});

test("formatDate: handles empty string", () => {
  assert.equal(formatDate(""), "");
});

test("formatDate: handles null/undefined", () => {
  assert.equal(formatDate(null as unknown as string), "");
});

// ---------------------------------------------------------------------------
// parseDate
// ---------------------------------------------------------------------------
test("parseDate: parses dd-mm-yyyy to ISO", () => {
  assert.equal(parseDate("31-10-2025"), "2025-10-31");
  assert.equal(parseDate("01-01-2025"), "2025-01-01");
  assert.equal(parseDate("15-06-2024"), "2024-06-15");
});

test("parseDate: returns null for invalid dates", () => {
  assert.equal(parseDate("32-10-2025"), null); // Invalid day
  assert.equal(parseDate("31-13-2025"), null); // Invalid month
  assert.equal(parseDate("01-01-99999"), null); // Invalid year
  assert.equal(parseDate(""), null); // Empty string
  assert.equal(parseDate("invalid"), null); // Invalid format
});

test("parseDate: handles single digit days and months", () => {
  assert.equal(parseDate("1-1-2025"), "2025-01-01");
  assert.equal(parseDate("1-10-2025"), "2025-10-01");
  assert.equal(parseDate("10-1-2025"), "2025-01-10");
});

// ---------------------------------------------------------------------------
// maskDateInput
// ---------------------------------------------------------------------------
test("maskDateInput: adds separators automatically", () => {
  assert.equal(maskDateInput("31102025"), "31-10-2025");
  assert.equal(maskDateInput("311025"), "31-10-25");
  assert.equal(maskDateInput("311"), "31-1");
});

test("maskDateInput: prevents invalid characters", () => {
  assert.equal(maskDateInput("31a10a2025"), "31-10-2025");
  assert.equal(maskDateInput("abc"), "");
});

test("maskDateInput: limits to 10 characters", () => {
  assert.equal(maskDateInput("3110202512345"), "31-10-2025");
});

test("maskDateInput: handles partial input", () => {
  assert.equal(maskDateInput("3"), "3");
  assert.equal(maskDateInput("31"), "31");
  assert.equal(maskDateInput("31-"), "31-");
  assert.equal(maskDateInput("31-1"), "31-1");
  assert.equal(maskDateInput("31-10"), "31-10");
  assert.equal(maskDateInput("31-10-"), "31-10-");
});

test("parseDate: handles ISO format yyyy-mm-dd", () => {
  assert.equal(parseDate("2025-10-31"), "2025-10-31");
  assert.equal(parseDate("2025-01-01"), "2025-01-01");
});

test("maskDateInput: converts pasted ISO format to dd-mm-yyyy", () => {
  assert.equal(maskDateInput("2025-10-31"), "31-10-2025");
});

// ---------------------------------------------------------------------------
// Round-trip: format and parse
// ---------------------------------------------------------------------------
test("formatDate and parseDate are inverses", () => {
  const iso = "2025-10-31";
  const formatted = formatDate(iso);
  const parsed = parseDate(formatted);
  assert.equal(parsed, iso);
});

test("formatDate and parseDate with multiple dates", () => {
  const dates = ["2025-01-01", "2025-06-15", "2025-12-31", "2024-02-29"];
  dates.forEach((iso) => {
    const formatted = formatDate(iso);
    const parsed = parseDate(formatted);
    assert.equal(parsed, iso, `Failed for ${iso}`);
  });
});
