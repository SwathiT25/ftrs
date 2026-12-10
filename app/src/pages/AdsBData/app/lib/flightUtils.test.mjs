import test from 'node:test';
import assert from 'node:assert/strict';
import { readFile } from 'node:fs/promises';
import { clampUtcDateAndMinutes, getFlightColor, getFlightStatus, getHistoricalQueryWindow, getPlaybackRollover, getTodayDateStr, getTodayUtcDateStr, getVisibleTimeWindow, isCurrentRequest, mapRowToFlight, mapZoneEventsToStrips } from './flightUtils.js';

const flightContextSource = await readFile(new URL('../context/FlightContext.jsx', import.meta.url), 'utf8');

test('boundary anomaly remains visible regardless of nationality-like client fields', () => {
  for (const fixture of [
    { hex: '40ABCD', reg_country: 'United Kingdom', anomaly_type: 'boundary_violation' },
    { hex: '60ABCD', callsign: 'TUA123', anomaly_type: 'unauthorized_boundary_crossing' },
    { hex: '80ABCD', registration: 'VT-ABC', anomaly_type: 'repeat_incursion' },
  ]) assert.equal(getFlightColor(fixture), '#ef4444');
});

test('invalid hex does not invent nationality or suppress an anomaly', () => {
  const fixture = { hex: '40ABCDEF', anomaly_type: 'boundary_violation' };
  assert.equal(getFlightColor(fixture), '#ef4444');
  assert.equal(mapRowToFlight(fixture).reg_country, undefined);
});

test('all three emergency squawks are critical anomalies', () => {
  for (const squawk of ['7500', '7600', '7700']) assert.equal(getFlightStatus({ squawk }), 'anomaly');
});

test('ADS-B date default follows IST across UTC midnight', () => {
  assert.equal(getTodayDateStr(new Date('2026-10-02T20:00:00.000Z')), '2026-10-03');
  assert.equal(getTodayDateStr(new Date('2026-10-02T17:59:59.000Z')), '2026-10-02');
});

test('timeline date cap follows UTC day without changing the existing IST helper', () => {
  const now = new Date('2026-10-02T20:00:00.000Z');
  assert.equal(getTodayUtcDateStr(now), '2026-10-02');
  assert.equal(getTodayDateStr(now), '2026-10-03');
});

test('UTC day/minute clamp caps a short just-after-midnight window at the exact current time', () => {
  const now = new Date('2026-10-03T00:00:20.000Z');
  const requested = clampUtcDateAndMinutes(new Date('2026-10-03T00:00:00.000Z'), 1, now);
  assert.equal(requested.date.toISOString(), '2026-10-03T00:00:00.000Z');
  assert.equal(requested.minutes, 20 / 60);
  const nextDay = clampUtcDateAndMinutes(new Date('2026-10-04T00:00:00.000Z'), 30, now);
  assert.equal(nextDay.date.toISOString(), '2026-10-03T00:00:00.000Z');
  assert.equal(nextDay.minutes, 20 / 60);
  const shortWindow = getVisibleTimeWindow(
    Date.parse('2026-10-03T00:00:00.000Z'), now.getTime(), 1, now.getTime(),
  );
  assert.equal(shortWindow.endMs, now.getTime());
  assert.equal(shortWindow.endMs - shortWindow.startMs, 20_000);
});

test('playback at 23:59 on UTC today does not roll to midnight, while past days still advance or wrap', () => {
  const today = new Date('2026-10-09T00:00:00.000Z');
  assert.equal(getPlaybackRollover(today, { isRangeMode: false }, new Date('2026-10-09T23:59:30.000Z')), null);

  const previousDay = getPlaybackRollover(new Date('2026-10-08T00:00:00.000Z'), { isRangeMode: false }, new Date('2026-10-09T12:00:00.000Z'));
  assert.equal(previousDay.date.toISOString(), '2026-10-09T00:00:00.000Z');
  assert.equal(previousDay.minutes, 0);

  const rangeEnd = getPlaybackRollover(new Date('2026-10-08T00:00:00.000Z'), {
    isRangeMode: true, rangeStartDateStr: '2026-10-07', rangeEndDateStr: '2026-10-08',
  }, new Date('2026-10-09T12:00:00.000Z'));
  assert.equal(rangeEnd.date.toISOString(), '2026-10-07T00:00:00.000Z');
});

test('historical 12:00 UTC query center is identical under UTC and Asia/Kolkata', () => {
  assert.match(flightContextSource, /getHistoricalQueryWindow\(date, minutes, HISTORY_WINDOW_MINS\)/);
  assert.deepEqual(getHistoricalQueryWindow(new Date('2026-10-03T00:00:00.000Z'), 720, 15), {
    centre: '2026-10-03T12:00:00.000Z',
    windowStart: '2026-10-03T11:45:00.000Z',
    windowEnd: '2026-10-03T12:15:00.000Z',
  });
});

test('a delayed historical fixture cannot commit after switching to live or a newer request', () => {
  assert.equal(isCurrentRequest(7, 7, 'history', 'live'), false);
  assert.equal(isCurrentRequest(7, 8, 'history', 'history'), false);
  assert.equal(isCurrentRequest(8, 8, 'history', 'history'), true);
});

test('timeline zoom changes the visible time window and remains clamped to its day', () => {
  const start = Date.parse('2026-10-03T00:00:00Z');
  const end = Date.parse('2026-10-04T00:00:00Z');
  const centered = getVisibleTimeWindow(start, end, 4, start + 12 * 60 * 60 * 1000);
  assert.equal(centered.endMs - centered.startMs, 6 * 60 * 60 * 1000);
  assert.equal(centered.startMs, start + 9 * 60 * 60 * 1000);
  const clamped = getVisibleTimeWindow(start, end, 4, start);
  assert.equal(clamped.startMs, start);
  assert.equal(clamped.endMs, start + 6 * 60 * 60 * 1000);
});

test('zone timeline strips clip multi-day events to the visible interval', () => {
  const start = Date.parse('2026-10-02T23:00:00Z');
  const end = Date.parse('2026-10-03T01:00:00Z');
  const strips = mapZoneEventsToStrips([
    { entered_at: '2026-10-02T22:00:00Z', exited_at: '2026-10-03T00:00:00Z', zone: 'BREACH' },
    { entered_at: '2026-10-03T00:30:00Z', exited_at: null, zone: 'UNKNOWN' },
    { entered_at: '2026-10-03T02:00:00Z', exited_at: null, zone: 'OUTSIDE' },
  ], start, end, end);
  assert.deepEqual(strips, [
    { left: 0, width: 50, zone: 'BREACH' },
    { left: 75, width: 25, zone: 'UNKNOWN' },
  ]);
});
