import { test } from "node:test";
import assert from "node:assert/strict";
import type { NightDay, RegionRow } from "./api";
import { answer, type AssistantContext } from "./assistant-logic";

const day = (date: string, state: NightDay["state"] = "accepted", display = true): NightDay => ({ date, state, registered_at: null, satellites: ["noaa21"], used_satellite: "noaa21", valid_cells: 10, mean_radiance: 1, has_display: display, has_cloud: false, has_quality: false });
const base = (o: Partial<AssistantContext> = {}): AssistantContext => ({ health: { verdict: "healthy", checks: [], nights: 1, latest: "2026-11-12", age_days: 2 }, days: [day("2026-11-12")], date: "2026-11-12", events: [], regions: [], settings: null,
  picture: { present: true, visible: true, opacity: 0.8 }, ...o });
const region = { region_id: 1, name: "Korla-1", kind: "preset", lat: 1, lon: 1, watched: true, geometry: { type: "Polygon", coordinates: [] }, latest: { date: "2026-11-12", mean: 3.2, observed_percent: 80 } } as unknown as RegionRow;

test("why is it not showing: names the real reason, in order of likelihood", () => {
  assert.match(answer("Why is the night light not showing?", base({ days: [], date: "", health: { verdict: "down", checks: [{ name: "nights", ok: false, text: "no night is registered yet" }], nights: 0, latest: null } })), /No night is registered/);
  assert.match(answer("why is it not showing", base({ days: [day("2026-11-12", "no_light")] })), /not darkness/);
  assert.match(answer("why is it not showing", base({ picture: { present: true, visible: false, opacity: 1 } })), /switched off in the Layers panel/);
  assert.match(answer("why is it not showing", base({ picture: { present: true, visible: true, opacity: 0.05 } })), /opacity is 5%/);
  assert.match(answer("why is it not showing", base()), /Everything looks in order/);
});

test("it answers about a region by name, the latest night, changes and the rules, and says what it cannot do", () => {
  assert.match(answer("how bright is korla-1", base({ regions: [region] })), /Korla-1: the latest measured night is 12-11-26, mean 3.20/);
  assert.match(answer("What is the latest night?", base()), /latest registered night is 12-11-26, 2 days ago/);
  assert.match(answer("Which regions changed the most?", base()), /No outage or surge/);
  assert.match(answer("Which regions changed the most?", base({ events: [{ event_id: "a", region_id: 1, location_id: 1, place: "Korla-1", date: "2026-11-11", rule: "outage", mean: 1, baseline: 5, change_percent: -80, observed_percent: 90, alert_id: null } as never] })), /Korla-1, 11-11-26: outage -80%/);
  assert.match(answer("how are outages judged", base({ settings: { baseline_days: 14, min_baseline_nights: 3, drop_percent: 40, surge_percent: 100, min_observed_percent: 50, alert_recent_days: 3 } })), /median of its observed nights in the last 14 days/);
  assert.match(answer("what do low average high mean", base()), /Low is under 5/);
  assert.match(answer("tell me a joke", base()), /not from a model/);
});
