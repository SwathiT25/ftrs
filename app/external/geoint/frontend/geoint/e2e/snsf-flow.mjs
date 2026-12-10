import { chromium } from "playwright";
const SN = process.env.E2E_SNSF_BASE || "http://127.0.0.1:8350", GI = process.env.E2E_BASE || "http://127.0.0.1:8096", USER = process.env.E2E_SNSF_USER, PW = process.env.E2E_SNSF_PASSWORD;
const b = await chromium.launch({ args: ["--no-sandbox"] });
let pass = 0, fail = 0; const check = (n, ok, x = "") => { ok ? pass++ : fail++; console.log(ok ? "PASS" : "FAIL", n, x); };
const login = async () => { const r = await fetch(SN + "/api/auth/login", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ username: USER, password: PW }) }); return r.json(); };
const txt = async f => { try { return (await f.locator("body").innerText({ timeout: 800 })).replace(/\s+/g, " "); } catch { return ""; } };
// watch the GeoInt frame while `action` runs; report whether the login screen was EVER visible and whether the workspace ends up loaded
async function watch(p, action, ms = 25000) {
  let sawLogin = false, ok = false; const act = action();
  const end = Date.now() + ms;
  while (Date.now() < end) {
    const f = p.frames().find(x => x.url().startsWith(GI)); const t = f ? await txt(f) : "";
    if (/Welcome back|Sign in with SNSF|Your session has ended/.test(t)) sawLogin = true;
    if (/GeoInt/.test(t) && /(Mosaic|Layers|Timeline)/i.test(t) && !/Welcome back/.test(t)) { ok = true; if (Date.now() > end - ms + 4000) break; }
    await p.waitForTimeout(150);
  }
  await act; return { sawLogin, ok };
}
const seed = (ctx, tok, user, logId) => ctx.addInitScript(([t, u, l]) => { try { if (!sessionStorage.getItem("__s")) { sessionStorage.setItem("__s", "1"); localStorage.setItem("intel_ops_token", t); localStorage.setItem("intel_ops_user", JSON.stringify(u)); if (l) localStorage.setItem("intel_ops_log_id", String(l)); } } catch {} }, [tok, user, logId]);

const r1 = await login(); const ctx = await b.newContext(); await seed(ctx, r1.access_token, r1.user, r1.log_id);
const p = await ctx.newPage(); const errs = []; p.on("pageerror", e => errs.push(e.message.slice(0, 120)));
let res = await watch(p, () => p.goto(SN + "/satellite-imagery", { waitUntil: "domcontentloaded" }));
check("1 open Satellite Imagery in SNSF: workspace, login screen never shown", res.ok && !res.sawLogin, JSON.stringify(res));

res = await watch(p, () => p.reload({ waitUntil: "domcontentloaded" }));
check("2 HARD refresh of the SNSF page: workspace again, login screen never shown", res.ok && !res.sawLogin, JSON.stringify(res));

// the person's GeoInt session is ended on the server (as after a logout elsewhere / expiry), then GeoInt is reloaded
const csrf = (await (await ctx.request.get(GI + "/fortress/access/session")).json()).csrf;
await ctx.request.post(GI + "/fortress/access/logout", { headers: { "X-GeoInt-CSRF": csrf, Origin: GI } });
res = await watch(p, () => p.reload({ waitUntil: "domcontentloaded" }));
check("3 GeoInt session ended, page reloaded: signs back in by itself, login screen never shown", res.ok && !res.sawLogin, JSON.stringify(res));

