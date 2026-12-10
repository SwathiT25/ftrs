/**
 * The inline script in index.html: inside SNSF, a tab with no session starts the sign-in at once (before the app bundle loads); every other case
 * is left to the app. Run in a stub browser: node --import tsx --test src/access/boot-inline.test.ts
 */
import assert from "node:assert/strict";
import { createHash } from "node:crypto";
import { readFileSync } from "node:fs";
import { dirname, resolve } from "node:path";
import { test } from "node:test";
import { fileURLToPath } from "node:url";
import vm from "node:vm";

const html = readFileSync(resolve(dirname(fileURLToPath(import.meta.url)), "../../index.html"), "utf8");
const script = /<script>\s*\/\* Inside SNSF[\s\S]*?<\/script>/.exec(html)![0].replace(/^<script>|<\/script>$/g, "").replace("%BASE_URL%", "/");
const PARENT = "http://192.168.1.26:8301";

interface World {
  framed?: boolean; search?: string; hash?: string; store?: Record<string, string>; ancestor?: string; authenticated?: boolean; trusted?: string[]; mode?: string;
}

async function run(w: World = {}) {
  const store: Record<string, string> = { ...(w.store ?? {}) };
  const calls: string[] = [];
  const text = { textContent: "LOADING…" };
  const boot = { className: "geoint-boot" };
  const win: Record<string, unknown> = {};
  win.self = win; win.top = w.framed === false ? win : {};
  win.sessionStorage = { getItem: (k: string) => store[k] ?? null, setItem: (k: string, v: string) => { store[k] = v; } };
  const location = { search: w.search ?? "?theme=dark", hash: w.hash ?? "", ancestorOrigins: [w.ancestor ?? PARENT], replace: (u: string) => calls.push(u) };
  const ctx: Record<string, unknown> = {
    window: win, location, URLSearchParams, URL, TextEncoder, Uint8Array, DataView, Math, JSON, Date, btoa: (s: string) => Buffer.from(s, "binary").toString("base64"),
    String, Array, document: { referrer: "", getElementById: (id: string) => (id === "geoint-boot" ? boot : text) },
    crypto: { getRandomValues: (a: Uint8Array) => { for (let i = 0; i < a.length; i++) a[i] = (i * 7 + 3) & 255; return a; } },
    fetch: async (url: string) => ({
      json: async () => url.endsWith("sidecar/customer")
        ? { customer: { api_prefix: "/fortress", access_mode: "enforce" } }
        : { authenticated: w.authenticated ?? false, sso: { enabled: true, mode: w.mode ?? "production", snsfOrigins: w.trusted ?? [PARENT] } },
    }),
  };
  win.crypto = ctx.crypto; win.btoa = ctx.btoa;
  vm.createContext(ctx);
  vm.runInContext(script, ctx);
  await new Promise((r) => setTimeout(r, 30));
  return { calls, store, text: text.textContent, boot: boot.className };
}

test("framed, no session, trusted parent: starts the sign-in at once, bound to a secret the app can finish with", async () => {
  const r = await run();
  assert.equal(r.calls.length, 1);
  const u = new URL(r.calls[0], "http://x");
  assert.equal(u.pathname, "/fortress/access/sso/start");
  assert.equal(u.searchParams.get("snsf"), PARENT);
  const secret = r.store["geoint.frame-bind"];
  assert.ok(secret && /^[A-Za-z0-9_-]{43}$/.test(secret));
  assert.equal(u.searchParams.get("bind"), createHash("sha256").update(secret).digest("hex"));   // the hash the server derives the verifier from
  assert.equal(r.text, "SIGNING YOU IN…");
});

test("opened on its own: nothing happens, the page says loading", async () => {
  const r = await run({ framed: false });
  assert.deepEqual(r.calls, []);
  assert.equal(r.text, "LOADING…");
});

test("a session already held in this tab, a deliberate sign-out, a returning sign-in or an error: left to the app", async () => {
  const cases: World[] = [{ store: { "geoint.frame-session": "tok" } }, { store: { "geoint.no-auto-sso": "1" } }, { hash: "#sso_cb=abc~b.x" },
                          { search: "?sso_error=failed" }, { search: "?local=1" }];
  for (const w of cases) {
    assert.deepEqual((await run(w)).calls, [], JSON.stringify(w));
  }
});

test("already signed in by cookie, an untrusted parent, or SNSF sign-in not in production: no redirect", async () => {
  assert.deepEqual((await run({ authenticated: true })).calls, []);
  assert.deepEqual((await run({ trusted: ["http://other.example:1"] })).calls, []);
  assert.deepEqual((await run({ mode: "development" })).calls, []);
});

test("never loops: after two tries within a minute it stops and the app shows its own message", async () => {
  const now = Date.now();
  assert.deepEqual((await run({ store: { "geoint.sso-inline-tries": JSON.stringify([now - 1000, now - 500]) } })).calls, []);
  assert.equal((await run({ store: { "geoint.sso-inline-tries": JSON.stringify([now - 120000, now - 90000]) } })).calls.length, 1);   // old tries do not count
});

test("the light theme from SNSF is used for the splash and remembered", async () => {
  const r = await run({ search: "?theme=light&sso_as=3", framed: false });
  assert.match(r.boot, /light/);
  assert.equal(r.store["geoint.boot-theme"], "light");
});
