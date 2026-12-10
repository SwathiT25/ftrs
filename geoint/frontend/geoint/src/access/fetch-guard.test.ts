import assert from "node:assert/strict";
import { afterEach, beforeEach, describe, it } from "node:test";
import { setCsrfToken } from "./client";
import { installAuthFetch, uninstallAuthFetch } from "./fetch-guard";

type Call = { url: string; headers: Headers; method: string };
const calls: Call[] = [];
let nextStatus = 200;
let nextBody: unknown = {};
const g = globalThis as unknown as { window: { fetch: typeof fetch; location: { href: string; origin: string } } };
let original: typeof g.window | undefined;

beforeEach(() => {
  calls.length = 0;
  nextStatus = 200;
  nextBody = {};
  original = (globalThis as { window?: typeof g.window }).window;
  g.window = {
    location: { href: "https://geoint.example/app/", origin: "https://geoint.example" },
    fetch: (async (input: RequestInfo | URL, init?: RequestInit) => {
      calls.push({ url: String(input), headers: new Headers(init?.headers), method: (init?.method ?? "GET").toUpperCase() });
      return new Response(JSON.stringify(nextBody), { status: nextStatus, headers: { "content-type": "application/json" } });
    }) as typeof fetch,
  };
  setCsrfToken("csrf-token");
});
afterEach(() => {
  uninstallAuthFetch();
  setCsrfToken(null);
  if (original) g.window = original;
  else delete (globalThis as { window?: unknown }).window;
});

describe("auth fetch guard", () => {
  it("adds the CSRF header to same-origin unsafe requests", async () => {
    installAuthFetch({ onSessionLost: () => undefined });
    await g.window.fetch("/fortress/scan/run-now", { method: "POST" });
    await g.window.fetch("https://geoint.example/alerts/mark-read", { method: "put" });
    assert.equal(calls[0].headers.get("X-GeoInt-CSRF"), "csrf-token");
    assert.equal(calls[1].headers.get("X-GeoInt-CSRF"), "csrf-token");
  });

  it("does not add it to safe methods", async () => {
    installAuthFetch({ onSessionLost: () => undefined });
    await g.window.fetch("/alerts/list");
    await g.window.fetch("/alerts/list", { method: "GET" });
    assert.equal(calls[0].headers.get("X-GeoInt-CSRF"), null);
    assert.equal(calls[1].headers.get("X-GeoInt-CSRF"), null);
  });

  it("NEVER leaks the token to another origin", async () => {
    installAuthFetch({ onSessionLost: () => undefined });
    await g.window.fetch("https://tiles.example.org/x", { method: "POST" });
    await g.window.fetch("//evil.example/steal", { method: "POST" });
    await g.window.fetch("https://geoint.example.evil.com/", { method: "DELETE" });
    for (const c of calls) assert.equal(c.headers.get("X-GeoInt-CSRF"), null, c.url);
  });

  it("keeps a caller-provided CSRF header and other headers intact", async () => {
    installAuthFetch({ onSessionLost: () => undefined });
    await g.window.fetch("/x", { method: "POST", headers: { "X-GeoInt-CSRF": "mine", "Content-Type": "application/json" } });
    assert.equal(calls[0].headers.get("X-GeoInt-CSRF"), "mine");
    assert.equal(calls[0].headers.get("Content-Type"), "application/json");
  });

  it("does nothing without a session token", async () => {
    setCsrfToken(null);
    installAuthFetch({ onSessionLost: () => undefined });
    await g.window.fetch("/x", { method: "POST" });
    assert.equal(calls[0].headers.get("X-GeoInt-CSRF"), null);
  });

  it("signals a lost session only for authentication_required, never for step-up or other 401s", async () => {
    let lost = 0;
    installAuthFetch({ onSessionLost: () => { lost++; } });
    nextStatus = 401;
    nextBody = { detail: "step_up_required" };
    await g.window.fetch("/x");
    await new Promise((r) => setTimeout(r, 10));
    assert.equal(lost, 0);
    nextBody = { detail: "authentication_required" };
    await g.window.fetch("/x");
    await new Promise((r) => setTimeout(r, 10));
    assert.equal(lost, 1);
  });

  it("is idempotent to install twice", async () => {
    installAuthFetch({ onSessionLost: () => undefined });
    installAuthFetch({ onSessionLost: () => undefined });
    await g.window.fetch("/x", { method: "POST" });
    assert.equal(calls.length, 1);
  });

  it("fetches the current CSRF token and sends a write once more when the token was stale", async () => {
    let refreshed = 0;
    const queue = [403, 200];
    g.window.fetch = (async (input: RequestInfo | URL, init?: RequestInit) => {            // the fake network, set BEFORE the guard wraps it
      calls.push({ url: String(input), headers: new Headers(init?.headers), method: (init?.method ?? "GET").toUpperCase() });
      const status = queue.shift() ?? 200;
      return new Response(JSON.stringify(status === 403 ? { detail: "csrf_failed" } : { ok: true }), { status, headers: { "content-type": "application/json" } });
    }) as typeof fetch;
    installAuthFetch({ onSessionLost: () => undefined, refreshCsrf: async () => { refreshed++; setCsrfToken("fresh-token"); return true; } });
    const r = await g.window.fetch("/fortress/scan/auto", { method: "POST", body: "{}" });
    assert.equal(r.status, 200);
    assert.equal(refreshed, 1);
    assert.equal(calls[0].headers.get("X-GeoInt-CSRF"), "csrf-token");
    assert.equal(calls[1].headers.get("X-GeoInt-CSRF"), "fresh-token");
  });
});
