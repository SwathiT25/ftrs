import test from 'node:test';
import assert from 'node:assert/strict';
import { computeOffsetMs, applySample, serverNowMs, syncServerClock, _resetServerClockForTests } from './serverClock.js';

test('offset math: server is 10 s ahead, 200 ms round trip', () => {
  // browser sent at 1000, got reply at 1200; server stamped ~1100 browser-time => server says 11100
  assert.equal(computeOffsetMs(new Date(11100).toISOString(), 1000, 1200), 10000);
});

test('offset math: browser ahead gives negative offset', () => {
  assert.equal(computeOffsetMs(new Date(0).toISOString(), 60_000, 60_000), -60_000);
});

test('bad timestamp yields null', () => {
  assert.equal(computeOffsetMs('nope', 0, 10), null);
});

test('slow round trip (>5 s) is ignored and keeps the previous offset', () => {
  _resetServerClockForTests();
  assert.equal(applySample({ server_now: new Date(5000).toISOString() }, 0, 0), true);
  const before = serverNowMs() - Date.now();
  assert.equal(applySample({ server_now: new Date(99_000_000).toISOString() }, 0, 5001), false);
  assert.equal(serverNowMs() - Date.now(), before);
});

test('syncServerClock applies offset via mocked fetch/Date.now and survives failure', async () => {
  _resetServerClockForTests();
  const realNow = Date.now, realFetch = globalThis.fetch;
  let clock = 1_000_000;
  Date.now = () => clock;
  try {
    globalThis.fetch = async () => {
      clock += 100;
      return { ok: true, json: async () => ({ server_now: new Date(clock + 3_600_000 - 0).toISOString(), data_age_s: 5, db_ok: true, server_db_skew_s: 2, latest_position_at: null, db_now: null }) };
    };
    assert.equal(await syncServerClock(), true);
    // t0=1_000_000, t1=1_000_100, server=t1+3.6M => offset = server + 50 - t1 = 3_600_050
    assert.equal(serverNowMs(), clock + 3_600_050);
    globalThis.fetch = async () => { throw new Error('down'); };
    await syncServerClock();
    assert.equal(serverNowMs(), clock + 3_600_050);
  } finally {
    Date.now = realNow; globalThis.fetch = realFetch; _resetServerClockForTests();
  }
});
