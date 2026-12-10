// Product features as an administrator, on real data: mosaics, alerts, trend, chatbot, exports, GIS tools, scan status.
// Read-only unless E2E_DRY_SCAN=1 (then it also runs a dry scan: one location, two dates already on disk, alerts off, no mail).
import { ADMIN, bad, check, j, signIn, summary } from "./lib.mjs";

const c = await signIn(ADMIN.email, ADMIN.password);
const zip = (b) => b.length > 100 && b[0] === 0x50 && b[1] === 0x4b;
const locs = (await j(await c.get("/mosaics/locations"))).locations;
const loc = locs.find((l) => l.mosaic_count >= 3) || locs[0];
let dates;

await check("health + customer discovery", async () => { const b = await j(await c.get("/sidecar/customer")); return (await c.get("/sidecar/health")).ok() && b.customer.id === "fortress_sicd" ? `access mode ${b.customer.access_mode}` : bad("discovery"); });
await check("mosaics: status, sectors, dates, bbox, sizes", async () => {
  const st = await j(await c.get("/mosaics/status")); dates = (await j(await c.get(`/mosaics/dates?location_id=${loc.location_id}`))).mosaics;
  const bb = await c.get(`/mosaics/bbox/${dates[0].mosaic_id}`); const sz = await c.get(`/mosaics/sizes?location_id=${loc.location_id}`);
  return st.available && locs.length >= 89 && dates.length > 0 && bb.ok() && sz.ok() ? `${locs.length} sectors; ${loc.location_name}: ${dates.length} dates` : bad("mosaics");
});
await check("mosaic image, COG and a range request (timeline scrubbing)", async () => { const id = dates[0].mosaic_id; const i = await c.get(`/mosaics/image/${id}`); const g = await c.get(`/mosaics/cog/${id}`, { timeout: 180000 }); const r = await c.get(`/mosaics/cog/${id}`, { headers: { Range: "bytes=0-1023" } }); return i.ok() && g.ok() && [200, 206].includes(r.status()) ? `${(await i.body()).length} bytes` : bad(`${i.status()} ${g.status()} ${r.status()}`); });
await check("sectors in the operations registry match the catalog", async () => { const l = await j(await c.get("/fortress/locations?active_only=false")); return l.length >= locs.length ? `${l.length} registered` : bad(`${l.length} vs ${locs.length}`); });
await check("scan: status, settings, history; the automatic scan is OFF", async () => { const s = await j(await c.get("/fortress/scan/status")); const t = await j(await c.get("/fortress/settings")); const r = await j(await c.get("/fortress/runs?limit=5")); return s.enabled === false && t.enabled === false && Array.isArray(r) ? `enabled=false; ${r.length} past runs` : bad(JSON.stringify([s.enabled, t.enabled])); });

let alert;
await check("alerts: list, counts, locations", async () => { const l = await j(await c.get("/alerts/list?limit=5")); alert = (Array.isArray(l) ? l : l.alerts)[0]; const n = await j(await c.get("/alerts/count")); return alert && n.count > 0 ? `${n.count} alerts` : bad("no alerts"); });
await check("export: alert bundle ZIP", async () => { const r = await c.get(`/alerts/${alert.alert_id}/export`, { timeout: 180000 }); const b = await r.body(); return r.ok() && zip(b) ? `${b.length} bytes` : bad(`status ${r.status()}`); });

let run;
await check("export: a finished scan's change-run GeoJSON and bundle ZIP", async () => {
  const rs = await j(await c.get("/fortress/runs?limit=20")); const done = rs.find((r) => r.status === "completed" && r.total_locations > 0);
  const it = ((await j(await c.get(`/fortress/runs/${done.run_id}`))).items || []).find((i) => i.change_run_id); run = it.change_run_id;
  const g = await j(await c.get(`/fortress/change-runs/${run}/geojson`)); const z = await c.get(`/fortress/change-runs/${run}/download`, { timeout: 180000 }); const b = await z.body();
  return g?.type === "FeatureCollection" && z.ok() && zip(b) ? `${g.features.length} features, ZIP ${b.length} bytes` : bad(`${z.status()}`);
});
await check("trend analysis", async () => { const b = await j(await c.get(`/trend/analyze?location_id=${loc.location_id}&days_back=365`)); return b && "has_data" in b ? `has_data=${b.has_data}` : bad("trend"); });

