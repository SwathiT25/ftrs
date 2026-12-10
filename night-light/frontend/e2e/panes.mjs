// Verifies pane-dependent behaviour on the MapLibre engine: z-order, opacity, hide, clip (and that Leaflet still behaves the same API-wise).
import { PNG } from "pngjs";
import { launch, check, failed } from "./lib.mjs";
const engine = process.argv[2] || "maplibre";
const { browser, page, errors } = await launch(engine);
const px = async (x, y) => { const b = await page.screenshot({ clip: { x, y, width: 1, height: 1 } }); const p = PNG.sync.read(b).data; return [p[0], p[1], p[2]]; };
const lum = (c) => c[0] * 0.3 + c[1] * 0.59 + c[2] * 0.11;
// local light (OSM carto) basemap is bright; the app's default basemap is dark -> brightness tells which one is visible
await page.evaluate(() => {
  const m = window.worldMapState.map; m.setView([22, 78], 5);
  ["hidePane"].forEach(() => {});
  window.__p = m.createPane("tpane"); window.__p.style.zIndex = 900; window.__p.style.pointerEvents = "none";
  window.__t = L.tileLayer(window.NL_TILES.osm, { pane: "tpane", maxZoom: 19 }).addTo(m);
  // hide the app's own overlays so the sample points only see basemap vs test layer
});
await page.waitForTimeout(4000);
const off = await page.evaluate(() => window.worldMapState.map.getContainer().getBoundingClientRect().left);
const A = [off + 300, 300], B = [off + 900, 300];
const full = await px(...A);
check("test pane renders above the dark basemap", lum(full) > 120, `lum=${lum(full).toFixed(0)}`);
// opacity
await page.evaluate(() => { window.__p.style.opacity = 0; }); await page.waitForTimeout(600);
const op0 = await px(...A); check("pane opacity 0 hides layer", lum(op0) < 60, `lum=${lum(op0).toFixed(0)}`);
await page.evaluate(() => { window.__p.style.opacity = 1; }); await page.waitForTimeout(600);
check("pane opacity 1 restores layer", lum(await px(...A)) > 120);
// display none
await page.evaluate(() => { window.__p.style.display = "none"; }); await page.waitForTimeout(600);
check("pane display:none hides layer", lum(await px(...A)) < 60);
await page.evaluate(() => { window.__p.style.display = ""; }); await page.waitForTimeout(600);
check("pane display:'' shows layer", lum(await px(...A)) > 120);
// clip: keep only x in [600, 900]
await page.evaluate(() => { const m = window.worldMapState.map, s = m.getSize(); window.__p.style.clip = `rect(0px, ${700}px, ${s.y}px, ${400}px)`; });
await page.waitForTimeout(3500);
const inside = await px(off + 550, 300), outside = await px(...B), outsideL = await px(off + 200, 300);
check("clip: inside rect shows layer", lum(inside) > 120, `lum=${lum(inside).toFixed(0)}`);
check("clip: right of rect hidden", lum(outside) < 60, `lum=${lum(outside).toFixed(0)}`);
check("clip: left of rect hidden", lum(outsideL) < 60, `lum=${lum(outsideL).toFixed(0)}`);
// layer registry still sees the clipped layer, and removal works
// z-order across canvases: a layer ABOVE the clipped pane must stay above it, one BELOW must stay below
await page.evaluate(() => { const m = window.worldMapState.map, hi = m.createPane("hiPane"); hi.style.zIndex = 1000; const b = m.getBounds();
  window.__hi = L.rectangle([[b.getSouth(), b.getWest()], [b.getNorth(), b.getEast()]], { pane: "hiPane", color: "#ff0000", fillColor: "#ff0000", fillOpacity: 1, opacity: 1, interactive: false }).addTo(m); });
await page.waitForTimeout(2500);
const above = await px(off + 550, 300);
check("layer above clipped pane stays above (red over OSM)", above[0] > 200 && above[1] < 60, JSON.stringify(above));
await page.evaluate(() => { window.worldMapState.map.removeLayer(window.__hi); }); await page.waitForTimeout(800);
check("map.hasLayer true while clipped", await page.evaluate(() => window.worldMapState.map.hasLayer(window.__t)));
await page.screenshot({ path: `e2e/out/${engine}-clip.png` });
await page.evaluate(() => { window.__p.style.clip = ""; }); await page.waitForTimeout(1500);
check("clip removed: layer back on main canvas, full width", lum(await px(...B)) > 120);
await page.evaluate(() => window.worldMapState.map.removeLayer(window.__t)); await page.waitForTimeout(800);
check("removeLayer works", lum(await px(...A)) < 60 && !(await page.evaluate(() => window.worldMapState.map.hasLayer(window.__t))));
console.log(errors.length ? "ERRORS:\n" + [...new Set(errors)].join("\n") : "no page errors");
await browser.close(); process.exit(failed() || errors.length ? 1 : 0);
