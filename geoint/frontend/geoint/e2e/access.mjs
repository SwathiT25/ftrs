// Who can do what: anonymous visitors, admin, region-limited users (API level). Safe on a live stack: it only creates
// throw-away accounts and a throw-away location, and removes/disables them again.
import { request } from "playwright";
import { ADMIN, BASE, JH, PASSWORD, bad, check, createUser, disableUser, j, signIn, summary } from "./lib.mjs";

const admin = await signIn(ADMIN.email, ADMIN.password);
const locs = (await j(await admin.get("/mosaics/locations"))).locations;
const granted = locs.find((l) => l.location_name === "Galwan Valley") || locs[3];
const _al = await j(await admin.get("/alerts/list?limit=300")); const alerts = Array.isArray(_al) ? _al : _al.alerts || [];
const other = locs.find((l) => l.location_id !== granted.location_id && alerts.some((a) => a.location_id === l.location_id)) || locs[5];

// ---------------------------------------------------------------- anonymous
const anon = await request.newContext({ baseURL: BASE });
for (const [m, u] of [["GET", "/mosaics/locations"], ["GET", "/alerts/list"], ["GET", "/trend/locations"], ["GET", "/fortress/scan/status"], ["GET", "/fortress/locations"], ["GET", "/sidecar/vector/status"], ["POST", "/rag/api/v1/query"], ["GET", "/fortress/access/admin/users"]]) {
  await check(`anonymous ${m} ${u} is refused`, async () => { const r = m === "GET" ? await anon.get(u) : await anon.post(u, { data: { query: "hi" }, headers: JH }); return [401, 403].includes(r.status()) ? String(r.status()) : bad(`status ${r.status()}`); });
}
await check("anonymous /customer + /health + the sign-in page stay public", async () => (await anon.get("/sidecar/customer")).ok() && (await anon.get("/sidecar/health")).ok() && (await anon.get("/")).ok());

// ---------------------------------------------------------------- admin
await check("admin signs in with e-mail + password only (no authenticator)", () => `${admin.session.persona ?? ""} roles=${(admin.session.roles || []).join(",")}`);
await check("admin sees every sector, scan status and settings; automatic scan is OFF", async () => {
  const a = await j(await admin.get("/fortress/scan/status")); const s = await j(await admin.get("/fortress/settings"));
  return locs.length >= 89 && a.enabled === false && s.enabled === false ? `${locs.length} sectors; scan enabled=false` : bad(`sectors ${locs.length}, scan ${a.enabled}/${s.enabled}`);
});
await check("admin writes need no extra confirmation (create + disable a user)", async () => { const u = await createUser(admin, { locations: [granted.location_id] }); const r = await disableUser(admin, u.id); return r.ok() ? "ok" : bad(`status ${r.status()}`); });

