// E2E: a pane clipped to a lat/lng box (geo clip, used by the heat-map OSM/labels) must stay on that box under rotate / tilt / globe.
import { PNG } from "pngjs";
import { launch, check, failed } from "./lib.mjs";
const { browser, page, errors } = await launch("maplibre");
const lumAt = async (x, y) => { const p = PNG.sync.read(await page.screenshot({ clip: { x: Math.round(x), y: Math.round(y), width: 1, height: 1 } })).data; return p[0] * 0.3 + p[1] * 0.59 + p[2] * 0.11; };
// bright local OSM tiles in a pane clipped to a box over India; the default basemap is dark, so brightness = "clip layer visible here"
await page.evaluate(() => {
  const m = worldMapState.map; m.setView([22, 78], 5);
  const p = m.createPane("gpane"); p.style.zIndex = 900; p.style.pointerEvents = "none";
  L.tileLayer(NL_TILES.osm, { pane: "gpane", maxZoom: 19 }).addTo(m);
  p.style.clip = "geo(14, 70, 30, 86)";            // south, west, north, east
});
await page.waitForTimeout(4500);
const probe = async (label, lng, lat, wantInside) => {
  const pt = await page.evaluate(([lng, lat]) => { const m = worldMapState.map._m, q = m.project([lng, lat]), r = m.getContainer().getBoundingClientRect(); return { x: r.left + q.x, y: r.top + q.y, ok: q.x > 5 && q.y > 5 && q.x < r.width - 5 && q.y < r.height - 5 }; }, [lng, lat]);
  if (!pt.ok) { check(`${label}: probe point on screen`, false, JSON.stringify(pt)); return; }
  const L = await lumAt(pt.x, pt.y);
  check(`${label}: ${wantInside ? "inside box shows the clipped layer" : "outside box is clipped away"}`, wantInside ? L > 110 : L < 70, `lum=${L.toFixed(0)}`);
};
const inside = [78, 22], out1 = [66, 22], out2 = [78, 33];   // centre of box; 4° west of it; 3° north of it
await probe("flat", ...inside, true); await probe("flat", ...out1, false); await probe("flat", ...out2, false);
const cam = (c) => page.evaluate((c) => { worldMapState.map._m.jumpTo(c); }, c);
await cam({ bearing: 40, pitch: 0, zoom: 4.2, center: [78, 22] }); await page.waitForTimeout(3500);
await probe("rotated 40°", ...inside, true); await probe("rotated 40°", ...out1, false); await probe("rotated 40°", ...out2, false);
await page.screenshot({ path: "e2e/out/clip-rotated.png" });
await cam({ bearing: 25, pitch: 45, zoom: 4.2, center: [78, 22] }); await page.waitForTimeout(3500);
await probe("rotated 25° + tilted 45°", ...inside, true); await probe("rotated 25° + tilted 45°", ...out1, false);
const cc = await page.evaluate(() => { const h = Object.values(worldMapState.map._hosts || {})[0]; const c = h && h._m; return c && { b: Math.round(c.getBearing()), p: Math.round(c.getPitch()) }; });
check("clip canvas camera follows bearing/pitch", cc && cc.b === 25 && cc.p === 45, JSON.stringify(cc));
await page.screenshot({ path: "e2e/out/clip-tilted.png" });
await cam({ bearing: 0, pitch: 0, zoom: 3, center: [78, 22] }); await page.evaluate(() => worldMapState.map._m.setProjection({ type: "globe" })); await page.waitForTimeout(4000);
await probe("globe", ...inside, true); await probe("globe", ...out1, false); await probe("globe", ...out2, false);
const pj = await page.evaluate(() => { const h = Object.values(worldMapState.map._hosts || {})[0]; return h && h._m.getProjection() && h._m.getProjection().type; });
check("clip canvas is on the globe projection too", pj === "globe", String(pj));
await page.screenshot({ path: "e2e/out/clip-globe.png" });
check("no JS errors", errors.length === 0, [...new Set(errors)].slice(0, 3).join(" | "));
await browser.close(); process.exit(failed() ? 1 : 0);
