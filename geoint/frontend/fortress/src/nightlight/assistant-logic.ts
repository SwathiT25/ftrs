/** The night-light assistant's answers. It answers from the night-light data the workspace already holds (health, nights, events, regions, rules): no model, no guessing, and it says so. Pure, so it is testable. */
import type { EventRow, Health, NightDay, RegionRow, Settings } from "./api";
import { changeText, dayText, radianceText } from "./logic";

export interface AssistantContext {
  health: Health | null;
  days: NightDay[];
  date: string;
  events: EventRow[];
  regions: RegionRow[];
  settings: Settings | null;
  picture: { present: boolean; visible: boolean; opacity: number };
}

export const SUGGESTIONS = ["Why is the night light not showing?", "What is the latest night?", "Which regions changed the most?", "How are outages and surges judged?", "What do Low, Average and High mean?"];

const has = (q: string, ...words: string[]): boolean => words.some((w) => q.includes(w));

export function answer(question: string, c: AssistantContext): string {
  const q = question.toLowerCase();
  const region = c.regions.find((r) => q.includes(r.name.toLowerCase()));
  if (region) {
    const l = region.latest;
    return l ? `${region.name}: the latest measured night is ${dayText(l.date)}, mean ${radianceText(l.mean)} nW/cm²/sr, ${l.observed_percent.toFixed(0)}% of the region seen. ${region.watched ? "It is being watched, so a big drop or surge raises an alert." : "It is not watched; switch it on in the Regions panel to be alerted."} Open it there for its light history.` : `${region.name} has not been measured yet. Open it in the Regions panel and its history is measured on first look.`;
  }
  if (has(q, "not showing", "not show", "cannot see", "can't see", "nothing on the map", "blank", "missing", "why")) {
    const out: string[] = [];
    const bad = c.health?.checks.find((k) => !k.ok);
    if (bad) out.push(`Data: ${bad.text}.`);
    if (!c.days.length) out.push("No night is registered yet, so there is nothing to draw. The collector delivers nights when they appear in the night-light folder (Administration > Night-light operations > Run now).");
    const d = c.days.find((x) => x.date === c.date);
    if (c.days.length && !d) out.push("No night is chosen. Pick one in the Mosaic Timeline panel.");
    if (d?.state === "no_light") out.push(`${dayText(d.date)} has no accepted light (cloud, moon or viewing angle removed every cell), so there is no picture of light that night. That is a gap, not darkness. Try another night.`);
    if (d && d.state === "accepted" && !d.has_display) out.push(`${dayText(d.date)} has numbers but no picture was delivered for it.`);
    if (d && d.has_display && !c.picture.present) out.push("The night's picture is not in the Layers list yet; it loads when the night is chosen. Wait a moment, or choose the night again.");
    if (c.picture.present && !c.picture.visible) out.push("The layer “Night light (radiance)” is switched off in the Layers panel. Tick it.");
    if (c.picture.present && c.picture.opacity < 0.2) out.push(`The layer's opacity is ${Math.round(c.picture.opacity * 100)}%. Raise it in the Layers panel.`);
    if (!out.length) out.push("Everything looks in order: data present, night chosen, picture layer on. Zoom to a lit area (India, the Gulf, East Asia) and check the base map: night light shows best on the dark map. If it is still blank, reload the page.");
    return out.join("\n");
  }
  if (has(q, "latest", "last night", "newest", "today", "when")) {
    const t = [...c.days].sort((a, b) => b.date.localeCompare(a.date));
    const withLight = t.find((x) => x.state === "accepted");
    if (!t.length) return "No night is registered yet.";
    const age = c.health?.age_days;
    return `The latest registered night is ${dayText(t[0].date)}${t[0].state === "no_light" ? " (no accepted light)" : ""}${age !== undefined && age !== null ? `, ${age} day${age === 1 ? "" : "s"} ago` : ""}. The latest with accepted light is ${withLight ? `${dayText(withLight.date)}, ${withLight.valid_cells.toLocaleString("en-US")} cells` : "none"}. ${c.health && c.health.verdict !== "healthy" ? "The data is out of date: " + (c.health.checks.find((k) => !k.ok)?.text ?? "") : ""}`.trim();
  }
  if (has(q, "judge", "how are", "rule", "threshold", "normal")) {
    const s = c.settings;
    return s ? `Each watched region is compared with its own normal: the median of its observed nights in the last ${s.baseline_days} days (at least ${s.min_baseline_nights} nights needed). A fall of ${s.drop_percent}% or more is an outage, a rise of ${s.surge_percent}% or more a surge. A night where less than ${s.min_observed_percent}% of the region was seen is not trusted, and nights older than ${s.alert_recent_days} days never alert. Administrators can change these in Night-light operations.` : "The rules could not be read just now.";
  }
  if (has(q, "change", "outage", "surge", "alert", "dropped", "drop") && has(q, "region", "most", "which", "what", "recent", "alert", "outage", "surge")) {
    if (!c.events.length) return "No outage or surge has been found. A watched region needs a few nights of history before a change can be judged against its own normal.";
    const top = [...c.events].sort((a, b) => Math.abs(b.change_percent ?? 0) - Math.abs(a.change_percent ?? 0)).slice(0, 5);
    return "Biggest moves found:\n" + top.map((e) => `- ${e.place}, ${dayText(e.date)}: ${e.rule === "outage" ? "outage" : "surge"} ${changeText(e.change_percent)} (${radianceText(e.mean)} against a normal of ${radianceText(e.baseline)})`).join("\n");
  }
  if (has(q, "low", "average", "high", "class", "mean", "nw", "radiance", "bright")) {
    return "Brightness classes in nW/cm²/sr: Low is under 5, Average is 5 to under 30, High is 30 and above. Cells under 0.5 count as no light. Switch the classes on in the Intensity panel and they appear as layers on the map.";
  }
  return `I answer from the night-light data in this workspace, not from a model. Try: ${SUGGESTIONS.map((s) => `“${s}”`).join(", ")}, or ask about a region by name.`;
}
