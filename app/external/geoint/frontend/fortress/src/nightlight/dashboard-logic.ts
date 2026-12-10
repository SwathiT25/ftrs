/** Pure helpers for the Night-light Intelligence Hub (scatter log scales, threat level styling, sorting, radar badges). */
import type { HubAlertRow, ScatterLevel, SpikeRadar, ThreatLevel } from "./api";

export const THREAT_LEVELS: readonly ThreatLevel[] = ["INFO", "AVERAGE", "HIGH", "BLACKOUT", "FLOOD"];

export const LEVEL_META: Record<ScatterLevel, { label: string; color: string; tone: "ok" | "warn" | "bad" | "neutral" | "info" }> = {
  NORMAL: { label: "Normal", color: "#64748b", tone: "neutral" },
  INFO: { label: "INFO", color: "#3b82f6", tone: "info" },
  AVERAGE: { label: "AVERAGE", color: "#f59e0b", tone: "warn" },
  HIGH: { label: "HIGH", color: "#ef4444", tone: "bad" },
  BLACKOUT: { label: "BLACKOUT", color: "#a855f7", tone: "bad" },
  FLOOD: { label: "FLOOD", color: "#06b6d4", tone: "warn" },
};

export const RADAR_META: Record<SpikeRadar["status"], { label: string; tone: "ok" | "warn" | "bad" | "info"; summary: string }> = {
  CLEAR: { label: "Clear", tone: "ok", summary: "No active anomalies across monitored regions." },
  ELEVATED: { label: "Elevated", tone: "warn", summary: "Moderate radiance anomalies detected." },
  CRITICAL: { label: "Critical surge", tone: "bad", summary: "Critical intensity surge or flood detected." },
  BLACKOUT: { label: "Blackout alert", tone: "bad", summary: "Severe region-wide light drop (≥75%) detected." },
};

export const LEVEL_RANK: Record<ScatterLevel, number> = {
  NORMAL: 0,
  INFO: 1,
  AVERAGE: 2,
  HIGH: 3,
  FLOOD: 4,
  BLACKOUT: 5,
};

/** Compute clean log10 bounds and human-friendly ticks (0.1, 0.5, 1, 5, 10, ...) covering all positive values. */
export function logScale(values: number[], minFloor = 0.5, maxCeil = 100): { minExp: number; maxExp: number; ticks: number[] } {
  const pos = values.filter((v) => Number.isFinite(v) && v > 0);
  const lo = pos.length ? Math.min(...pos, minFloor) : minFloor;
  const hi = pos.length ? Math.max(...pos, maxCeil) : maxCeil;
  const minExp = Math.floor(Math.log10(Math.max(1e-3, lo)));
  const maxExp = Math.max(minExp + 1, Math.ceil(Math.log10(Math.max(lo * 2, hi))));
  const ticks: number[] = [];
  for (let e = minExp; e <= maxExp; e++) {
    const p = 10 ** e;
    ticks.push(p);
    if (e < maxExp) ticks.push(p * 3);
  }
  return { minExp, maxExp, ticks };
}

/** Map a positive value onto [0, span] in log10 space. */
export function logPos(value: number, minExp: number, maxExp: number, span: number): number {
  const clamped = Math.max(10 ** minExp, Math.min(10 ** maxExp, value));
  return ((Math.log10(clamped) - minExp) / Math.max(1e-6, maxExp - minExp)) * span;
}

export function niceLinearScale(maxValue: number, tickCount = 4): { max: number; ticks: number[] } {
  const m = Math.max(1, maxValue);
  const rough = m / tickCount;
  const mag = 10 ** Math.floor(Math.log10(rough));
  const res = rough / mag;
  const step = (res <= 1 ? 1 : res <= 2 ? 2 : res <= 5 ? 5 : 10) * mag;
  const count = Math.max(1, Math.ceil(m / step - 1e-9));
  return { max: step * count, ticks: Array.from({ length: count + 1 }, (_, i) => step * i) };
}

export type SortKey = "date" | "region" | "level" | "status" | "observed_peak_nw" | "normal_baseline_nw" | "multiplier" | "observed_percent";
export type SortDir = "asc" | "desc";

export function sortAlerts(rows: HubAlertRow[], key: SortKey, dir: SortDir): HubAlertRow[] {
  const s = dir === "asc" ? 1 : -1;
  return [...rows].sort((a, b) => {
    let cmp = 0;
    switch (key) {
      case "date": cmp = a.date.localeCompare(b.date); break;
      case "region": cmp = a.region.localeCompare(b.region); break;
      case "level": cmp = LEVEL_RANK[a.level] - LEVEL_RANK[b.level]; break;
      case "status": cmp = a.status.localeCompare(b.status); break;
      case "observed_peak_nw": cmp = (a.observed_peak_nw ?? -1) - (b.observed_peak_nw ?? -1); break;
      case "normal_baseline_nw": cmp = (a.normal_baseline_nw ?? -1) - (b.normal_baseline_nw ?? -1); break;
      case "multiplier": cmp = (a.multiplier ?? -1) - (b.multiplier ?? -1); break;
      case "observed_percent": cmp = (a.observed_percent ?? -1) - (b.observed_percent ?? -1); break;
    }
    return cmp !== 0 ? cmp * s : a.date.localeCompare(b.date) * -1;
  });
}

export function focusMapUrl(regionId: number, date?: string | null): string {
  const q = new URLSearchParams({ region: String(regionId) });
  if (date) q.set("date", date);
  return `/#/nightlight?${q.toString()}`;
}

export const FEEDBACK_REASON_LABEL: Record<string, string> = {
  true_outage: "Confirmed outage",
  true_surge: "Confirmed surge",
  cloud_artifact: "Cloud artifact",
  moonlight_glare: "Moonlight glare",
  festival_lights: "Festival lights",
  sensor_noise: "Sensor noise",
  other: "Other",
  unspecified: "Unspecified",
};

export function reasonText(reason: string | null | undefined): string {
  if (!reason) return "—";
  return FEEDBACK_REASON_LABEL[reason] ?? reason.replaceAll("_", " ");
}

export function pctRatioText(ratio: number | null | undefined): string {
  if (ratio === null || ratio === undefined || Number.isNaN(ratio)) return "—";
  return `${Math.round(ratio * 100)}%`;
}