const ask = async (q) => j(await c.post("/rag/api/v1/query", { query: q, mode: "hybrid" }, { timeout: 280000 }));
await check("chatbot: counts, latest imagery, general knowledge, stored changes", async () => {
  const a = await ask("How many locations are being monitored and how many mosaics do we have in total?"); const b = await ask(`What is the latest imagery date available for ${loc.location_name}?`);
  const g = await ask("What does NDVI stand for?"); const s = await ask("Which location had the largest changed area in 2026?");
  return /89/.test(a.summary) && /20\d\d/.test(b.summary) && /vegetation/i.test(g.summary) && s.success ? "all four answered" : bad([a.summary, b.summary, g.summary, s.summary].map((x) => String(x).slice(0, 60)).join(" | "));
});
await check("chatbot: a fresh change detection on the GPU, with images and ZIP", async () => {
  const d = dates.map((m) => m.acquisition_date); const q = `Show me the changes at ${loc.location_name} between ${d[d.length - 45]} and ${d[d.length - 40]}`; const b = await ask(q); const cd = b.change_detection;
  if (!cd) return bad((b.summary || "").slice(0, 200));
  const kinds = []; for (const k of ["past_png", "present_png", "overlay_png", "mask_png", "heatmap_png", "geojson"]) { const r = await c.get(`/sidecar/assistant/cd-outputs/${cd.file_id}/${k}`); if (r.ok()) kinds.push(k); }
  const z = await c.get(`/sidecar/assistant/cd-outputs/${cd.file_id}/zip?location_name=x&pre_date=${cd.pre_date}&post_date=${cd.post_date}`, { timeout: 120000 }); const zb = await z.body();
  return kinds.length >= 5 && zip(zb) ? `${kinds.length} images, ZIP ${zb.length} bytes, changed ${cd.area_changed_sq_km} km2` : bad(`${kinds.join(",")} zip ${z.status()}`);
});
await check("GIS tools: change-detection model, ingest browse, conversion formats, whitebox, a vector buffer", async () => {
  const cd = await j(await c.get("/sidecar/changedetect/status")); const br = await j(await c.get("/sidecar/duckdb-ingest/browse?dataset=mosaics")); const cf = await c.get("/sidecar/conversion/formats"); const wb = await j(await c.get("/sidecar/whitebox/tools"));
  const pts = { type: "FeatureCollection", features: [{ type: "Feature", properties: {}, geometry: { type: "Point", coordinates: [88.96, 27.4] } }] };
  const v = await c.post("/sidecar/vector/run", { tool_id: "buffer", geojson: pts, parameters: { distance: 100, units: "meters" } });
  return cd.available && br.directories && cf.ok() && wb.tools.length > 100 && v.ok() ? `GPU ${cd.device}; ${wb.tools.length} whitebox tools` : bad(JSON.stringify([cd.available, !!br.directories, cf.status(), v.status()]));
});

if (process.env.E2E_DRY_SCAN === "1") {
  await check("dry scan: one location, two existing dates, alerts off, runs although the automatic scan is off", async () => {
    const s = await j(await c.get("/fortress/settings")); const body = { ...s, alert_enabled: false, recipient_emails: "" };
    for (const k of ["created_at", "updated_at", "updated_by", "planet_api_key_configured", "planet_plan_id_configured", "planet_report_user_configured", "config_id"]) delete body[k];
    await c.put("/fortress/settings", body);
    const live = (await j(await c.get("/fortress/locations"))).find((l) => l.location_name === loc.location_name); const d = dates.map((m) => m.acquisition_date);
    const pre = await j(await c.post("/fortress/scan/preflight", { before_date: d[d.length - 3], after_date: d[d.length - 1], compare_two_dates: true, location_ids: [live.location_id] }));
    if (!pre.ready) return bad("dates are not on disk for this location");
    const q = await j(await c.post("/fortress/scan/run-now", { force: true, compare_two_dates: true, before_date: d[d.length - 3], after_date: d[d.length - 1], location_ids: [live.location_id] }));
    for (let i = 0; i < 240; i++) { const r = (await j(await c.get(`/fortress/runs/${q.run_id}`))).run; if (["completed", "completed_with_errors", "failed"].includes(r.status)) return r.status === "completed" && r.alert_count === 0 ? `completed in ~${i * 5}s, 0 alerts` : bad(JSON.stringify(r)); await new Promise((x) => setTimeout(x, 5000)); }
    return bad("timed out");
  });
}
process.exitCode = summary() ? 1 : 0;
