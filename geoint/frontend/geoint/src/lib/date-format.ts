/**
 * Dates are shown one way everywhere: dd-mm-yyyy (and dd-mm-yyyy hh:mm with a time, 24-hour). Stored and sent values stay ISO
 * (yyyy-mm-dd), so the API, the database and the file names are unchanged; only what a person reads or types is converted here.
 */
const pad = (n: number): string => String(n).padStart(2, "0");
const ISO_DATE = /^(\d{4})-(\d{2})-(\d{2})$/;
const ISO_DATETIME = /^(\d{4})-(\d{2})-(\d{2})[T ](\d{2}):(\d{2})/;

function toDate(value: unknown): Date | null {
  if (value instanceof Date) return Number.isNaN(value.getTime()) ? null : value;
  if (typeof value === "number") { const d = new Date(value); return Number.isNaN(d.getTime()) ? null : d; }
  if (typeof value === "string" && value.trim()) { const d = new Date(value); return Number.isNaN(d.getTime()) ? null : d; }
  return null;
}

/** `2026-09-25`, an ISO date-time, a Date or a timestamp -> `25-09-2026`. A plain `yyyy-mm-dd` is never shifted by the time zone. Anything else comes back as `fallback`. */
export function formatDate(value: unknown, fallback = ""): string {
  if (typeof value === "string") {
    const m = ISO_DATE.exec(value.trim());
    if (m) return `${pad(Number(m[3]))}-${m[2]}-${m[1]}`;
  }
  const d = toDate(value);
  return d ? `${pad(d.getDate())}-${pad(d.getMonth() + 1)}-${d.getFullYear()}` : fallback;
}

/** As above with the time of day in the viewer's time zone: `25-09-2026 14:05`. */
export function formatDateTime(value: unknown, fallback = ""): string {
  const d = toDate(value);
  return d ? `${formatDate(d)} ${pad(d.getHours())}:${pad(d.getMinutes())}` : fallback;
}

/** Exact local timestamp for audit and approval records: `25-09-2026 14:05:09`. */
export function formatDateTimeSeconds(value: unknown, fallback = ""): string {
  const d = toDate(value);
  return d ? `${formatDate(d)} ${pad(d.getHours())}:${pad(d.getMinutes())}:${pad(d.getSeconds())}` : fallback;
}

/** A timestamp formatted in UTC for admin tooltips: `25-09-2026 14:05 UTC`. */
export function formatDateTimeUtc(value: unknown, fallback = ""): string {
  const d = toDate(value);
  return d
    ? `${pad(d.getUTCDate())}-${pad(d.getUTCMonth() + 1)}-${d.getUTCFullYear()} ${pad(d.getUTCHours())}:${pad(d.getUTCMinutes())}`
    : fallback;
}

const MONTHS = ["jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct", "nov", "dec"];
const MONTH_RE = "(Jan|Feb|Mar|Apr|May|Jun|Jul|Aug|Sep|Oct|Nov|Dec)[a-z]*\\.?";
const monthNo = (name: string): string => pad(MONTHS.indexOf(name.slice(0, 3).toLowerCase()) + 1);

/**
 * Every date inside a sentence is rewritten as dd-mm-yyyy: `2026-09-25`, `2026-09-25T14:05:09Z` (-> `25-09-2026 14:05:09`), `Sep 25, 2026`
 * and `25 September 2026`. File ids such as `Mugu_2026-09-25_2026-09-27_mccanet` are left alone.
 */
export function formatDatesInText(text: string): string {
  return text
    .replace(/(?<![\w-])(\d{4})-(\d{2})-(\d{2})[T ](\d{2}):(\d{2})(?::(\d{2}))?(?:\.\d+)?(?:Z|[+-]\d{2}:?\d{2})?(?![\w-])/g,
      (_a, y, mo, d, h, mi, se) => `${pad(Number(d))}-${mo}-${y} ${h}:${mi}${se ? `:${se}` : ""}`)
    .replace(/(?<![\w-])(\d{4})-(\d{2})-(\d{2})(?![\w-])/g, (_all, y, mo, d) => `${pad(Number(d))}-${mo}-${y}`)
    .replace(new RegExp(`\\b${MONTH_RE}\\s+(\\d{1,2})(?:st|nd|rd|th)?,?\\s+(\\d{4})\\b`, "gi"), (_a, mon, d, y) => `${pad(Number(d))}-${monthNo(mon)}-${y}`)
    .replace(new RegExp(`\\b(\\d{1,2})(?:st|nd|rd|th)?\\s+${MONTH_RE}\\s*,?\\s+(\\d{4})\\b`, "gi"), (_a, d, mon, y) => `${pad(Number(d))}-${monthNo(mon)}-${y}`)
    .replace(/(?<![\w-])0?(\d{1,2})[-/.]0?(\d{1,2})[-/.](\d{4})(?![\w-])/g,
      (_all, d, mo, y) => `${pad(Number(d))}-${pad(Number(mo))}-${y}`);
}

