import { launch, check, failed } from "./lib.mjs";
const engine = process.argv[2] || "maplibre";
const { browser, page, errors } = await launch(engine);
await page.click('.rail-tab[data-window="economicBoomWindow"]'); await page.waitForTimeout(3000);
await page.evaluate(() => window.worldMapState.map.setView([23, 80], 6)); await page.waitForTimeout(500);
await page.check("#ebSwipeChk"); await page.waitForTimeout(5000);
const st = await page.evaluate(() => { const m = window.worldMapState.map; return { hosts: m._hosts ? Object.keys(m._hosts) : "leaflet", swipe: !!document.querySelector(".eb-swipe") }; });
console.log(JSON.stringify(st));
check("swipe divider shown", st.swipe);
if (engine === "maplibre") check("left/right panes each have a clip canvas", st.hosts.includes("ebLeft") && st.hosts.includes("ebRight"));
await page.screenshot({ path: `e2e/out/${engine}-swipe.png` });
// drag the divider
const box = await page.locator(".eb-swipe").boundingBox();
await page.mouse.move(box.x + box.width / 2, 400); await page.mouse.down(); await page.mouse.move(box.x - 200, 400, { steps: 6 }); await page.mouse.up(); await page.waitForTimeout(2500);
await page.screenshot({ path: `e2e/out/${engine}-swipe2.png` });
await page.uncheck("#ebSwipeChk"); await page.waitForTimeout(2000);
if (engine === "maplibre") check("clip canvases removed after swipe off", await page.evaluate(() => Object.keys(window.worldMapState.map._hosts || {}).length === 0));
console.log(errors.length ? "ERRORS:\n" + [...new Set(errors)].join("\n") : "no page errors");
await browser.close(); process.exit(failed() || errors.length ? 1 : 0);
