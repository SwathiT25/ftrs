/** Pure helpers of the RGB composite panel. */
import type { RgbPlan } from "./api";

type PlanLike = Pick<RgbPlan, "usable" | "triplets" | "random">;                      // a region's plan or a drawn area's
export type RgbMode = "sliding" | "random" | "choose";
export const SWATCH = ["#e5e5e5", "#ff3b30", "#3b6bff", "#f5d34a", "#35d6e0", "#6fdc6f"];

/** The sets of three nights the slider steps through for a mode ("choose" has just the one the person picked). */
export function setsFor(mode: RgbMode, plan: PlanLike | null | undefined, picked: string[]): string[][] {
  if (!plan) return [];
  if (mode === "sliding") return plan.triplets;
  if (mode === "random") return plan.random ?? [];
  return picked.length === 3 && new Set(picked).size === 3 ? [picked] : [];
}

/** Three different nights to start "choose" from: [Red = reference/newest T, Green = T-1 day (or closest earlier), Blue = T-2 days (or closest earlier)]. */
export function startPick(plan: PlanLike | null | undefined, refDate?: string): string[] {
  const u = plan?.usable ?? [];
  if (u.length < 3) return [];
  const sorted = [...u].sort((a, b) => a.localeCompare(b));
  const target = refDate && sorted.includes(refDate) ? refDate : sorted[sorted.length - 1];
  const shiftIso = (iso: string, deltaDays: number): string => {
    const d = new Date(`${iso}T00:00:00Z`);
    d.setUTCDate(d.getUTCDate() + deltaDays);
    return d.toISOString().slice(0, 10);
  };
  const pickNearestEarlier = (ideal: string, exclude: Set<string>): string => {
    if (sorted.includes(ideal) && !exclude.has(ideal)) return ideal;
    const earlier = [...sorted].reverse().find((d) => d <= ideal && !exclude.has(d));
    if (earlier) return earlier;
    return [...sorted].reverse().find((d) => !exclude.has(d)) ?? "";
  };
  const red = target;
  const used = new Set<string>([red]);
  const green = pickNearestEarlier(shiftIso(red, -1), used);
  if (green) used.add(green);
  const blue = pickNearestEarlier(shiftIso(red, -2), used);
  return red && green && blue ? [red, green, blue] : [];
}

/** Why the chosen nights cannot be drawn (or ""): the same night twice. */
export function pickProblem(picked: string[]): string {
  if (picked.length !== 3) return "Choose three nights.";
  return new Set(picked).size === 3 ? "" : "Choose three different nights.";
}

/** Replace one of the three picks. */
export function withPick(picked: string[], index: number, day: string): string[] {
  const next = picked.length === 3 ? [...picked] : ["", "", ""];
  next[index] = day;
  return next;
}
