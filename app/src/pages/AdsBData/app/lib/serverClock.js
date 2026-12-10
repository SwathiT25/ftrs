import { useEffect, useReducer } from 'react';
import { ADSB_API_BASE, adsbAuthHeaders } from '../apiBase.js';

/**
 * serverClock.js — the deployment server's clock is the reference, not the browser's.
 *
 * `GET /time` returns the server's UTC "now". Each good sample gives
 *   offsetMs = server_now + roundTrip/2 - browser_now_at_response
 * (server − browser), and serverNowMs() is Date.now() + offsetMs. Samples with a round trip over
 * 5 s are ignored, since the midpoint assumption no longer holds. A failed sync keeps the previous
 * offset (0 until the first success) and records the error.
 *
 * Nothing starts on import (flightUtils imports this and runs under node tests): the sync loop
 * starts the first time startServerClock() or useServerClock() is called.
 */

const MAX_ROUND_TRIP_MS = 5000;
const SYNC_INTERVAL_MS = 15000;

const initialState = () => ({
  offsetMs: 0,
  synced: false,
  error: null,
  serverNow: null,
  dbNow: null,
  serverDbSkewS: null,
  latestPositionAt: null, // ISO string as sent
  dbOk: null,
});

let state = initialState();
const listeners = new Set();
let started = false;
let timer = null;
let inFlight = false;
let visHandler = null;

function notify() { listeners.forEach(fn => { try { fn(); } catch { /* listener errors must not break the loop */ } }); }
export function subscribeServerClock(fn) { listeners.add(fn); return () => listeners.delete(fn); }

export function serverNowMs() { return Date.now() + state.offsetMs; }
export function serverNow() { return new Date(serverNowMs()); }

/** Pure offset math: server − browser, assuming the server stamped its reply mid round trip. */
export function computeOffsetMs(serverNowIso, t0, t1) {
  const serverMs = Date.parse(serverNowIso);
  if (!Number.isFinite(serverMs)) return null;
  return serverMs + (t1 - t0) / 2 - t1;
}

/** Fold one response into the state. Returns true when the sample was accepted. */
export function applySample(body, t0, t1) {
  if (t1 - t0 > MAX_ROUND_TRIP_MS) return false;
  const offset = computeOffsetMs(body?.server_now, t0, t1);
  if (offset === null) return false;
  state = {
    offsetMs: offset,
    synced: true,
    error: null,
    serverNow: body.server_now,
    dbNow: body.db_now ?? null,
    serverDbSkewS: typeof body.server_db_skew_s === 'number' ? body.server_db_skew_s : null,
    latestPositionAt: body.latest_position_at ?? null,
    dbOk: typeof body.db_ok === 'boolean' ? body.db_ok : null,
  };
  return true;
}

export async function syncServerClock() {
  if (inFlight) return state.synced;
  inFlight = true;
  try {
    const t0 = Date.now();
    const res = await fetch(`${ADSB_API_BASE}/time`, { credentials: 'same-origin', headers: { ...adsbAuthHeaders() } });
    const t1 = Date.now();
    if (!res.ok) throw new Error(`time sync failed (${res.status})`);
    const body = await res.json();
    if (!applySample(body, t0, t1)) {
      state = { ...state, error: 'time sync sample ignored (slow or malformed response)' };
    }
  } catch (e) {
    state = { ...state, error: e?.message || 'time sync failed' };
  } finally {
    inFlight = false;
    notify();
  }
  return state.synced;
}

function schedule() {
  clearInterval(timer);
  timer = setInterval(() => {
    if (typeof document === 'undefined' || document.visibilityState === 'visible') syncServerClock();
  }, SYNC_INTERVAL_MS);
}

/** Idempotent: sync now, then every 15 s while the tab is visible; resync when it becomes visible. */
export function startServerClock() {
  if (started) return;
  started = true;
  syncServerClock();
  schedule();
  if (typeof document !== 'undefined') {
    visHandler = () => { if (document.visibilityState === 'visible') syncServerClock(); };
    document.addEventListener('visibilitychange', visHandler);
  }
}

export function stopServerClock() {
  clearInterval(timer);
  timer = null;
  if (visHandler && typeof document !== 'undefined') document.removeEventListener('visibilitychange', visHandler);
  visHandler = null;
  started = false;
}

export function _resetServerClockForTests() { stopServerClock(); state = initialState(); inFlight = false; }

export function useServerClock() {
  const [, bump] = useReducer(n => n + 1, 0);
  useEffect(() => {
    startServerClock();
    const unsub = subscribeServerClock(bump);
    const tick = setInterval(bump, 1000); // dataAgeMs is computed live, so re-render each second
    return () => { unsub(); clearInterval(tick); };
  }, []);
  const latest = state.latestPositionAt ? new Date(state.latestPositionAt) : null;
  const latestPositionAt = latest && !isNaN(latest.getTime()) ? latest : null;
  return {
    offsetMs: state.offsetMs,
    browserSkewMs: -state.offsetMs,
    latestPositionAt,
    dataAgeMs: latestPositionAt ? serverNowMs() - latestPositionAt.getTime() : null,
    serverDbSkewS: state.serverDbSkewS,
    dbOk: state.dbOk,
    synced: state.synced,
    error: state.error,
  };
}
