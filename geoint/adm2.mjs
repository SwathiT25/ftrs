import { createRequire } from "node:module";
const require = createRequire("/data/keerthana/Kavin/geoint_snsf/");
const { chromium } = require("playwright");
const SN = process.env.SN, GI = process.env.GI;
const b = await chromium.launch({ args: ["--no-sandbox"] });
const ctx = await b.newContext({ viewport: { width: 1500, height: 920 } });
const page = await ctx.newPage();
const t0 = Date.now(); const T = () => ((Date.now() - t0) / 1000).toFixed(1);
ctx.on("response", (r) => { if (r.status() >= 400) console.log(T(), "HTTP", r.status(), r.url().replace(/^https?:\/\/[^/]+/, "").slice(0, 90)); });
page.on("pageerror", (e) => console.log(T(), "PAGEERR", e.message.slice(0, 160)));
await page.goto(SN + "/login", { waitUntil: "networkidle" });
await page.fill("#lg-username", process.env.U); await page.fill("#lg-password", process.env.P);
await page.getByRole("button", { name: /sign in/i }).click(); await page.waitForTimeout(4000);
await page.goto(SN + "/satellite-imagery", { waitUntil: "domcontentloaded" }); await page.waitForTimeout(11000);
let fr = page.frames().find((x) => x.url().startsWith(GI));
await fr.evaluate(() => location.assign("/admin")); await page.waitForTimeout(8000);
fr = page.frames().find((x) => x.url().startsWith(GI));
console.log(T(), "admin text:", (await fr.locator("body").innerText()).replace(/\s+/g, " ").slice(0, 300));
for (const name of ["Places & regions", "Scans & data", "OSM monitoring"]) {
  const t = Date.now();
  try { await fr.getByRole("link", { name }).first().click({ timeout: 20000 }); await page.waitForTimeout(3000); console.log(T(), "OK", name, ((Date.now() - t) / 1000).toFixed(1) + "s", (await fr.locator("body").innerText()).replace(/\s+/g, " ").slice(120, 330)); }
  catch (e) { console.log(T(), "FAIL", name, e.message.split("\n")[0]); }
}
await b.close();
