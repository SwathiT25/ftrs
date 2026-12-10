import { launch, check, failed } from "./lib.mjs";
const engine = process.argv[2] || "maplibre";
const { browser, page, errors } = await launch(engine);
await page.click('.rail-tab[data-window="changeWindow"]'); await page.waitForTimeout(1500);
const opts = await page.$$eval("#aoiTlRegion option", (o) => o.map((x) => x.value).filter(Boolean));
console.log("regions:", opts.length);
await page.selectOption("#aoiTlRegion", opts[0]); await page.waitForTimeout(1000);
await page.click("#cdSubmitAnalysisBtn"); await page.waitForTimeout(16000);
// switch heat-map base to OpenStreetMap, lower opacity so the clipped OSM shows through
await page.evaluate(() => { const r = document.querySelector('input[type=radio][value=osm]'); if (r) { r.checked = true; r.dispatchEvent(new Event("change", { bubbles: true })); r.click(); } });
await page.waitForTimeout(3000);
const st = await page.evaluate(() => { const m = window.worldMapState.map; const h = m._hosts ? Object.keys(m._hosts) : "leaflet"; return { hosts: h, zoom: m.getZoom(), hasPcOsm: !!m.getPane("pcOsm") }; });
console.log(JSON.stringify(st));
if (engine === "maplibre") check("OSM/labels clipped to the BBOX via clip canvas", Array.isArray(st.hosts) && st.hosts.includes("pcOsm"));
await page.screenshot({ path: `e2e/out/${engine}-heat.png` });
console.log(errors.length ? "ERRORS:\n" + [...new Set(errors)].join("\n") : "no page errors");
await browser.close(); process.exit(failed() || errors.length ? 1 : 0);
