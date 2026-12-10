// Display helpers for raw backend values (snake_case types, metric keys, long floats).

const PLACEHOLDERS = new Set(['unknown', 'none', 'n/a', 'na', 'null', '----', '—', '-']);
const ACRONYMS = new Set(['UAV', 'ISR', 'VIP', 'ICAO', 'AEW']);
const UNIT_SUFFIXES = {
  ft: '(ft)', kts: '(kts)', km: '(km)', nm: '(NM)', m: '(m)',
  min: '(min)', sec: '(s)', s: '(s)', pct: '(%)',
};
const WORD_MAP = { alt: 'altitude', spd: 'speed' };

export function isPlaceholder(v) {
  if (v == null) return true;
  const s = String(v).trim();
  return s === '' || PLACEHOLDERS.has(s.toLowerCase());
}

export function formatType(v) {
  if (isPlaceholder(v)) return '—';
  return String(v).trim().split(/[\s_-]+/).filter(Boolean).map(w => {
    const up = w.toUpperCase();
    if (ACRONYMS.has(up)) return up;
    return w.charAt(0).toUpperCase() + w.slice(1).toLowerCase();
  }).join(' ');
}

export function formatNumber(v, digits = 0) {
  const n = typeof v === 'number' ? v : (v == null || v === '' ? NaN : Number(v));
  if (!Number.isFinite(n)) return '—';
  return n.toLocaleString('en-US', { minimumFractionDigits: digits, maximumFractionDigits: digits });
}

export function formatMetricLabel(key) {
  const parts = String(key ?? '').split('_').filter(Boolean);
  if (parts.length === 0) return '—';
  let unit = '';
  const last = parts[parts.length - 1].toLowerCase();
  if (parts.length > 1 && UNIT_SUFFIXES[last]) {
    unit = UNIT_SUFFIXES[last];
    parts.pop();
  }
  const words = parts.map(p => WORD_MAP[p.toLowerCase()] || p.toLowerCase());
  words[0] = words[0].charAt(0).toUpperCase() + words[0].slice(1);
  return unit ? `${words.join(' ')} ${unit}` : words.join(' ');
}

// Prettify only machine-style values (lowercase snake/kebab, e.g. 'military_helicopter');
// real model names like 'C-130J' or 'Boeing 737' pass through untouched.
export function prettyValue(v) {
  if (isPlaceholder(v)) return '—';
  const s = String(v).trim();
  return /^[a-z0-9]+([_-][a-z0-9]+)+$|^[a-z]+$/.test(s) ? formatType(s) : s;
}

export function normalizeKey(v) {
  return String(v ?? '').trim().toLowerCase().replace(/[_\s]+/g, ' ');
}

/**
 * Border distance in km, or null when unknown. The ingestor writes 999 as its "not computed"
 * placeholder (no position, or the flight is excluded from border rules), never a real distance.
 */
export function borderDistanceKm(v) {
  const n = Number(v);
  if (v == null || v === '' || !Number.isFinite(n) || n < 0 || n >= 999) return null;
  return n;
}