/** What a person typed (`25-09-2026`, `25/09/2026`, `25.9.2026` or ISO `2026-09-25`) -> `2026-09-25`, or `null` when it is not a real date. */
export function parseDate(text: string): string | null {
  if (!text || typeof text !== "string") return null;
  const trimmed = text.trim();
  // Check ISO format yyyy-mm-dd
  const iso = /^(\d{4})[-/.](\d{1,2})[-/.](\d{1,2})$/.exec(trimmed);
  if (iso) {
    const year = Number(iso[1]), month = Number(iso[2]), day = Number(iso[3]);
    const probe = new Date(year, month - 1, day);
    if (probe.getFullYear() === year && probe.getMonth() === month - 1 && probe.getDate() === day) {
      return `${year}-${pad(month)}-${pad(day)}`;
    }
    return null;
  }
  // Check dd-mm-yyyy format
  const m = /^\s*(\d{1,2})[-/.](\d{1,2})[-/.](\d{4})\s*$/.exec(trimmed);
  if (!m) return null;
  const day = Number(m[1]), month = Number(m[2]), year = Number(m[3]);
  const probe = new Date(year, month - 1, day);
  if (probe.getFullYear() !== year || probe.getMonth() !== month - 1 || probe.getDate() !== day) return null;
  return `${year}-${pad(month)}-${pad(day)}`;
}

/** `2026-09-25T14:05` (a date-time field's value) -> `25-09-2026 14:05`. */
export function formatLocalDateTimeValue(value: string): string {
  const m = ISO_DATETIME.exec(value);
  return m ? `${pad(Number(m[3]))}-${m[2]}-${m[1]} ${m[4]}:${m[5]}` : "";
}

/** `25-09-2026 14:05` -> `2026-09-25T14:05` (the time part is optional and defaults to 00:00), or `null` when it is not valid. */
export function parseLocalDateTime(text: string): string | null {
  const m = /^\s*(\S+?)(?:\s+(\d{1,2}):(\d{2}))?\s*$/.exec(text);
  if (!m) return null;
  const date = parseDate(m[1]);
  if (!date) return null;
  const h = m[2] === undefined ? 0 : Number(m[2]), min = m[3] === undefined ? 0 : Number(m[3]);
  if (h > 23 || min > 59) return null;
  return `${date}T${pad(h)}:${pad(min)}`;
}

/** Add separators while typing: `25092026` -> `25-09-2026`; handles pasted ISO `2026-09-25` -> `25-09-2026`. */
export function maskDateInput(raw: string): string {
  if (!raw) return "";
  const trimmed = raw.trim();
  // If ISO yyyy-mm-dd is pasted, reformat to dd-mm-yyyy
  const iso = /^(\d{4})[-/.](\d{1,2})[-/.](\d{1,2})$/.exec(trimmed);
  if (iso) {
    return `${pad(Number(iso[3]))}-${pad(Number(iso[2]))}-${iso[1]}`;
  }

  const hasSeparator = /[-/.]/.test(raw);
  const endsWithSeparator = /[-/.]\s*$/.test(raw);

  if (hasSeparator) {
    const pieces = trimmed.split(/[-/.]/).map((p) => p.replace(/\D/g, ""));
    if (pieces.length === 2 && pieces[1].length > 2) {
      const extra = pieces[1].slice(2);
      pieces[1] = pieces[1].slice(0, 2);
      pieces.push(extra);
    }
    const day = pieces[0]?.slice(0, 2) || "";
    const month = pieces[1]?.slice(0, 2) || "";
    const year = pieces[2]?.slice(0, 4) || "";

    if (pieces.length === 1) {
      return endsWithSeparator ? `${day}-` : day;
    }
    if (pieces.length === 2) {
      const base = month ? `${day}-${month}` : day;
      return endsWithSeparator ? `${base}-` : base;
    }
    if (year) {
      return `${day}-${month}-${year}`;
    } else {
      return endsWithSeparator ? `${day}-${month}-` : `${day}-${month}`;
    }
  }

  const digits = raw.replace(/[^\d]/g, "").slice(0, 8);
  const parts = [digits.slice(0, 2), digits.slice(2, 4), digits.slice(4, 8)].filter(Boolean);
  return parts.join("-");
}

/** Add separators while typing digits: `250920261405` -> `25-09-2026 14:05`. */
export function maskDateTimeInput(raw: string): string {
  if (!raw) return "";
  const trimmed = raw.trim();
  const iso = /^(\d{4})[-/.](\d{1,2})[-/.](\d{1,2})[T ](\d{1,2}):(\d{2})/.exec(trimmed);
  if (iso) {
    return `${pad(Number(iso[3]))}-${pad(Number(iso[2]))}-${iso[1]} ${pad(Number(iso[4]))}:${iso[5]}`;
  }
  const hasDateSeparator = /[-/.]/.test(raw);
  const dateRaw = hasDateSeparator ? raw.trim().split(/\s+/)[0] : raw.replace(/[^\d]/g, "").slice(0, 8);
  const date = maskDateInput(dateRaw);
  const timeRaw = hasDateSeparator ? raw.trim().split(/\s+/).slice(1).join("") : raw.replace(/[^\d]/g, "").slice(8, 12);
  const timeDigits = timeRaw.replace(/[^\d]/g, "").slice(0, 4);
  const hh = timeDigits.slice(0, 2), mm = timeDigits.slice(2, 4);
  return [date, [hh, mm].filter(Boolean).join(":")].filter(Boolean).join(" ");
}
