// Effective dates and times of a geofence: {dates:['2026-10-20', ...], start:'10:00'|'', end:'13:00'|'', tz:'IST'|'UTC'}. null = always active.
// Mirrors backend/adsb_backend/geofence_schedule.py (the server validates and decides; this is for the form and its summary line).
import { getDisplayTz } from '../../../../../../lib/dateFormat.js';

export const defaultScheduleTz = () => (getDisplayTz() === 'Asia/Kolkata' ? 'IST' : 'UTC');
export const emptySchedule = () => ({ dates: [], start: '', end: '', tz: defaultScheduleTz() });
const OFFSET_MIN = { UTC: 0, IST: 330 };

const fmt = (iso) => `${iso.slice(8, 10)}/${iso.slice(5, 7)}/${iso.slice(0, 4)}`;
export const isoPlus = (iso, n) => { const d = new Date(`${iso}T00:00:00Z`); d.setUTCDate(d.getUTCDate() + n); return d.toISOString().slice(0, 10); };

export function rangeDates(a, b) {
  if (!a || !b || b < a) return [];
  const out = [];
  for (let d = a; d <= b && out.length < 400; d = isoPlus(d, 1)) out.push(d);
  return out;
}

/** '20/10/2026 – 21/10/2026, 23/10/2026, 10:00–13:00 IST' (same wording as the server and the alert e-mails). */
export function describeSchedule(s) {
  if (!s || !s.dates?.length) return 'always active';
  const ds = [...s.dates].sort();
  const runs = [];
  let cur = [ds[0]];
  for (const d of ds.slice(1)) { if (isoPlus(cur[cur.length - 1], 1) === d) cur.push(d); else { runs.push(cur); cur = [d]; } }
  runs.push(cur);
  const dates = runs.map(r => (r.length === 1 ? fmt(r[0]) : `${fmt(r[0])} – ${fmt(r[r.length - 1])}`)).join(', ');
  return s.start ? `${dates}, ${s.start}–${s.end} ${s.tz}` : `${dates}, whole days (${s.tz})`;
}

/** Form state -> API body (null = always active). Throws Error with a plain message. */
export function scheduleToBody(s) {
  if (!s) return null;
  if (!s.dates?.length) throw new Error('Choose at least one effective date, or switch the dates off to keep the geofence always active.');
  if (!!s.start !== !!s.end) throw new Error('Give both a start and an end time, or neither (then the geofence is on for the whole dates).');
  if (s.start && s.start === s.end) throw new Error('The start and end time are the same; leave both empty for the whole day.');
  return { dates: [...s.dates].sort(), start: s.start || null, end: s.end || null, tz: s.tz };
}

/** API area (schedule or null) -> form state. */
export function scheduleFromArea(a) {
  const s = a?.schedule;
  return s ? { dates: s.dates || [], start: s.start || '', end: s.end || '', tz: s.tz || defaultScheduleTz() } : null;
}

/** True when every window of the schedule has already ended (the server refuses to save such a schedule). */
export function scheduleIsOver(s, now = new Date()) {
  if (!s?.dates?.length) return false;
  const last = [...s.dates].sort().pop();
  const off = OFFSET_MIN[s.tz] ?? 0;
  let endLocalMin = 24 * 60;                                           // whole day: until the end of the last date
  let extra = 0;
  if (s.start && s.end) {
    const m = (t) => Number(t.slice(0, 2)) * 60 + Number(t.slice(3, 5));
    endLocalMin = m(s.end);
    if (m(s.end) <= m(s.start)) extra = 24 * 60;                         // runs past midnight
  }
  const endUtc = Date.parse(`${last}T00:00:00Z`) + (endLocalMin + extra - off) * 60000;
  return now.getTime() >= endUtc;
}

export const STATUS_LABEL = { active: 'ACTIVE NOW', upcoming: 'UPCOMING', between: 'BETWEEN WINDOWS', expired: 'EXPIRED' };
export const STATUS_TONE = { active: '#22c55e', upcoming: '#38bdf8', between: '#f59e0b', expired: '#f87171' };
