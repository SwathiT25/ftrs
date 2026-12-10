/** Night-light panel: plain helpers (no React, no map) so every rule is testable. Radiance is nW/cm2/sr. */
import type { NightDay, Point } from "./api";

export const CLASS_COLOUR = { low: "#38bdf8", average: "#facc15", high: "#f87171" } as const;
export const CLASS_LABEL = { low: "Low (<5)", average: "Average (5-30)", high: "High (30+)" } as const;

export function radianceText(v: number | null | undefined): string {
  if (v === null || v === undefined || Number.isNaN(v)) return "-";
  return v >= 100 ? v.toFixed(0) : v >= 10 ? v.toFixed(1) : v.toFixed(2);
}

export function changeText(p: number | null | undefined): string {
  if (p === null || p === undefined) return "no earlier night";
  return `${p > 0 ? "+" : ""}${p.toFixed(p % 1 === 0 ? 0 : 1)}%`;
}

export function changeTone(p: number | null | undefined, drop = 40, surge = 100): "bad" | "warn" | "ok" | "neutral" {
  if (p === null || p === undefined) return "neutral";
  if (p <= -drop) return "bad";
  if (p >= surge) return "warn";
  return "ok";
}

export function satLabel(s: string): string {
  const k = s.trim().toLowerCase();
  if (k === "snpp" || k === "suomi-npp") return "Suomi-NPP";
  if (k === "noaa20") return "NOAA-20";
  if (k === "noaa21") return "NOAA-21";
  return s.toUpperCase().replace("NOAA", "NOAA-");
}

/** What to say about one night: a gap is never allowed to read as darkness. */
export function nightLine(d: NightDay | undefined): string {
  if (!d) return "No night chosen.";
  if (d.state === "no_light") return `${dayText(d.date)}: no accepted light (cloud, moon or bad viewing angle removed every cell). This is a gap in the data, not darkness.`;
  return `${dayText(d.date)}: ${d.valid_cells.toLocaleString("en-US")} accepted cells, mean ${radianceText(d.mean_radiance)} nW/cm2/sr, ${d.satellites.map(satLabel).join(" + ")}`;
}

/** Dates oldest to newest (the timeline reads left to right). */
export const timeline = (days: NightDay[]): NightDay[] => [...days].sort((a, b) => a.date.localeCompare(b.date));

/** The night a step away (+1 later, -1 earlier), staying inside the list; `onlyAccepted` skips gaps. */
export function stepDate(days: NightDay[], current: string, step: 1 | -1, onlyAccepted = false): string {
  const list = timeline(days).filter((d) => !onlyAccepted || d.state === "accepted" || d.date === current);
  const i = list.findIndex((d) => d.date === current);
  if (i < 0) return list.length ? list[list.length - 1].date : current;
  return list[Math.min(list.length - 1, Math.max(0, i + step))].date;
}

/** The night the panel opens on: a date asked for in the link, else the newest night that has accepted light, else the newest. */
export function defaultDate(days: NightDay[], wanted?: string | null): string {
  if (wanted && days.some((d) => d.date === wanted)) return wanted;
  const t = timeline(days);
  const rev = [...t].reverse();
  // Always open on the newest night that has a displayable image or accepted light.
  return (rev.find((d) => d.state === "accepted" && d.has_display) ?? rev.find((d) => d.state === "accepted") ?? t[t.length - 1])?.date ?? "";
}

/** `#/nightlight?region=<id>&date=<yyyy-mm-dd>` (what an alert or an e-mail links to). */
export function fromHash(hash: string): { region: number | null; date: string | null } {
  const q = new URLSearchParams(hash.split("?")[1] ?? "");
  const region = Number(q.get("region")), date = q.get("date") ?? "";
  return { region: Number.isInteger(region) && region > 0 ? region : null, date: /^\d{4}-\d{2}-\d{2}$/.test(date) ? date : null };
}

/** A small line chart as SVG path data: x by date order, y by mean radiance; a missing mean breaks the line instead of drawing zero. */
export function sparkPaths(points: Point[], w: number, h: number, pad = 4, pick: (p: Point) => number | null = (p) => p.mean): { line: string; dots: { x: number; y: number; date: string; mean: number }[]; max: number } {
  const vals = points.map(pick);
  const max = Math.max(1e-9, ...vals.filter((v): v is number => v !== null));
  const x = (i: number) => pad + (points.length <= 1 ? (w - 2 * pad) / 2 : (i * (w - 2 * pad)) / (points.length - 1));
  const y = (v: number) => h - pad - (v / max) * (h - 2 * pad);
  let line = "", pen = false;
  const dots: { x: number; y: number; date: string; mean: number }[] = [];
  points.forEach((p, i) => {
    const v = pick(p);
    if (v === null || v === undefined) { pen = false; return; }
    line += `${pen ? "L" : "M"}${x(i).toFixed(1)},${y(v).toFixed(1)} `;
    pen = true;
    dots.push({ x: x(i), y: y(v), date: p.date, mean: v });
  });
  return { line: line.trim(), dots, max };
}

export const classTotal = (p: Pick<Point, "low" | "average" | "high">): number => p.low + p.average + p.high;
export function classShares(p: Pick<Point, "low" | "average" | "high">): { key: "low" | "average" | "high"; share: number }[] {
  const t = classTotal(p);
  return (["low", "average", "high"] as const).map((key) => ({ key, share: t ? Math.round((1000 * p[key]) / t) / 10 : 0 }));
}

