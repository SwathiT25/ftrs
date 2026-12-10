import { chromium } from "playwright";
const SN = process.env.E2E_SNSF_BASE || "http://127.0.0.1:8350", GI = process.env.E2E_BASE || "http://127.0.0.1:8096", USER = process.env.E2E_SNSF_USER, PW = process.env.E2E_SNSF_PASSWORD;
const b = await chromium.launch({ args: ["--no-sandbox"] });
let pass = 0, fail = 0; const check = (n, ok, x = "") => { ok ? pass++ : fail++; console.log(ok ? "PASS" : "FAIL", n, x); };
const txt = async f => { try { return (await f.locator("body").innerText({ timeout: 1500 })).replace(/\s+/g, " "); } catch { return ""; } };
// 1) the production page
{ const p = await (await b.newContext({ viewport: { width: 1280, height: 800 } })).newPage(); await p.goto(GI + "/", { waitUntil: "domcontentloaded" }); await p.waitForTimeout(3500);
  await p.screenshot({ path: "/tmp/notice.png" });
  const t = await txt(p);
  check("notice: themed like the login page (header + panel)", /GEOINT/i.test(t) && /Secure workspace/i.test(t) && /Production deployment/i.test(t), t.slice(0, 160));
  check("notice: says used inside SNSF, offers no link to SNSF, shows health", /Used inside SNSF/.test(t) && !/Open SNSF/.test(t) && /Service health/i.test(t) && /All systems running/i.test(t));
  check("notice: no 'Welcome back' / sign in wording", !/Welcome back|Sign in to continue/i.test(t)); }
// 2) theme: SNSF toggle drives GeoInt; GeoInt shows no switch
const r = await (await fetch(SN + "/api/auth/login", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ username: USER, password: PW }) })).json();
const ctx = await b.newContext({ viewport: { width: 1600, height: 900 } });
await ctx.addInitScript(([t, u]) => { try { if (!sessionStorage.getItem("__s")) { sessionStorage.setItem("__s", "1"); localStorage.setItem("intel_ops_token", t); localStorage.setItem("intel_ops_user", JSON.stringify(u)); } } catch {} }, [r.access_token, r.user]);
const p = await ctx.newPage(); const errs = []; p.on("pageerror", e => errs.push(e.message.slice(0, 120)));
await p.goto(SN + "/satellite-imagery", { waitUntil: "domcontentloaded" });
let f; for (let i = 0; i < 24; i++) { await p.waitForTimeout(500); f = p.frames().find(x => x.url().startsWith(GI)); if (f && /Mosaic|Layers|Trend/i.test(await txt(f))) break; }
const themeOf = async fr => fr.evaluate(() => document.documentElement.classList.contains("dark") ? "dark" : "light");
const snsfTheme = () => p.evaluate(() => document.documentElement.getAttribute("data-theme"));
const start = await snsfTheme();
check("theme: GeoInt starts in SNSF's theme (" + start + ")", (await themeOf(f)) === (start === "light" ? "light" : "dark"));
check("theme: GeoInt shows no light/dark switch inside SNSF", (await f.getByRole("button", { name: /Switch to (light|dark) theme/i }).count()) === 0);
for (const target of ["light", "dark", "light"]) {
  // exactly what SNSF's top-bar switch does: set data-theme on <html>, remember it, announce it
  await p.evaluate(t => { document.documentElement.setAttribute("data-theme", t); try { localStorage.setItem("intel_ops_theme", t); } catch {} window.dispatchEvent(new CustomEvent("themechange", { detail: t })); }, target);
  await p.waitForTimeout(900);
  check("theme: SNSF switches to " + target + " -> GeoInt follows", (await themeOf(f)) === target, "GeoInt=" + (await themeOf(f)));
}
await p.screenshot({ path: "/tmp/themed.png" });
// a fresh load while SNSF is in light: GeoInt opens already light (no flash of the other theme)
await p.evaluate(() => { document.documentElement.setAttribute("data-theme", "light"); try { localStorage.setItem("intel_ops_theme", "light"); } catch {} });
await p.reload({ waitUntil: "domcontentloaded" });
for (let i = 0; i < 24; i++) { await p.waitForTimeout(500); f = p.frames().find(x => x.url().startsWith(GI)); if (f && /Mosaic|Layers|Trend/i.test(await txt(f))) break; }
check("theme: reopening in SNSF light -> GeoInt opens light", (await themeOf(f)) === "light");
await p.evaluate(() => { document.documentElement.setAttribute("data-theme", "dark"); try { localStorage.setItem("intel_ops_theme", "dark"); } catch {} window.dispatchEvent(new CustomEvent("themechange", { detail: "dark" })); }); await p.waitForTimeout(800);
// 3) trend page starts empty
await f.getByText("LAYERS", { exact: true }).first().click().catch(() => {}); await p.waitForTimeout(800);
const pre = await txt(f);
await f.getByText("TREND ANALYSIS", { exact: false }).first().click(); await p.waitForTimeout(2500);
await f.getByText("LAYERS", { exact: true }).first().click().catch(() => {}); await p.waitForTimeout(1200);
const t3 = await txt(f);
check("trend: opening the Trend page leaves no layers on the map", /No data layers/i.test(t3) || !/\.(tif|geojson)|Trend ·/i.test(t3), t3.slice(0, 120));
check("no script errors", errs.length === 0, JSON.stringify(errs));
console.log("\nRESULT:", pass, "passed,", fail, "failed"); await b.close();