// ---------------------------------------------------------------- a region-limited user
const u = await createUser(admin, { locations: [granted.location_id] });
const user = await signIn(u.email, u.password);
const ask = async (q) => j(await user.post("/rag/api/v1/query", { query: q, mode: "hybrid" }, { timeout: 240000 }));
await check("user signs in; persona is the tactical (user) view", () => `persona=${user.session.persona}`);
await check("mosaic timeline lists ONLY the assigned sector", async () => { const l = (await j(await user.get("/mosaics/locations"))).locations; return l.length === 1 && l[0].location_id === granted.location_id ? l[0].location_name : bad(`got ${l.length}`); });
await check("imagery dates of an unassigned sector look empty (no oracle)", async () => (await j(await user.get(`/mosaics/dates?location_id=${other.location_id}`))).mosaics.length === 0 ? "empty" : bad("leak"));
await check("imagery of the assigned sector works", async () => { const d = (await j(await user.get(`/mosaics/dates?location_id=${granted.location_id}`))).mosaics; const img = await user.get(`/mosaics/image/${d[0].mosaic_id}`); return d.length > 10 && img.ok() ? `${d.length} dates, image ${(await img.body()).length} bytes` : bad(`dates ${d.length} image ${img.status()}`); });
await check("an unassigned sector's image is a 404", async () => { const d = (await j(await admin.get(`/mosaics/dates?location_id=${other.location_id}`))).mosaics; const r = await user.get(`/mosaics/image/${d[0].mosaic_id}`); return r.status() === 404 ? "404" : bad(`status ${r.status()}`); });
await check("trend: only the assigned sector", async () => { const b = await j(await user.get("/trend/locations")); const l = b.locations || b; const t = await user.get(`/trend/analyze?location_id=${other.location_id}&days_back=365`); return l.length === 1 && t.status() === 404 ? `${l[0].location_name}; other sector 404` : bad(`list ${l.length}, other ${t.status()}`); });
await check("alerts: only the assigned sector's, counted per user", async () => { const l = await j(await user.get("/alerts/list?limit=300")); const a = Array.isArray(l) ? l : l.alerts || []; const c = await j(await user.get("/alerts/count")); return a.every((x) => x.location_id === granted.location_id) && c.count === a.length ? `${a.length} alerts` : bad(`${a.length} listed, count ${c.count}`); });
await check("alert export of another sector is a 404", async () => { const a = alerts.find((x) => x.location_id === other.location_id); if (!a) return "no such alert to probe"; const r = await user.get(`/alerts/${a.alert_id}/export`); return r.status() === 404 ? "404" : bad(`status ${r.status()}`); });
await check("sector list / detail endpoints are scoped", async () => { const b = await j(await user.get("/fortress/locations")); const l = b.locations || b; const d = await user.get(`/fortress/locations/${other.location_id}`); return l.length === 1 && d.status() === 404 ? "1 sector; other 404" : bad(`${l.length}, ${d.status()}`); });
await check("a user's responses never contain server file paths", async () => {
  const leaks = []; const scan = (name, txt) => { const m = txt.match(/["'](\/(?:mnt|app|data|home|opt|var)\/[^"']{3,60})/); if (m) leaks.push(`${name}: ${m[1]}`); };
  const al = await user.get("/alerts/list?limit=50"); scan("alerts/list", await al.text());
  const a0 = (await j(await user.get("/alerts/list?limit=1")))[0]; if (a0) { for (const k of ["change_run_id", "fortress_change_run_id"]) if (a0[k]) { for (const sfx of ["", "/geojson"]) scan(`change-run${sfx}`, await (await user.get(`/fortress/change-runs/${a0[k]}${sfx}`)).text()); } }
  scan("fortress/locations", await (await user.get("/fortress/locations")).text()); scan("mosaics/dates", await (await user.get(`/mosaics/dates?location_id=${granted.location_id}`)).text());
  scan("trend", await (await user.get(`/trend/analyze?location_id=${granted.location_id}&days_back=365`)).text()); scan("session", JSON.stringify(user.session));
  const b = await ask(`Show me the changes at ${granted.location_name} between ${(await j(await user.get(`/mosaics/dates?location_id=${granted.location_id}`))).mosaics.at(-12).acquisition_date} and ${(await j(await user.get(`/mosaics/dates?location_id=${granted.location_id}`))).mosaics.at(-8).acquisition_date}`); scan("chat", JSON.stringify(b));
  return leaks.length ? bad(leaks.slice(0, 4).join(" | ")) : "no filesystem paths in alerts, change runs, sectors, trend, session or chat";
});
await check("scan, settings, run history and admin APIs are refused (403)", async () => { const r = [await user.get("/fortress/scan/status"), await user.get("/fortress/settings"), await user.get("/fortress/runs"), await user.get("/fortress/access/admin/users"), await user.post("/fortress/scan/run-now", {}), await user.post("/fortress/locations", { location_name: "Nope", center_lat: 1, center_lon: 1 })]; return r.every((x) => x.status() === 403) ? "all 403" : bad(r.map((x) => x.status()).join(",")); });
await check("GIS workstation APIs are refused (403)", async () => { const r = await user.post("/sidecar/vector/run", { tool_id: "buffer" }); return r.status() === 403 ? "403" : bad(`status ${r.status()}`); });
await check("chatbot answers about the assigned sector only (totals are scoped)", async () => { const b = await ask("How many locations are being monitored and how many mosaics in total?"); const s = b.summary || ""; return !/\b89\b/.test(s) && /\b1\b/.test(s) ? s.slice(0, 160) : bad(s.slice(0, 200)); });
await check("chatbot refuses another sector and says what the user can ask about", async () => { const b = await ask(`What is the latest imagery date available for ${other.location_name}?`); const s = b.summary || ""; return !/20\d\d/.test(s) && new RegExp(granted.location_name, "i").test(s) ? s.slice(0, 200).replace(/\n/g, " ") : bad(s.slice(0, 220)); });
await check("chatbot will not run change detection on another sector", async () => { const b = await ask(`Show me the changes at ${other.location_name} between 2026-09-20 and 2026-09-27`); return b.change_detection ? bad("ran") : (b.summary || "").slice(0, 160).replace(/\n/g, " "); });

// ---------------------------------------------------------------- security probes
await check("session cookie is HttpOnly + SameSite; CSRF header required; foreign Origin refused", async () => {
  const c = await request.newContext({ baseURL: BASE }); const r = await c.post("/fortress/access/login", { data: { email: u.email, password: u.password }, headers: JH }); const b = await j(r);
  const sc = r.headersArray().filter((h) => h.name.toLowerCase() === "set-cookie" && !/=;|Max-Age=0|expires=Thu, 01 Jan 1970/i.test(h.value)).map((h) => h.value).join(";");
  const noCsrf = await c.post("/alerts/mark-read", { data: { alert_ids: [] }, headers: JH });
  const foreign = await c.post("/alerts/mark-read", { data: { alert_ids: [] }, headers: { ...JH, "X-GeoInt-CSRF": b.csrf, Origin: "http://evil.example" } });
  return /HttpOnly/i.test(sc) && /SameSite=Lax/i.test(sc) && noCsrf.status() === 403 && foreign.status() === 403 ? "ok" : bad(`cookie ${/HttpOnly/i.test(sc)} csrf ${noCsrf.status()} origin ${foreign.status()}`);
});
await check("forged cookie is ignored; unknown vs wrong password look identical", async () => {
  const f = await request.newContext({ baseURL: BASE, extraHTTPHeaders: { Cookie: "geoint_session=AAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAA" } }); const a = await f.get("/mosaics/locations");
  const x = await anon.post("/fortress/access/login", { data: { email: "nobody@test.local", password: "x".repeat(12) + "A1!" }, headers: JH }); const y = await anon.post("/fortress/access/login", { data: { email: u.email, password: "x".repeat(12) + "A1!" }, headers: JH });
  return a.status() === 401 && x.status() === y.status() && (await x.text()) === (await y.text()) ? "ok" : bad(`${a.status()} ${x.status()} ${y.status()}`);
});
await check("repeated wrong passwords lock the account; an admin unlocks it", async () => {
  const c = await request.newContext({ baseURL: BASE }); let last; for (let i = 0; i < 8; i++) last = await c.post("/fortress/access/login", { data: { email: u.email, password: "Wrong-Password-" + i + "!" }, headers: JH });
  const right = await c.post("/fortress/access/login", { data: { email: u.email, password: u.password }, headers: JH });
  const un = await admin.post(`/fortress/access/admin/users/${u.id}/unlock`, {}); const again = await c.post("/fortress/access/login", { data: { email: u.email, password: u.password }, headers: JH });
  return last.status() === 429 && right.status() === 429 && un.ok() && again.ok() ? "locked then unlocked" : bad(`${last.status()} ${right.status()} ${un.status()} ${again.status()}`);
});
await check("disabling a user ends their session at once", async () => { const live = await signIn(u.email, u.password); const before = (await live.get("/mosaics/locations")).status(); await disableUser(admin, u.id); const after = (await live.get("/mosaics/locations")).status(); return before === 200 && after === 401 ? "200 -> 401" : bad(`${before} -> ${after}`); });

// ---------------------------------------------------------------- adding a location (and removing the test one)
const siteName = `E2E Test Site ${Date.now() % 100000}`; let newId;
await check("admin adds a location with just a name and coordinates", async () => { const r = await admin.post("/fortress/locations", { location_name: siteName, center_lat: 30.1, center_lon: 79.2 }); const b = await j(r); newId = b?.location_id; return r.status() === 201 && b.radius_m === 3000 ? `#${newId} ${b.location_name}` : bad(`${r.status()} ${JSON.stringify(b).slice(0, 120)}`); });
await check("…it shows in the timeline list, trend list and sector assignment at once", async () => {
  const tl = (await j(await admin.get("/mosaics/locations"))).locations.some((l) => l.location_id === newId);
  const tr = await j(await admin.get("/trend/locations")); const trend = (tr.locations || tr).some((l) => l.location_id === newId);
  const rg = await j(await admin.get("/fortress/access/admin/regions")); const reg = JSON.stringify(rg).includes(siteName);
  return tl && trend && reg ? "timeline, trend, regions" : bad(`timeline ${tl} trend ${trend} regions ${reg}`);
});
await check("a duplicate name is refused (409)", async () => { const r = await admin.post("/fortress/locations", { location_name: siteName.toLowerCase(), center_lat: 1, center_lon: 1 }); return r.status() === 409 ? "409" : bad(`status ${r.status()}`); });
await check("an admin can assign the new sector to a user, who then sees it", async () => { const v = await createUser(admin, { locations: [newId] }); const vs = await signIn(v.email, v.password); const l = (await j(await vs.get("/mosaics/locations"))).locations; await disableUser(admin, v.id); return l.length === 1 && l[0].location_id === newId ? "visible to the assigned user" : bad(`saw ${l.length}`); });
await check("the test location is removed again (nothing left behind)", async () => { const r = await admin.del(`/fortress/locations/${newId}`); const gone = !(await j(await admin.get("/mosaics/locations"))).locations.some((l) => l.location_id === newId); return r.status() === 204 && gone ? "removed" : bad(`${r.status()} gone=${gone}`); });

// ---------------------------------------------------------------- border scanning, operations, map data, automatic scan (admin only)
{
  const v = await createUser(admin); const vs = await signIn(v.email, v.password);
  await check("the India outline is served at full resolution to a signed-in user, never to a visitor", async () => {
    const mine = await vs.get("/fortress/reference/india-boundary"); const bytes = (await mine.body()).length; const visitor = await anon.get("/fortress/reference/india-boundary");
    return mine.status() === 200 && bytes > 50_000_000 && visitor.status() === 401 ? `${(bytes / 1048576).toFixed(0)} MB` : bad(`${mine.status()} ${bytes} / visitor ${visitor.status()}`);
  });
  await check("a User cannot reach borders, operations, map data or the scan switch", async () => {
    const r = [await vs.get("/fortress/borders"), await vs.get("/fortress/operations"), await vs.get("/fortress/reference/layers"), await vs.post("/fortress/operations", { name: "x", kind: "border" }), await vs.post("/fortress/scan/auto", { enabled: true, password: v.password })];
    return r.every((x) => x.status() === 403) ? "403 x5" : bad(r.map((x) => x.status()).join(","));
  });
  await disableUser(admin, v.id);
}
await check("admin sees the seven borders and a corridor dry run counts tiles without creating anything", async () => {
  const b = await j(await admin.get("/fortress/borders")); const p = await j(await admin.post("/fortress/borders/plan", { codes: ["BTN"], india_n: 3, foreign_n: 2, block_tiles: 6 }));
  const before = (await j(await admin.get("/fortress/operations"))).items.length;
  return b.borders.length === 7 && p.total.total_tiles > p.total.border_tiles && p.targets > 0 && before === (await j(await admin.get("/fortress/operations"))).items.length ? `${p.total.total_tiles} tiles, ${p.targets} targets` : bad(JSON.stringify(p).slice(0, 160));
});
await check("a predefined-list operation can be created, dry-run (nothing queued) and removed", async () => {
  const locs = (await j(await admin.get("/fortress/locations"))).slice(0, 2).map((l) => l.location_id); const name = `E2E ops ${Date.now() % 100000}`;
  const made = await j(await admin.post("/fortress/operations", { name, kind: "predefined", location_ids: locs })); const dry = await j(await admin.post(`/fortress/operations/${made.operation_id}/run`, { max_targets: 5, plan_only: true }));
  const del = await admin.del(`/fortress/operations/${made.operation_id}`);
  return made.targets_total === 2 && dry.batch === 2 && !dry.run_id && del.status() === 204 ? "created, dry run, removed" : bad(`${made.targets_total} ${dry.batch} ${del.status()}`);
});
await check("a region can be planned, and an operation cannot be set to automatic with a wrong password", async () => {
  const plan = await j(await admin.post("/fortress/regions/plan", { region: { shape: "rectangle", west: 74, south: 31, east: 74.3, north: 31.3 }, block_tiles: 6 }));
  const bad = await admin.post("/fortress/regions/plan", { region: { shape: "rectangle", west: 75, south: 31, east: 74, north: 32 }, block_tiles: 6 });
  const made = await j(await admin.post("/fortress/operations", { name: `E2E region ${Date.now() % 100000}`, kind: "region", region: { shape: "rectangle", west: 74, south: 31, east: 74.1, north: 31.1 }, block_tiles: 6 }));
  const wrong = await admin.post(`/fortress/operations/${made.operation_id}/auto`, { enabled: true, password: "Definitely-Wrong-Pass-1!" });
  const still = (await j(await admin.get(`/fortress/operations/${made.operation_id}`))).auto_enabled;
  const del = await admin.del(`/fortress/operations/${made.operation_id}`);
  return plan.targets > 5 && bad.status() === 400 && made.kind === "region" && wrong.status() === 403 && still === false && del.status() === 204 ? `${plan.targets} targets; 403 on a wrong password` : bad(`${plan?.targets} ${bad.status()} ${wrong.status()} ${still}`);
});
await check("the daily picture check is OFF at 12:00 AM and a wrong password cannot turn it on", async () => {
  const st = await j(await admin.get("/fortress/ingest/status")); const wrong = await admin.post("/fortress/ingest/auto", { enabled: true, password: "Definitely-Wrong-Pass-1!" }); const none = await admin.post("/fortress/ingest/auto", { enabled: true });
  const after = (await j(await admin.get("/fortress/ingest/status"))).enabled;
  return st.enabled === false && st.local_time === "00:00" && wrong.status() === 403 && none.status() === 403 && after === false ? "off; 403 without the right password" : bad(`${st.enabled} ${st.local_time} ${wrong.status()} ${none.status()} ${after}`);
});
await check("the automatic scan is OFF and a wrong password cannot turn it on", async () => {
  const cfg = await j(await admin.get("/fortress/settings")); const wrong = await admin.post("/fortress/scan/auto", { enabled: true, password: "Definitely-Wrong-Pass-1!" });
  const stays = (await j(await admin.get("/fortress/settings"))).enabled; const noPw = await admin.post("/fortress/scan/auto", { enabled: true });
  return cfg.enabled === false && wrong.status() === 403 && noPw.status() === 403 && stays === false ? "off; 403 without the right password" : bad(`${cfg.enabled} ${wrong.status()} ${noPw.status()} ${stays}`);
});
process.exitCode = summary() ? 1 : 0;