/** Regions filtered by a typed search, watched first, then the ones with a measured night, then A-Z. */
export function filterRegions<T extends { name: string; watched: boolean; latest: unknown }>(rows: T[], q: string): T[] {
  const n = q.trim().toLowerCase();
  return rows.filter((r) => !n || r.name.toLowerCase().includes(n)).sort((a, b) => Number(b.watched) - Number(a.watched) || Number(Boolean(b.latest)) - Number(Boolean(a.latest)) || a.name.localeCompare(b.name));
}

/** "12-11-26" the way the night-light panels write a date (day-month-year, two-digit year). */
export function dayText(iso: string): string {
  const m = /^(\d{4})-(\d{2})-(\d{2})$/.exec(iso);
  return m ? `${m[3]}-${m[2]}-${m[1].slice(2)}` : iso;
}

/** What the region chart can plot (the JPSS area metrics): each reads one number off a night's point. */
export const METRICS = [
  { id: "mean", label: "Average brightness", unit: "nW/cm²/sr", pick: (p: Point) => p.mean },
  { id: "median", label: "Median brightness", unit: "nW/cm²/sr", pick: (p: Point) => p.median },
  { id: "sum", label: "Estimated total light", unit: "sum of nW/cm²/sr", pick: (p: Point) => p.sum },
  { id: "observed_percent", label: "Lit area share", unit: "% of the region", pick: (p: Point) => p.observed_percent },
  { id: "max", label: "Peak radiance", unit: "nW/cm²/sr", pick: (p: Point) => p.max },
  { id: "high", label: "High-intensity cells", unit: "cells at 30+", pick: (p: Point) => p.high },
] as const;
export type MetricId = (typeof METRICS)[number]["id"];

/** "12.3" for a small number, "1.2k" / "3.4M" for a big one (the chart's axis and the table). */
export function compact(v: number | null | undefined): string {
  if (v === null || v === undefined || Number.isNaN(v)) return "-";
  const a = Math.abs(v);
  return a >= 1e6 ? `${(v / 1e6).toFixed(1)}M` : a >= 1e4 ? `${(v / 1e3).toFixed(0)}k` : a >= 1e3 ? `${(v / 1e3).toFixed(1)}k` : radianceText(v);
}

/** "1.4 GB", "230 MB", "12 KB": a file size the way a person reads it. */
export function bytesText(n: number): string {
  if (!Number.isFinite(n) || n <= 0) return "0 B";
  const u = ["B", "KB", "MB", "GB", "TB"];
  const i = Math.min(u.length - 1, Math.floor(Math.log(n) / Math.log(1024)));
  const v = n / 1024 ** i;
  return `${v >= 100 || i === 0 ? v.toFixed(0) : v.toFixed(1)} ${u[i]}`;
}

const IST = new Intl.DateTimeFormat("en-GB", { timeZone: "Asia/Kolkata", day: "2-digit", month: "2-digit", year: "2-digit", hour: "2-digit", minute: "2-digit", hourCycle: "h23" });

/** The clock parts of an instant in Indian Standard Time; the server stores UTC without a zone, so a bare stamp is read as UTC. */
function istParts(iso: string | null | undefined): Record<string, string> | null {
  if (!iso) return null;
  const d = new Date(/[zZ]|[+-]\d\d:?\d\d$/.test(iso) ? iso : `${iso}Z`);
  if (Number.isNaN(d.getTime())) return null;
  return Object.fromEntries(IST.formatToParts(d).map((p) => [p.type, p.value]));
}

/** When a night was delivered, in IST: "24-11-26 18:05". */
export function registeredText(iso: string | null | undefined): string {
  const p = istParts(iso);
  return p ? `${p.day}-${p.month}-${p.year} ${p.hour}:${p.minute}` : "";
}

/** The stamp in a night-light layer's name ("NL 12-11-26 18:51"): the night, and the time it was delivered (IST). */
export function layerStamp(night: string, registeredAt: string | null | undefined): string {
  const p = istParts(registeredAt);
  return `${dayText(night)}${p ? ` ${p.hour}:${p.minute}` : ""}`;
}


export type TrendPreset = "30" | "90" | "365" | "all" | "custom";

/** The nights a trend covers. A preset counts back from the newest night; "custom" uses the From / To the person typed (either may be empty = open). */
export function trendRange(preset: TrendPreset, last: string, from: string, to: string): { from: string; to: string } {
  if (preset === "custom") return { from, to };
  if (preset === "all" || !last) return { from: "", to: last };
  const d = new Date(`${last}T00:00:00Z`);
  d.setUTCDate(d.getUTCDate() - Number(preset));
  return { from: d.toISOString().slice(0, 10), to: last };
}

/** Why a range cannot be used ("" when it can). */
export const trendRangeProblem = (r: { from: string; to: string }): string => (r.from && r.to && r.from > r.to ? "The first date must be on or before the last." : "");

/** Keep only the points inside the range (both ends inclusive; an empty end is open). */
export const inRange = <T extends { date: string }>(points: T[], r: { from: string; to: string }): T[] => points.filter((p) => (!r.from || p.date >= r.from) && (!r.to || p.date <= r.to));
