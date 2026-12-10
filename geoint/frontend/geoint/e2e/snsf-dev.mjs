import { chromium } from "playwright";
const SN = process.env.E2E_SNSF_BASE || "http://127.0.0.1:8350", GI = process.env.E2E_BASE || "http://127.0.0.1:8096", USER = process.env.E2E_SNSF_USER, PW = process.env.E2E_SNSF_PASSWORD;
const b = await chromium.launch({ args: ["--no-sandbox"] });
let pass = 0, fail = 0; const check = (n, ok, x = "") => { ok ? pass++ : fail++; console.log(ok ? "PASS" : "FAIL", n, x); };
const txt = async p => (await p.locator("body").innerText()).replace(/\s+/g, " ");
const ctx = await b.newContext(), p = await ctx.newPage(), errs = []; p.on("pageerror", e => errs.push(e.message.slice(0, 120)));
await p.goto(GI + "/", { waitUntil: "networkidle" }); await p.waitForTimeout(1200);
check("DEV: opening GeoInt directly shows the login page (no redirect to SNSF)", p.url().startsWith(GI) && /Welcome back/.test(await txt(p)) && /Username/.test(await txt(p)));
await p.getByLabel(/Username/i).fill(USER); await p.getByLabel(/^Password/i).fill(PW); await p.getByRole("button", { name: /^Sign in$/ }).click(); await p.waitForTimeout(4500);
const s = await (await ctx.request.get(GI + "/fortress/access/session")).json();
check("DEV: SNSF username/password signs in", s.authenticated && s.roles.includes("platform_admin"), JSON.stringify(s.roles));
check("DEV: sign-out button available", await (async () => { const m = p.getByRole("button", { name: /Account/ }).first(); await m.click(); await p.waitForTimeout(300); return /Sign out/.test(await txt(p)); })());
await p.keyboard.press("Escape");
await p.reload({ waitUntil: "networkidle" }); await p.waitForTimeout(1500);
check("DEV: a refresh asks to sign in again", /Welcome back/.test(await txt(p)));
const st = await ctx.request.get(GI + "/fortress/access/sso/start", { maxRedirects: 0 });
check("DEV: production-only SNSF redirect endpoint is closed", st.status() === 404, "status " + st.status());
// GeoInt account tab (GeoInt's own accounts) is there and answers like the normal login
await p.getByRole("button", { name: /GeoInt account/ }).click(); await p.getByLabel(/Username/i).fill("nobody@example.org"); await p.getByLabel(/^Password/i).fill("not-a-password-123"); await p.getByRole("button", { name: /^Sign in$/ }).click(); await p.waitForTimeout(2500);
check("DEV: GeoInt account tab (normal GeoInt login) rejects a wrong password with a clear message", /incorrect username or password/i.test(await txt(p)));
// the page framed by SNSF in development also shows the login page (nothing automatic)
const c2 = await b.newContext(); const r = await (await fetch(SN + "/api/auth/login", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ username: USER, password: PW }) })).json();
await c2.addInitScript(([t, u]) => { try { if (!sessionStorage.getItem("__s")) { sessionStorage.setItem("__s", "1"); localStorage.setItem("intel_ops_token", t); localStorage.setItem("intel_ops_user", JSON.stringify(u)); } } catch {} }, [r.access_token, r.user]);
const q = await c2.newPage(); await q.goto(SN + "/satellite-imagery", { waitUntil: "domcontentloaded" }); await q.waitForTimeout(6000);
const f = q.frames().find(x => x.url().startsWith(GI)); const ft = f ? await txt(f) : "";
check("DEV: inside SNSF the frame shows the same login page (frame is allowed)", /Welcome back/.test(ft) && /Username/.test(ft), ft.slice(0, 60));
check("no script errors", errs.length === 0, JSON.stringify(errs));
console.log("\nRESULT:", pass, "passed,", fail, "failed"); await b.close();
