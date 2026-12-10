import { chromium } from "playwright-core";
import { readdirSync } from "node:fs";
import { homedir } from "node:os";
export async function waitBackend(base, ms = 240000) {
  const t0 = Date.now();
  while (Date.now() - t0 < ms) { try { const r = await fetch(base + "/api/v1/intensity/dates"); if (r.ok) return; } catch (e) { /* down */ } await new Promise((r) => setTimeout(r, 3000)); }
}
export async function launch(engine, base = "http://127.0.0.1:8099") {
  await waitBackend(base);
  const root = `${homedir()}/.cache/ms-playwright`;
  const dir = readdirSync(root).filter((d) => d.startsWith("chromium_headless_shell")).sort().pop();
  const browser = await chromium.launch({ executablePath: `${root}/${dir}/chrome-headless-shell-linux64/chrome-headless-shell`, args: ["--use-gl=angle", "--use-angle=swiftshader", "--enable-unsafe-swiftshader", "--ignore-gpu-blocklist"] });
  const page = await (await browser.newContext({ viewport: { width: 1440, height: 900 } })).newPage();
  const errors = [];
  page.on("pageerror", (e) => errors.push("pageerror: " + e.message + " @ " + String(e.stack || "").split("\n").slice(1, 4).map((l) => l.trim().replace(/http:\/\/[^/]+\//, "")).join(" < ")));
  page.on("console", (m) => { if (m.type() === "error" && !/Failed to load resource|ERR_|net::/.test(m.text())) errors.push("console: " + m.text().slice(0, 200)); });
  await page.goto(`${base}/?engine=${engine}`, { waitUntil: "load" });
  await page.waitForTimeout(4000);
  return { browser, page, errors };
}
let fails = 0;
export const check = (name, ok, extra = "") => { console.log(`${ok ? "PASS" : "FAIL"}  ${name} ${extra}`); if (!ok) fails++; };
export const failed = () => fails;
