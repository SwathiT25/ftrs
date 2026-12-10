import assert from "node:assert/strict";
import { test } from "node:test";
import { scheduleOf, type ScheduleValue } from "./SchedulePicker";

// ---------------------------------------------------------------------------
// scheduleOf
// ---------------------------------------------------------------------------
test("scheduleOf: creates default schedule from empty object", () => {
  const result = scheduleOf({});
  assert.equal(result.frequency, "daily");
  assert.deepEqual(result.weekdays, [0, 1, 2, 3, 4, 5, 6]);
  assert.equal(result.monthday, 1);
});

test("scheduleOf: preserves weekly frequency and weekdays", () => {
  const result = scheduleOf({ frequency: "weekly", weekdays: [1, 3, 5] });
  assert.equal(result.frequency, "weekly");
  assert.deepEqual(result.weekdays, [1, 3, 5]);
  assert.equal(result.monthday, 1);
});

test("scheduleOf: preserves monthly frequency and monthday", () => {
  const result = scheduleOf({ frequency: "monthly", monthday: 15 });
  assert.equal(result.frequency, "monthly");
  assert.deepEqual(result.weekdays, [0, 1, 2, 3, 4, 5, 6]);
  assert.equal(result.monthday, 15);
});

test("scheduleOf: defaults to daily for unknown frequency", () => {
  const result = scheduleOf({ frequency: "unknown" as "daily" });
  assert.equal(result.frequency, "daily");
});

test("scheduleOf: uses provided weekdays for daily frequency", () => {
  const result = scheduleOf({ frequency: "daily", weekdays: [1, 2, 3] });
  assert.equal(result.frequency, "daily");
  assert.deepEqual(result.weekdays, [1, 2, 3]);
});

// ---------------------------------------------------------------------------
// ScheduleValue type
// ---------------------------------------------------------------------------
test("ScheduleValue: has correct structure", () => {
  const schedule: ScheduleValue = {
    frequency: "daily",
    weekdays: [0, 1, 2, 3, 4, 5, 6],
    monthday: 1,
  };
  assert.equal(schedule.frequency, "daily");
  assert.ok(Array.isArray(schedule.weekdays));
  assert.equal(schedule.monthday, 1);
});

test("ScheduleValue: accepts weekly frequency", () => {
  const schedule: ScheduleValue = {
    frequency: "weekly",
    weekdays: [1, 3, 5],
    monthday: 1,
  };
  assert.equal(schedule.frequency, "weekly");
});

test("ScheduleValue: accepts monthly frequency", () => {
  const schedule: ScheduleValue = {
    frequency: "monthly",
    weekdays: [],
    monthday: 15,
  };
  assert.equal(schedule.frequency, "monthly");
  assert.equal(schedule.monthday, 15);
});

// ---------------------------------------------------------------------------
// Edge cases
// ---------------------------------------------------------------------------
test("scheduleOf: handles null/undefined weekdays", () => {
  const result = scheduleOf({ frequency: "daily", weekdays: null as unknown as number[] });
  assert.deepEqual(result.weekdays, [0, 1, 2, 3, 4, 5, 6]);
});

test("scheduleOf: handles null/undefined monthday", () => {
  const result = scheduleOf({ frequency: "monthly", monthday: null as unknown as number });
  assert.equal(result.monthday, 1);
});
