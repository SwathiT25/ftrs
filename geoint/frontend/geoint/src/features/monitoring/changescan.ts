/** Change detection on an area between two dates, TEMPORARILY: the past and present dates, the check of which days really have a satellite picture (and the nearest days when the
 *  requested day has none), and starting the comparison. Nothing is saved: no place, no scan, no history (the server keeps the result as files for a few days, then deletes it).
 *  No React in here: the rules are pure and unit-tested. */
import { call } from "./api";
import type { Analysis } from "./uploads";

/** The satellite archive starts here (the same limit the scan screen and the server apply). */
export const FIRST_ARCHIVE_DAY = "2016-01-01";

/** Today as YYYY-MM-DD in the browser's own time. */
export function todayIso(now: Date = new Date()): string {
  return `${now.getFullYear()}-${String(now.getMonth() + 1).padStart(2, "0")}-${String(now.getDate()).padStart(2, "0")}`;
}

/** What is wrong with the chosen past and present dates, in plain words ("" when they are fine). Both are required, a past date comes before the present date, and neither is in
 *  the future or before the archive begins. */
export function datesProblem(past: string, present: string, now: Date = new Date()): string {
  if (!past) return "Choose the past date.";
  if (!present) return "Choose the present date.";
  const today = todayIso(now);
  for (const [name, value] of [["The past date", past], ["The present date", present]] as const) {
    if (value > today) return `${name} cannot be in the future.`;
    if (value < FIRST_ARCHIVE_DAY) return `${name} is before ${FIRST_ARCHIVE_DAY}: the satellite archive starts in 2016.`;
  }
  if (past >= present) return "The past date must be earlier than the present date.";
  return "";
}

export type DatePreset = "month" | "quarter" | "half" | "year";
export const DATE_PRESETS: { id: DatePreset; label: string }[] = [
  { id: "month", label: "Last month" }, { id: "quarter", label: "Last 3 months" }, { id: "half", label: "Last 6 months" }, { id: "year", label: "Last year" },
];
const MONTHS: Record<DatePreset, number> = { month: 1, quarter: 3, half: 6, year: 12 };
/** A quick choice of dates: the present date is today, the past date that many months earlier (never before the archive begins). */
export function presetDates(preset: DatePreset, now: Date = new Date()): { past: string; present: string } {
  const past = new Date(now.getFullYear(), now.getMonth() - MONTHS[preset], now.getDate());
  if (past.getDate() !== now.getDate()) past.setDate(0);          // 31 May - 3 months must not spill into the next month
  const iso = todayIso(past);
  return { past: iso < FIRST_ARCHIVE_DAY ? FIRST_ARCHIVE_DAY : iso, present: todayIso(now) };
}

/** A name for an area the person did not name: "Change check 15 Nov 2026 14:05". */
export function defaultChangeName(now: Date = new Date()): string {
  const month = ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"][now.getMonth()];
  const pad = (n: number) => String(n).padStart(2, "0");
  return `Change check ${now.getDate()} ${month} ${now.getFullYear()} ${pad(now.getHours())}:${pad(now.getMinutes())}`;
}

// ------------------------------------------------------------------------------------------------------------ which days have a picture
export interface DayInfo { date: string; scenes: number; best_cloud_percent: number; coverage_percent: number; offset_days: number }
export interface SideCheck { requested: string; window_days: number; exact: DayInfo | null; days: DayInfo[]; usable: boolean }
export interface AreaCheck {
  facts: { area_km2: number; tile_count: number; vertices?: number };
  max_cloud_percent: number; min_coverage_percent: number;
  before: SideCheck; after: SideCheck;
}
export type GeometryLike = { type: string; [key: string]: unknown };

export const checkArea = (geometry: GeometryLike, past: string, present: string) =>
  call<AreaCheck>("/analysis/area/check", { method: "POST", body: JSON.stringify({ geometry, before_date: past, after_date: present }) });

export const startArea = (o: { geometry: GeometryLike; past: string; present: string; pastDay: string; presentDay: string; label: string; password: string; source?: "drawn" | "file" }) =>
  call<Analysis>("/analysis/area", {
    method: "POST",
    body: JSON.stringify({ geometry: o.geometry, before_date: o.past, after_date: o.present, before_day: o.pastDay, after_day: o.presentDay, label: o.label, password: o.password, source: o.source }),
  });

/** "same day", "2 days later", "1 day earlier". */
export function offsetText(days: number): string {
  if (days === 0) return "same day";
  const n = Math.abs(days);
  return `${n} day${n === 1 ? "" : "s"} ${days > 0 ? "later" : "earlier"}`;
}
/** "3 pictures · 4% cloud · covers 100% of the area". */
export function dayDetail(d: DayInfo): string {
  return `${d.scenes} picture${d.scenes === 1 ? "" : "s"} · ${Math.round(d.best_cloud_percent)}% cloud · covers ${Math.round(d.coverage_percent)}% of the area`;
}

export interface DayChoice { date: string; offset_days: number; detail: string; enough: boolean }
/** Every day the person can pick for one side: the requested day first when it has pictures, then the nearest days. `enough` says the day covers the area well enough to be used
 *  without a warning (at least the server's minimum coverage). */
export function dayChoices(side: SideCheck, minCoverage: number): DayChoice[] {
  const all = [...(side.exact ? [side.exact] : []), ...side.days];
  return all.map((d) => ({ date: d.date, offset_days: d.offset_days, detail: dayDetail(d), enough: d.coverage_percent >= minCoverage }));
}
/** The day to select first: the requested day when it is usable, else the nearest day that covers enough of the area, else nothing (the person must go back and choose other dates). */
export function defaultDay(side: SideCheck, minCoverage: number): string | null {
  if (side.usable && side.exact) return side.exact.date;
  return side.days.find((d) => d.coverage_percent >= minCoverage)?.date ?? null;
}
/** What stops "Detect changes" for the days picked (past must be before present), "" when nothing does. */
export function picksProblem(past: string | null, present: string | null): string {
  if (!past || !present) return "Choose a picture day for both sides.";
  if (past >= present) return "The past picture must be from an earlier day than the present picture.";
  return "";
}
/** One line for the result list while a comparison runs. */
export function stageText(a: Pick<Analysis, "status" | "stats"> & { error?: string | null }): string {
  if (a.status === "failed") return a.error || "The comparison failed.";
  if (a.status === "completed") return "Done";
  const stage = (a.stats as { stage?: string }).stage;
  return stage ? `${stage[0].toUpperCase()}${stage.slice(1)}…` : "Starting…";
}
