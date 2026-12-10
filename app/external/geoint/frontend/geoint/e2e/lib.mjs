// Shared helpers for the end-to-end checks (API + browser) against a running stack.
//   E2E_BASE=http://127.0.0.1:8096  E2E_ADMIN_EMAIL=...  E2E_ADMIN_PASSWORD=...  node access.mjs
import { randomBytes } from "node:crypto";
import { request } from "playwright";

export const BASE = process.env.E2E_BASE || "http://127.0.0.1:8096";
export const ADMIN = { email: process.env.E2E_ADMIN_EMAIL || "", password: process.env.E2E_ADMIN_PASSWORD || "" };
// throw-away password for the test accounts: random per run (set E2E_TEST_ACCOUNT_PASSWORD to pin one)
export const PASSWORD = process.env.E2E_TEST_ACCOUNT_PASSWORD || `Aa1!${randomBytes(12).toString("base64url")}`;
export const JH = { "Content-Type": "application/json" };
export const j = async (r) => { try { return await r.json(); } catch { return null; } };

const results = [];
export async function check(name, fn) {
  const t0 = Date.now();
  try {
    const r = await fn();
    const ok = r === undefined || r === true || (typeof r === "string") || (r && r.ok !== false);
    const note = typeof r === "string" ? r : r?.note;
    results.push({ name, ok });
    console.log(`${ok ? "PASS" : "FAIL"}  ${name}${note ? "  — " + String(note).slice(0, 220) : ""}  (${Date.now() - t0}ms)`);
  } catch (e) {
    results.push({ name, ok: false });
    console.log(`FAIL  ${name}  — ${String(e).slice(0, 260)}`);
  }
}
export const bad = (note) => ({ ok: false, note });
export function summary() {
  const failed = results.filter((r) => !r.ok);
  console.log(`\n${results.length - failed.length}/${results.length} passed${failed.length ? "\nFAILED: " + failed.map((f) => f.name).join("; ") : ""}`);
  return failed.length;
}

/** A signed-in API client (cookie + CSRF header handled). */
export async function signIn(email, password, base = BASE) {
  const ctx = await request.newContext({ baseURL: base, extraHTTPHeaders: { Accept: "application/json" } });
  const r = await ctx.post("/fortress/access/login", { data: { email, password }, headers: JH });
  const b = await j(r);
  if (!b?.authenticated) throw new Error(`sign-in failed for ${email}: ${r.status()} ${JSON.stringify(b).slice(0, 160)}`);
  const csrf = b.csrf;
  const h = { ...JH, "X-GeoInt-CSRF": csrf };
  return {
    ctx, csrf, session: b,
    get: (u, o) => ctx.get(u, o),
    post: (u, data, o = {}) => ctx.post(u, { data, headers: h, ...o }),
    put: (u, data) => ctx.put(u, { data, headers: h }),
    del: (u) => ctx.delete(u, { headers: h }),
  };
}

/** Admin creates a user (no e-mail), the user accepts the invite with PASSWORD, optionally with sectors assigned. */
export async function createUser(admin, { role = "watchstander", locations = [], name = "E2E Tester" } = {}) {
  const email = `e2e${Date.now() % 1000000}${Math.floor(Math.random() * 90 + 10)}@test.local`;
  const r = await admin.post("/fortress/access/admin/users", { email, full_name: name, roles: [role], send_invite: false });
  const b = await j(r);
  if (!r.ok()) throw new Error(`create user: ${r.status()} ${JSON.stringify(b).slice(0, 160)}`);
  const anon = await request.newContext({ baseURL: BASE });
  const a = await anon.post("/fortress/access/invite/accept", { data: { token: b.invite_token, password: PASSWORD }, headers: JH });
  if (!a.ok()) throw new Error(`accept invite: ${a.status()} ${(await a.text()).slice(0, 160)}`);
  if (locations.length) {
    const g = await admin.put(`/fortress/access/admin/users/${b.user.user_id}/regions`, { direct: locations.map((location_id) => ({ location_id })), groups: [] });
    if (!g.ok()) throw new Error(`assign sectors: ${g.status()}`);
  }
  return { id: b.user.user_id, email, password: PASSWORD };
}
// test accounts are removed (soft-deleted: sessions end at once, e-mail released, hidden from the Users list)
export const disableUser = (admin, id) => admin.del(`/fortress/access/admin/users/${id}`);
