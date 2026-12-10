// Custom Draw -> heat map builds (no alerts) -> "monitor this area every day?" -> name -> it joins the regions.
// Usage: node e2e/aoi_flow.mjs [baseUrl]   (takes ~10 minutes: the satellite data of every night is read; the test AOI is deleted at the end)
import { launch } from "./lib.mjs";

const base = process.argv[2] || "http://127.0.0.1:8099";
const POLY = [[39.78, 98.10], [39.78, 98.21], [39.86, 98.21], [39.86, 98.10]];       // about 9 x 9 km near Yuquan, a new area (not one of the 20 sites)
const NAME = "E2E Test Site";
const { browser, page, errors } = await launch("leaflet", base);
const out = (k, v) => console.log(k.padEnd(34), typeof v === "string" ? v : JSON.stringify(v));
await page.waitForTimeout(3000);
await page.click('.rail-tab[data-window="changeWindow"]');
await page.waitForTimeout(1000);
await page.click("#cdModeDrawBtn");
await page.evaluate(async (pts) => { const L = window.L; await aoiTlStageArea({ mode: "custom", latlngs: pts.map((p) => L.latLng(p[0], p[1])), zoomMode: "fit" }); }, POLY);
await page.waitForTimeout(2500);
out("staged", await page.evaluate(() => (document.querySelector("#aoiTlHint") || {}).textContent));
await page.click("#cdSubmitAnalysisBtn");

let last = "", t0 = Date.now(), ready = false;
while (Date.now() - t0 < 25 * 60 * 1000) {
  await page.waitForTimeout(10000);
  const st = await page.evaluate(() => ({ t: (document.querySelector("#cdAoiBuildTxt") || {}).textContent || "", p: (document.querySelector("#cdAoiBuildPct") || {}).textContent || "", err: document.querySelector("#cdAoiBuild")?.classList.contains("is-error") }));
  const line = st.t + " " + st.p;
  if (line !== last) { console.log(`[${Math.round((Date.now() - t0) / 1000)}s]`, line); last = line; }
  if (st.err) break;
  if (/Heat map ready/.test(st.t)) { ready = true; break; }
}
out("heat map ready", ready);
await page.waitForTimeout(4000);
out("heat picture on the map", await page.evaluate(() => document.querySelectorAll("img.pc-smooth, .pc-smooth").length));
out("outline is a polygon (not a km box)", await page.evaluate(() => { const p = document.querySelector("path.pc-bbox-line"); return p ? p.getAttribute("d").slice(0, 60) : null; }));
out("monitor box visible", await page.evaluate(() => { const m = document.querySelector("#aoiMonitorModal"); return m && !m.hidden; }));
out("spike info", await page.evaluate(() => ((document.querySelector("#regionSpikeInfo") || {}).innerText || "").replace(/\s+/g, " ").slice(0, 140)));
await page.screenshot({ path: "e2e/out/aoi-1-ready.png" });

if (ready) {
  await page.fill("#aoiMonitorName", NAME);
  await page.click("#aoiMonitorAdd");
  t0 = Date.now(); last = "";
  while (Date.now() - t0 < 6 * 60 * 1000) {
    await page.waitForTimeout(5000);
    const t = await page.evaluate(() => (document.querySelector("#cdAoiBuildTxt") || {}).textContent || "");
    if (t !== last) { console.log(`[monitor ${Math.round((Date.now() - t0) / 1000)}s]`, t); last = t; }
    if (/is a daily monitor\./.test(t)) break;
  }
  await page.waitForTimeout(3000);
  out("monitors on the server", await page.evaluate(async () => (await (await fetch("/api/v1/aoi/monitors")).json()).monitors.map((m) => m.name)));
  out("region list has the monitor", await page.evaluate((n) => AOI_REGIONS.some((r) => r.name === n && r.aoi), NAME));
  out("dropdown shows the name", await page.evaluate(() => (document.querySelector("#cdRegionDdLabel") || {}).textContent));
  out("BBOX radius box hidden", await page.evaluate(() => getComputedStyle(document.querySelector(".cd-radius-box")).display));
  out("feed alerts for the monitor", await page.evaluate(async (n) => { const f = await (await fetch("/outputs/change_pixel/region_alerts.json", { cache: "no-store" })).json(); return { alerts: f.alerts.filter((a) => a.region === n).length, events: f.region_events.filter((a) => a.region === n).length, peaks: f.peak_table.filter((a) => a.region === n).length, presets_alerts: f.alerts.length }; }, NAME));
  out("heat json has alerts field", await page.evaluate(async () => { const m = (await (await fetch("/api/v1/aoi/monitors")).json()).monitors[0]; const j = await (await fetch(`/outputs/change_pixel/heat/${m.id}_aoi.json`, { cache: "no-store" })).json(); return { aoi: j.aoi, alerts: j.alerts.length, nights: j.nights.length }; }));
  await page.screenshot({ path: "e2e/out/aoi-2-monitor.png" });
  const id = await page.evaluate(async () => (await (await fetch("/api/v1/aoi/monitors")).json()).monitors[0]?.id);
  if (id && process.argv[3] !== "keep") out("cleanup (delete test AOI)", await page.evaluate(async (i) => (await (await fetch(`/api/v1/aoi/monitors/${i}`, { method: "DELETE" })).json()), id));
}
console.log(errors.length ? "PAGE ERRORS:\n" + [...new Set(errors)].join("\n") : "no page errors");
await browser.close();
