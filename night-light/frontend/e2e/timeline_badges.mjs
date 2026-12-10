// After a monitored site is picked, are the change-detection badges (red spike count, cloud, flagged) visible on the bottom timeline?
import { launch } from "./lib.mjs";

const base = process.argv[2] || "http://127.0.0.1:8099";
const { browser, page, errors } = await launch("leaflet", base);
await page.waitForTimeout(2500);
await page.click("#topbarAlertNoticeBtn").catch((e) => console.log("bell click failed", e.message));
await page.waitForTimeout(1200);
const els = await page.$$("#topbarAlertPopover .pc-al");
await els[0].click();
await page.waitForTimeout(45000);
const info = await page.evaluate(() => {
  const out = { badges: [], chain: [] };
  const badges = [...document.querySelectorAll(".pc-chip-badge")];
  out.count = badges.length;
  out.chips = document.querySelectorAll(".temporal-date-chip").length;
  badges.slice(0, 6).forEach((b) => {
    const r = b.getBoundingClientRect(), cs = getComputedStyle(b);
    out.badges.push({ text: b.textContent, cls: b.className, rect: [Math.round(r.x), Math.round(r.y), Math.round(r.width), Math.round(r.height)], display: cs.display, vis: cs.visibility });
  });
  const vb = document.elementFromPoint(738, 833);
  out.vchain = [];
  for (let e = vb, i = 0; e && i < 9; e = e.parentElement, i++) { const r = e.getBoundingClientRect(), cs = getComputedStyle(e); out.vchain.push(e.tagName + "." + String(e.className).slice(0, 38) + (e.id ? "#" + e.id : "") + " rect=" + [Math.round(r.x), Math.round(r.y), Math.round(r.width), Math.round(r.height)] + " ov=" + cs.overflowX + "/" + cs.overflowY); }
  const b = badges[0];
  out.tickBadges = [...document.querySelectorAll("#datasetTimelineTicks .pc-tick-badge")].map((e) => { const r = e.getBoundingClientRect(); return e.textContent + "@" + Math.round(r.x) + "," + Math.round(r.y); });
  out.tickCount = document.querySelectorAll("#datasetTimelineTicks span").length;
  if (b) {
    let e = b.parentElement;
    for (let i = 0; i < 8 && e; i++, e = e.parentElement) {
      const r = e.getBoundingClientRect(), cs = getComputedStyle(e);
      out.chain.push({ tag: e.tagName + "." + String(e.className).slice(0, 40) + (e.id ? "#" + e.id : ""), rect: [Math.round(r.x), Math.round(r.y), Math.round(r.width), Math.round(r.height)], overflow: cs.overflow, display: cs.display, pos: cs.position });
    }
  }
  out.at = [[738, 833], [883, 833], [1095, 833]].map(([x, y]) => { const e = document.elementFromPoint(x, y); return e ? e.tagName + "." + String(e.className).slice(0, 50) + " <" + (e.parentElement ? e.parentElement.tagName + "." + String(e.parentElement.className).slice(0, 50) : "") + " text=" + (e.textContent || "").slice(0, 8) : null; });
  const bar = document.querySelector("#datasetTimelineBar");
  out.bar = bar ? { open: bar.classList.contains("is-open"), rect: (() => { const r = bar.getBoundingClientRect(); return [Math.round(r.x), Math.round(r.y), Math.round(r.width), Math.round(r.height)]; })() } : null;
  return out;
});
console.log(JSON.stringify(info, null, 1).slice(0, 3500));
await page.screenshot({ path: "e2e/out/timeline-badges.png", clip: { x: 640, y: 800, width: 800, height: 90 } });
console.log(errors.length ? "PAGE ERRORS:\n" + [...new Set(errors)].join("\n") : "no page errors");
await browser.close();
