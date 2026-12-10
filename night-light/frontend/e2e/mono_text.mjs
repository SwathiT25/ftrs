// Lists text that is still set in the mono font although it is words, not numbers or code (Fotress: JetBrains Mono only for code and numbers).
import { launch } from "./lib.mjs";
const { browser, page } = await launch("leaflet", process.argv[2] || "http://127.0.0.1:8099");
await page.waitForTimeout(2500);
const wins = [["layers", "layersWindow"], ["intensity", "analysisWindow"], ["change", "changeWindow"], ["datahub", "downloadWindow"]];
const seen = new Map();
for (const [name, win] of wins) {
  await page.click('.rail-tab[data-window="' + win + '"]').catch(() => {});
  await page.waitForTimeout(2000);
  const rows = await page.evaluate(() => {
    const out = [];
    for (const el of document.querySelectorAll("body *")) {
      const r = el.getBoundingClientRect(); if (r.width < 2 || r.height < 2) continue;
      const cs = getComputedStyle(el); if (!/JetBrains/.test(cs.fontFamily) || cs.display === "none") continue;
      const own = [...el.childNodes].filter((n) => n.nodeType === 3).map((n) => n.textContent).join(" ").trim();
      if (!own) continue;
      const words = own.replace(/[0-9:.\-–·/,%()#×+]/g, " ").split(/\s+/).filter((w) => /^[A-Za-z]{4,}$/.test(w));
      if (words.length < 2) continue;
      out.push((el.id ? "#" + el.id : "") + "." + String(el.className).split(" ").filter(Boolean).slice(0, 2).join(".") + " :: " + own.slice(0, 50));
    }
    return out;
  });
  for (const r of rows) if (!seen.has(r)) seen.set(r, name);
}
console.log([...seen].map(([r, w]) => w + "  " + r).slice(0, 60).join("\n") || "none");
await browser.close();
