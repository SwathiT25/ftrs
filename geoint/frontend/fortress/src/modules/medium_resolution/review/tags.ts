import type { PartState } from "./types";

export interface Tag { text: string; tone: "ok" | "warn" | "info" | "muted"; title?: string }

const sqm = (n: number) => (n >= 1e6 ? `${(n / 1e6).toFixed(2)} km²` : `${Math.round(n).toLocaleString("en-IN")} m²`);
/** 0.04%, 0.5%, 8%, 12.5%: two places under 1 %, otherwise one, with a trailing .0 dropped. */
export const percentText = (p: number) => (p === 0 ? "0%" : p < 0.01 ? "<0.01%" : p < 1 ? `${p.toFixed(2)}%` : `${Number(p.toFixed(1))}%`);

/**
 * The label next to the Change layer's name: the changed share of the valid area. ``0%`` only when the result genuinely holds no change;
 * when nothing is stored for it there is no label at all (never "no data").
 */
export function changeTag(areaSqM: number | null, count: number, validAreaSqM: number | null, state: PartState): Tag | null {
  if (count === 0) {
    return state === "none" || state === "found" ? { text: "0%", tone: "muted", title: "Nothing changed between the two pictures." } : null;
  }
  const detail = `${count} change area${count === 1 ? "" : "s"}${areaSqM != null ? ` · ${sqm(areaSqM)}` : ""}`;
  if (areaSqM != null && validAreaSqM && validAreaSqM > 0) {
    const p = (areaSqM / validAreaSqM) * 100;
    return { text: percentText(p), tone: "warn", title: `${detail} · ${percentText(p)} of the valid area` };
  }
  return { text: areaSqM != null ? sqm(areaSqM) : `${count} area${count === 1 ? "" : "s"}`, tone: "warn", title: detail };
}

/** The label next to a snow layer's name: how much of that picture was snow. ``0%`` for a computed snow-free picture; nothing when it was not computed. */
export function snowTag(percent: number | null, state: PartState): Tag | null {
  if (percent == null) return null;
  if (percent <= 0.005) return { text: "0%", tone: "muted", title: "This picture has no snow." };
  const text = percentText(percent);
  return state === "not_stored"
    ? { text, tone: "info", title: `${text} of this picture is snow, but its outline was not kept, so it cannot be drawn.` }
    : { text, tone: "info", title: `${text} of this picture is snow.` };
}

/** The label next to a cloud layer's name: how much of that picture was cloud. ``0%`` for a computed clear picture; nothing when it was not computed. */
export function cloudTag(percent: number | null, state: PartState): Tag | null {
  if (percent == null) return null;
  if (percent <= 0.005) return { text: "0%", tone: "muted", title: "This picture is clear." };
  const text = percentText(percent);
  return state === "not_stored"
    ? { text, tone: "info", title: `${text} of this picture was cloud, but its outline was not kept, so it cannot be drawn.` }
    : { text, tone: "info", title: `${text} of this picture is cloud.` };
}
