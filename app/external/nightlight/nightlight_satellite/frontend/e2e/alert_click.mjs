// Click a "new spike" alert in the bell popover and see what the map shows: the BBOX heat map, a ring on the spike and the "before -> after nW" label.
import { launch } from "./lib.mjs";

const engine = "leaflet";
const base = process.argv[2] || "http://127.0.0.1:8099";
const want = process.argv[3] || "";
const { browser, page, errors } = await launch(engine, base);
await page.waitForTimeout(2500);
await page.click("#topbarAlertNoticeBtn").catch((e) => console.log("bell click failed", e.message));
await page.waitForTimeout(1500);
const items = await page.$$eval("#topbarAlertPopover .pc-al", (els) => els.map((e) => e.dataset.id + " | " + e.innerText.replace(/\s+/g, " ").slice(0, 80)));
console.log("alerts in the popover:", items.length, items.slice(0, 3));
const pick = want ? Math.max(0, items.findIndex((x) => x.includes(want))) : 0;
await page.screenshot({ path: "e2e/out/alert-0-popover.png" });
const els = await page.$$("#topbarAlertPopover .pc-al");
await els[pick].click();
for (const s of [3, 8, 14]) {
  await page.waitForTimeout(s === 3 ? 3000 : 5500);
  const st = await page.evaluate(() => {
    const m = window.worldMapState && window.worldMapState.map;
    const count = (sel) => document.querySelectorAll(sel).length;
    const pane = document.querySelector(".window-pane:not(.hidden):not([hidden])");
    const info = document.querySelector("#regionSpikeInfo");
    const pop = document.querySelector("#topbarAlertPopover");
    return {
      zoom: m ? m.getZoom() : null,
      center: m ? [m.getCenter().lat.toFixed(3), m.getCenter().lng.toFixed(3)] : null,
      heat: count(".pc-smooth"),
      labels: [...document.querySelectorAll(".pc-lbl")].map((e) => e.innerText),
      rings: count("path.leaflet-interactive"),
      msg: [...document.querySelectorAll(".pc-msg")].map((e) => e.innerText),
      box: count(".pc-bbox-line"),
      window: pane ? pane.id : null,
      info: (info ? info.innerText : "").replace(/\s+/g, " ").slice(0, 160),
      pill: (document.querySelector("#datasetTimelineDate") || {}).textContent,
      popover: pop ? getComputedStyle(pop).display : null,
    };
  });
  console.log("t+" + s + ":", JSON.stringify(st));
  await page.screenshot({ path: "e2e/out/alert-" + s + ".png" });
}
console.log(errors.length ? "PAGE ERRORS:\n" + [...new Set(errors)].join("\n") : "no page errors");
await browser.close();
