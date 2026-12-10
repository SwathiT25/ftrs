import { chromium } from "playwright";
const SN = process.env.E2E_SNSF_BASE, GI = process.env.E2E_BASE, USER = process.env.E2E_SNSF_USER, PW = process.env.E2E_SNSF_PASSWORD;
const r = await (await fetch(SN + "/api/auth/login", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ username: USER, password: PW }) })).json();
const b = await chromium.launch({ args: ["--no-sandbox"] });
const ctx = await b.newContext({ viewport: { width: 1600, height: 1000 } });
await ctx.addInitScript(([t, u]) => { try { if (!sessionStorage.getItem("__s")) { sessionStorage.setItem("__s", "1"); localStorage.setItem("intel_ops_token", t); localStorage.setItem("intel_ops_user", JSON.stringify(u)); } } catch {} }, [r.access_token, r.user]);
const p = await ctx.newPage();
const errs = []; p.on("pageerror", e => errs.push("pageerror " + e.message.slice(0, 150)));
p.on("console", m => { if (m.type() === "error") errs.push("console " + m.text().slice(0, 160)); });
p.on("response", x => { if (x.status() >= 400 && x.url().startsWith(GI)) errs.push(`http ${x.status()} ${x.url().replace(GI, "")}`); });
await p.goto(SN + "/satellite-imagery", { waitUntil: "domcontentloaded" });
let f; for (let i = 0; i < 30; i++) { await p.waitForTimeout(500); f = p.frames().find(x => x.url().startsWith(GI)); if (f && /Mosaic|Layers|Trend/i.test(await f.locator("body").innerText().catch(() => ""))) break; }
await f.getByRole("button", { name: /Account & security/i }).click(); await f.getByRole("menuitem", { name: /Administration/i }).click(); await p.waitForTimeout(2000);
const txt = async () => (await f.locator("body").innerText()).replace(/\s+/g, " ");
const out = { p, f, txt, errs, GI, b };
export default out;
