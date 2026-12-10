// Screenshots of the main screens (for before / after comparisons of a restyle). Usage: node e2e/shots.mjs <prefix> [baseUrl]
import { launch } from "./lib.mjs";

const prefix = process.argv[2] || "shot";
const base = process.argv[3] || "http://127.0.0.1:8099";
const { browser, page, errors } = await launch("leaflet", base);
await page.waitForTimeout(3000);
const tabs = [["layers", "layersWindow"], ["intensity", "analysisWindow"], ["change", "changeWindow"], ["datahub", "downloadWindow"]];
for (const [name, win] of tabs) {
  await page.click('.rail-tab[data-window="' + win + '"]').catch((e) => console.log("tab", name, "failed:", e.message.split("\n")[0]));
  await page.waitForTimeout(2500);
  await page.screenshot({ path: "e2e/out/" + prefix + "-" + name + ".png" });
}
await page.click("#dhSubnavPipeline").catch(() => {});
await page.waitForTimeout(2500);
await page.screenshot({ path: "e2e/out/" + prefix + "-pipeline.png" });
console.log(errors.length ? "PAGE ERRORS:\n" + [...new Set(errors)].join("\n") : "no page errors");
await browser.close();
