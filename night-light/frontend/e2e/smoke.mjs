// Smoke test: load the UI with a given engine, click every rail tab, report console/page errors and map state.
// Usage: node e2e/smoke.mjs [leaflet|maplibre] [baseUrl]
import { chromium } from "playwright-core";
import { readdirSync, mkdirSync } from "node:fs";
import { homedir } from "node:os";
const engine = process.argv[2] || "maplibre", base = process.argv[3] || "http://127.0.0.1:8099";
const root = `${homedir()}/.cache/ms-playwright`;
const dir = readdirSync(root).filter((d) => d.startsWith("chromium_headless_shell")).sort().pop();
const exe = `${root}/${dir}/chrome-headless-shell-linux64/chrome-headless-shell`;
const browser = await chromium.launch({ executablePath: exe, args: ["--use-gl=angle", "--use-angle=swiftshader", "--enable-unsafe-swiftshader", "--ignore-gpu-blocklist"] });
const page = await (await browser.newContext({ viewport: { width: 1440, height: 900 } })).newPage();
const errors = [];
page.on("pageerror", (e) => errors.push("pageerror: " + e.message));
page.on("console", (m) => { if (m.type() === "error" && !/Failed to load resource|ERR_|net::/.test(m.text())) errors.push("console: " + m.text().slice(0, 200)); });
await page.goto(`${base}/?engine=${engine}`, { waitUntil: "load" });
await page.waitForTimeout(5000);
const state = () => page.evaluate(() => ({ engine: window.NL_ENGINE, compat: !!(window.L && window.L.isMaplibreCompat), hasMap: !!(window.worldMapState && window.worldMapState.map), zoom: window.worldMapState?.map?.getZoom?.(), canvas: !!document.querySelector(".maplibregl-canvas") }));
console.log("state", JSON.stringify(await state()));
mkdirSync("e2e/out", { recursive: true });
await page.screenshot({ path: `e2e/out/${engine}-layers.png` });
for (const t of await page.$$eval(".rail-tab", (els) => els.map((e) => e.dataset.window))) {
  await page.click(`.rail-tab[data-window="${t}"]`); await page.waitForTimeout(1500);
  await page.screenshot({ path: `e2e/out/${engine}-${t}.png` });
  console.log("tab", t, "ok");
}
console.log(errors.length ? "ERRORS:\n" + [...new Set(errors)].join("\n") : "no errors");
await browser.close();
