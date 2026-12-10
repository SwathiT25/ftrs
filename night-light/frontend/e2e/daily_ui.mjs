// What a person sees after the daily ingestion: the app loads cleanly, the newest nights are on the timeline / calendar, a moonlit night is shown as a gap (not darkness), a night with light renders.
// Usage: node e2e/daily_ui.mjs [leaflet|maplibre] [baseUrl]
import { launch, check, failed } from "./lib.mjs";
const engine = process.argv[2] || "leaflet", base = process.argv[3] || "http://127.0.0.1:8099";
const { browser, page, errors } = await launch(engine, base);
await page.waitForTimeout(3000);
const hud = await page.evaluate(() => ({ meta: document.querySelector("#statusDataMeta")?.textContent?.trim(), timeline: document.querySelector("#statusDate, .timeline-date, #tlDate")?.textContent?.trim() }));
console.log("status bar:", JSON.stringify(hud));
await page.click('.rail-tab[data-window="analysisWindow"]'); await page.waitForTimeout(2500);
const intensity = await page.evaluate(() => {
  const card = document.querySelector("#intensityTemporalCard");
  const days = [...document.querySelectorAll("#intensityTemporalCard [data-date], #intensityTemporalCard .cal-day, #intensityTemporalCard button")].map((e) => (e.dataset?.date || e.textContent || "").trim()).filter(Boolean);
  return { text: (card?.innerText || "").replace(/\s+/g, " ").slice(0, 400), days: days.slice(0, 40) };
});
console.log("intensity card:", intensity.text);
check("the intensity panel renders", intensity.text.length > 20);
await page.screenshot({ path: `e2e/out/${engine}-daily-intensity.png` });
// the same data the panel uses, for the newest nights
const api = await page.evaluate(async () => {
  const out = {};
  for (const d of ["2026-11-28", "2026-11-12"]) { const r = await fetch(`/api/v1/intensity/data?date=${d}`); const j = await r.json(); out[d] = { http: r.status, cells: j.total_cells, sat: j.satellite }; }
  const n = await (await fetch("/analysis/dnb-basemap/daily")).json(); out.listed = n.nights.map((x) => x.night_id).filter((x) => x >= "2026-11-26").sort();
  return out;
});
console.log("api as the page sees it:", JSON.stringify(api));
check("newest night (11-28) is listed", api.listed.includes("2026-11-28"));
check("11-28 is a gap: 0 accepted cells (moonlit), served without error", api["2026-11-28"].http === 200 && api["2026-11-28"].cells === 0);
check("a night with light (11-12) has cells", api["2026-11-12"].cells > 1000, `cells=${api["2026-11-12"].cells}`);
console.log(errors.length ? "PAGE ERRORS:\n" + [...new Set(errors)].join("\n") : "no page errors");
check("no JS errors while loading", errors.length === 0);
await browser.close(); process.exit(failed() ? 1 : 0);
