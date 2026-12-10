// Opens the Pipeline Health dashboard and the Change Detection page and lists every colour used that is NOT a design-system token (color.md).
import { launch } from "./lib.mjs";
const base = process.argv[2] || "http://127.0.0.1:8099";
const { browser, page, errors } = await launch("leaflet", base);
await page.click('.rail-tab[data-window="downloadWindow"]'); await page.waitForTimeout(1500);
await page.click("#dhSubnavPipeline"); await page.waitForTimeout(1500);
await page.click("#pipelineHealthOpen"); await page.waitForTimeout(9000);
await page.click("#phInfoBtn").catch(() => {}); await page.waitForTimeout(500);
const hex = (v) => v;
const tokens = await page.evaluate(() => {
  const cs = getComputedStyle(document.documentElement), names = ["--bg-void","--bg-deep","--bg-base","--bg-surface","--bg-elevated","--bg-panel","--bg-card","--bg-raised","--bg-overlay","--bg-sunken","--bg-hover","--bg-active","--bg-glass","--border-dim","--border-mid","--border-glow","--border-accent","--text-primary","--text-secondary","--text-tertiary","--text-muted","--text-disabled","--text-dim","--amber","--amber-dim","--amber-glow","--blue-electric","--blue-glow","--cyan","--cyan-glow","--green-ok","--green-glow","--red-alert","--red-glow","--purple","--orange"];
  const probe = document.createElement("i"); document.body.appendChild(probe); const out = {};
  for (const n of names) { probe.style.color = cs.getPropertyValue(n).trim(); out[getComputedStyle(probe).color] = n; }
  probe.remove(); return out;
});
async function scan(rootSel) {
  return page.evaluate(({ rootSel, tokens }) => {
    const root = document.querySelector(rootSel); if (!root) return null;
    const bad = {}, parse = (c) => (c.match(/[\d.]+/g) || []).map(Number);
    for (const el of [root, ...root.querySelectorAll("*")]) {
      const cs = getComputedStyle(el);
      for (const prop of ["color", "backgroundColor", "borderTopColor", "borderLeftColor", "borderBottomColor"]) {
        const v = cs[prop], p = parse(v);
        if (!v || p.length < 3 || (p.length === 4 && p[3] === 0)) continue;
        if (prop.startsWith("border") && cs[prop.replace("Color", "Style")] === "none") continue;
        const rgb = `rgb(${p[0]}, ${p[1]}, ${p[2]})`;
        if (tokens[rgb] || tokens[v]) continue;
        if (p.length === 4 && p[3] < 1) continue;            // translucent glow/overlay tints derived from tokens
        const k = prop + " " + v + " <" + el.tagName + "." + String(el.className).slice(0, 30) + ">"; bad[k] = (bad[k] || 0) + 1;
      }
    }
    return bad;
  }, { rootSel, tokens });
}
const fontsUsed = await page.evaluate(() => { const o = document.querySelector("#phOverlay"), m = {}; for (const el of [o, ...o.querySelectorAll("*")]) { if (!el.childNodes.length) continue; const cs = getComputedStyle(el), k = cs.fontFamily.split(",")[0].replace(/["']/g, "") + " " + cs.fontSize + " w" + cs.fontWeight; m[k] = (m[k] || 0) + 1; } return Object.entries(m).sort((a, b) => b[1] - a[1]).slice(0, 14); });
console.log("fontsUsed:", JSON.stringify(fontsUsed));
console.log("pipeline health overlay, colours that are not tokens:", JSON.stringify(await scan("#phOverlay"), null, 1));
await page.screenshot({ path: "e2e/out/palette-health.png" });
await page.evaluate(() => { const o = document.querySelector("#phOverlay"); o.scrollTo(0, 99999); });
await page.waitForTimeout(500);
await page.screenshot({ path: "e2e/out/palette-health-bottom.png" });
await page.click("#phClose").catch(() => {}); await page.waitForTimeout(500);
await page.click('.rail-tab[data-window="changeWindow"]').catch(() => {}); await page.waitForTimeout(2500);
const ch = await scan("#changeWindow"); const top = Object.entries(ch || {}).sort((a, b) => b[1] - a[1]).slice(0, 12);
console.log("change detection panel, most used non-token colours:", JSON.stringify(top, null, 1), "distinct:", Object.keys(ch || {}).length);
console.log(errors.length ? "PAGE ERRORS:\n" + [...new Set(errors)].join("\n") : "no page errors");
await browser.close();