// the exact report: log out of SNSF, log in again
await fetch(SN + "/api/auth/logout", { method: "POST", headers: { "Content-Type": "application/json", Authorization: "Bearer " + r1.access_token }, body: JSON.stringify({ log_id: r1.log_id }) });
await p.waitForTimeout(1000);
const r2 = await login();
await p.evaluate(([t, u, l]) => { localStorage.setItem("intel_ops_token", t); localStorage.setItem("intel_ops_user", JSON.stringify(u)); localStorage.setItem("intel_ops_log_id", String(l)); }, [r2.access_token, r2.user, r2.log_id]);
res = await watch(p, () => p.goto(SN + "/satellite-imagery", { waitUntil: "domcontentloaded" }));
check("4 SNSF logout then login again: workspace, login screen never shown", res.ok && !res.sawLogin, JSON.stringify(res));
const s = await (await ctx.request.get(GI + "/fortress/access/session")).json();
check("4b signed in as developer_testing (Super admin)", s.authenticated && s.roles.includes("platform_admin"));

// the SNSF sign-in is closed while the page stays open -> within ~35 s GeoInt must not leave a login screen behind in the frame
await fetch(SN + "/api/auth/logout", { method: "POST", headers: { "Content-Type": "application/json", Authorization: "Bearer " + r2.access_token }, body: JSON.stringify({ log_id: r2.log_id }) });
const stale = await fetch(SN + "/api/auth/sso/code", { method: "POST", headers: { "Content-Type": "application/json", Authorization: "Bearer " + r2.access_token }, body: JSON.stringify({ client_id: "geoint", redirect_uri: GI + "/fortress/access/sso/callback", state: "s".repeat(20), code_challenge: "A".repeat(43) }) });
check("4c a logged-out SNSF token can no longer start a GeoInt session", stale.status === 401, "status " + stale.status);
await p.waitForTimeout(40000);
const f = p.frames().find(x => x.url().startsWith(GI)); const t5 = f ? await txt(f) : "";
const s5 = await (await ctx.request.get(GI + "/fortress/access/session")).json();
check("5 SNSF closed elsewhere: GeoInt session ended server-side", s5.authenticated === false);
check("5b ...and the frame shows no 'session ended' login panel (idle page just waits)", !/Your session has ended/.test(t5), t5.slice(0, 80));
check("no script errors", errs.length === 0, JSON.stringify(errs));
await ctx.close();

// direct visit in PRODUCTION: no login page, no app: a note that GeoInt lives inside SNSF, plus its health
{ const c2 = await b.newContext(); const q = await c2.newPage(); await q.goto(GI + "/", { waitUntil: "networkidle" }); await q.waitForTimeout(2500);
  const t = await txt(q);
  check("6 production: direct visit stays on GeoInt and says it is production / used inside SNSF", q.url().startsWith(GI) && /production deployment/i.test(t) && /inside SNSF/i.test(t), t.slice(0, 90));
  check("6b ...no login form, no 'Sign in with SNSF', no 'could not sign you in'", !/Welcome back|Sign in with SNSF|could not sign you in|Username|Password/i.test(t));
  check("6c ...shows the health of the site (web server + application running)", /Web server running/.test(t) && /Application running/.test(t), t.slice(t.indexOf("Service health"), t.indexOf("Service health") + 70));
  await q.goto(GI + "/admin/users", { waitUntil: "domcontentloaded" }); await q.waitForTimeout(1500);
  check("6d ...same for any other direct address (e.g. /admin/users)", /production deployment/i.test(await txt(q)));
  await c2.close(); }
// ?local=1 (break-glass for the operator) still reaches the GeoInt account form
{ const c3 = await b.newContext(); const q = await c3.newPage(); await q.goto(GI + "/?local=1", { waitUntil: "networkidle" }); await q.waitForTimeout(1200);
  check("7 operator break-glass ?local=1 shows the GeoInt account form", /Welcome back/.test(await txt(q)) && /Username/.test(await txt(q)));
  await q.goto(GI + "/admin/users", { waitUntil: "domcontentloaded" }); await q.waitForTimeout(1200);
  check("7b ...and keeps working for that tab (no production note while the operator moves around)", !/production deployment/i.test(await txt(q))); await c3.close(); }
console.log("\nRESULT:", pass, "passed,", fail, "failed"); await b.close();
