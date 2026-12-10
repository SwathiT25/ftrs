/** Pure helpers (no React/DOM) for the admin console: API ISO timestamps and attribute validation. */

const pad = (n: number, w = 2): string => String(n).padStart(w, "0");

/** Date -> `YYYY-MM-DDTHH:MM:SS.000000Z` (the exact shape the Access Engine stores and compares). */
export function dateToApiIso(d: Date): string {
  return (
    `${pad(d.getUTCFullYear(), 4)}-${pad(d.getUTCMonth() + 1)}-${pad(d.getUTCDate())}` +
    `T${pad(d.getUTCHours())}:${pad(d.getUTCMinutes())}:${pad(d.getUTCSeconds())}.000000Z`
  );
}

/**
 * A `datetime-local` input value (`YYYY-MM-DDTHH:MM[:SS]`, interpreted in the browser's time zone) or a date-only
 * value (`YYYY-MM-DD`, start of that local day) -> API ISO string. Returns `null` for empty or invalid input.
 */
export function toApiIso(local: string | null | undefined): string | null {
  const v = (local ?? "").trim();
  if (!v) return null;
  const m = /^(\d{4})-(\d{2})-(\d{2})(?:[T ](\d{2}):(\d{2})(?::(\d{2}))?)?$/.exec(v);
  if (!m) return null;
  const [, y, mo, d, h, mi, s] = m;
  const date = new Date(Number(y), Number(mo) - 1, Number(d), Number(h ?? 0), Number(mi ?? 0), Number(s ?? 0), 0);
  if (Number.isNaN(date.getTime())) return null;
  // Reject overflow such as 2026-02-31 (Date would silently roll it into March).
  if (date.getFullYear() !== Number(y) || date.getMonth() !== Number(mo) - 1 || date.getDate() !== Number(d)) return null;
  return dateToApiIso(date);
}

/** API ISO string -> Date, or `null` when empty/invalid. */
export function fromApiIso(iso: string | null | undefined): Date | null {
  if (!iso) return null;
  const d = new Date(iso);
  return Number.isNaN(d.getTime()) ? null : d;
}

/** API ISO string -> value for `<input type="datetime-local">` in the browser's time zone ("" when empty/invalid). */
export function toLocalInput(iso: string | null | undefined): string {
  const d = fromApiIso(iso);
  if (!d) return "";
  return `${pad(d.getFullYear(), 4)}-${pad(d.getMonth() + 1)}-${pad(d.getDate())}T${pad(d.getHours())}:${pad(d.getMinutes())}`;
}

const UNITS: [Intl.RelativeTimeFormatUnit, number][] = [
  ["year", 365 * 24 * 3600],
  ["month", 30 * 24 * 3600],
  ["day", 24 * 3600],
  ["hour", 3600],
  ["minute", 60],
];

/** "5 minutes ago" / "in 3 days" / "just now"; "" when the input is empty or invalid. */
export function relativeTime(iso: string | null | undefined, now: number = Date.now(), locale = "en"): string {
  const d = fromApiIso(iso);
  if (!d) return "";
  const diffSec = Math.round((d.getTime() - now) / 1000);
  const abs = Math.abs(diffSec);
  if (abs < 45) return "just now";
  const fmt = new Intl.RelativeTimeFormat(locale, { numeric: "auto" });
  for (const [unit, secs] of UNITS) {
    if (abs >= secs) return fmt.format(Math.trunc(diffSec / secs), unit);
  }
  return fmt.format(Math.trunc(diffSec / 60), "minute");
}

export const MAX_ATTRIBUTES_BYTES = 4096;

export type AttributesResult = { ok: true; value: Record<string, unknown> } | { ok: false; error: string };

/** Validate the free-form user attributes editor: must be a JSON object of at most 4 KB (UTF-8). */
export function validateAttributesJson(text: string): AttributesResult {
  const trimmed = text.trim();
  if (!trimmed) return { ok: true, value: {} };
  const bytes = new TextEncoder().encode(trimmed).length;
  if (bytes > MAX_ATTRIBUTES_BYTES) return { ok: false, error: `Attributes are ${bytes} bytes; the limit is ${MAX_ATTRIBUTES_BYTES}.` };
  let parsed: unknown;
  try {
    parsed = JSON.parse(trimmed);
  } catch (e) {
    return { ok: false, error: `Not valid JSON: ${e instanceof Error ? e.message : "parse error"}` };
  }
  if (parsed === null || typeof parsed !== "object" || Array.isArray(parsed)) {
    return { ok: false, error: "Attributes must be a JSON object, for example {\"team\": \"ops\"}." };
  }
  return { ok: true, value: parsed as Record<string, unknown> };
}
