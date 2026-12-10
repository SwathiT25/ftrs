import { launch } from "./lib.mjs";
const { browser, page } = await launch("leaflet", process.argv[2] || "http://127.0.0.1:8099");
const r = await page.evaluate(async () => { await document.fonts.ready; return { inter: document.fonts.check("13px Inter"), mono: document.fonts.check("13px 'JetBrains Mono'"), faces: [...document.fonts].filter((f) => f.status === "loaded").map((f) => f.family + " " + f.weight).slice(0, 12), body: getComputedStyle(document.body).fontFamily }; });
console.log(JSON.stringify(r, null, 1));
await browser.close();
