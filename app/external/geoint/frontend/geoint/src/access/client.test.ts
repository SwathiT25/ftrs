import assert from "node:assert/strict";
import { afterEach, beforeEach, describe, it } from "node:test";
import {
  AccessApiError,
  accessApi,
  configureAccessApi,
  setCsrfToken,
  setStepUpHandler,
  setUnauthenticatedHandler,
} from "./client";

type Call = { url: string; init: RequestInit };
const calls: Call[] = [];
let queue: Array<{ status: number; body?: unknown; headers?: Record<string, string> }> = [];
const realFetch = globalThis.fetch;

function respond(): Response {
  const next = queue.shift() ?? { status: 200, body: {} };
  return new Response(next.body === undefined ? null : JSON.stringify(next.body), {
    status: next.status,
    headers: { "content-type": "application/json", ...(next.headers ?? {}) },
  });
}

beforeEach(() => {
  calls.length = 0;
  queue = [];
  configureAccessApi({ prefix: "/fortress/access" });
  setCsrfToken(null);
  setStepUpHandler(null);
  setUnauthenticatedHandler(null);
  globalThis.fetch = (async (url: string | URL | Request, init?: RequestInit) => {
    calls.push({ url: String(url), init: init ?? {} });
    return respond();
  }) as typeof fetch;
});
afterEach(() => {
  globalThis.fetch = realFetch;
});

describe("access client", () => {
  it("builds URLs under the module prefix and sends credentials, no-store, JSON", async () => {
    queue.push({ status: 200, body: { authenticated: false } });
    await accessApi.session();
    assert.equal(calls[0].url, "/fortress/access/session");
    assert.equal(calls[0].init.credentials, "same-origin");
    assert.equal(calls[0].init.cache, "no-store");
  });

  it("adds the CSRF header to unsafe methods only", async () => {
    setCsrfToken("tok123");
    queue.push({ status: 200, body: { items: [] } }, { status: 200, body: { status: "ok" } });
    await accessApi.users();
    await accessApi.logout();
    const get = new Headers(calls[0].init.headers as HeadersInit);
    const post = (calls[1].init.headers ?? {}) as Record<string, string>;
    assert.equal(get.get("X-GeoInt-CSRF"), null);
    assert.equal(post["X-GeoInt-CSRF"], "tok123");
  });

  it("encodes path ids and query parameters", async () => {
    queue.push({ status: 200, body: {} }, { status: 200, body: { items: [] } });
    await accessApi.user("a/b c");
    await accessApi.users({ q: "x y", status: "", limit: 5 });
    assert.equal(calls[0].url, "/fortress/access/admin/users/a%2Fb%20c");
    assert.equal(calls[1].url, "/fortress/access/admin/users?q=x+y&limit=5");
  });

  it("turns error bodies into AccessApiError with code, message and Retry-After", async () => {
    queue.push({ status: 429, body: { detail: "too_many_attempts", message: "slow down" }, headers: { "Retry-After": "120" } });
    await assert.rejects(
      () => accessApi.login("a@b.c", "x"),
      (e: unknown) => e instanceof AccessApiError && e.status === 429 && e.code === "too_many_attempts" && e.retryAfterSeconds === 120 && e.message === "slow down",
    );
  });

  it("reads and sets what an administrator can see: PUT with the mode and the assigned user ids, the server's plain refusal kept", async () => {
    setCsrfToken("tok");
    queue.push(
      { status: 200, body: { user_id: "a/1", mode: "managed", managed_users: [{ user_id: "u2", email: "u2@x.org", full_name: "U Two", status: "active" }] } },
      { status: 200, body: { user_id: "a/1", mode: "all", managed_users: [] } },
      { status: 403, body: { detail: "admin_scope_platform_only", message: "only a platform administrator may change what an administrator can see" } },
    );
    const view = await accessApi.adminScope("a/1");
    assert.equal(calls[0].url, "/fortress/access/admin/users/a%2F1/scope");
    assert.equal(view.managed_users[0].email, "u2@x.org");
    await accessApi.setAdminScope("a/1", { mode: "all", managed_users: [] });
    assert.equal(calls[1].init.method, "PUT");
    assert.deepEqual(JSON.parse(String(calls[1].init.body)), { mode: "all", managed_users: [] });
    assert.equal((calls[1].init.headers as Record<string, string>)["X-GeoInt-CSRF"], "tok");
    await assert.rejects(
      () => accessApi.setAdminScope("a/1", { mode: "managed", managed_users: ["u2"] }),
      (e: unknown) => e instanceof AccessApiError && e.status === 403 && e.code === "admin_scope_platform_only" && /platform administrator/.test(e.message),
    );
    assert.deepEqual(JSON.parse(String(calls[2].init.body)), { mode: "managed", managed_users: ["u2"] });
  });

  it("falls back gracefully on non-JSON error bodies", async () => {
    globalThis.fetch = (async () => new Response("<html>bad gateway</html>", { status: 502 })) as typeof fetch;
    await assert.rejects(() => accessApi.system(), (e: unknown) => e instanceof AccessApiError && e.status === 502 && e.code === "http_502");
  });

  it("retries once after a successful step-up and propagates a refused one", async () => {
    setCsrfToken("t");
    let prompts = 0;
    setStepUpHandler(async () => (prompts++, true));
    queue.push({ status: 401, body: { detail: "step_up_required" } }, { status: 201, body: { user: { user_id: "u" } } });
    await accessApi.createUser({ email: "a@b.c", full_name: "A", roles: [] });
    assert.equal(prompts, 1);
    assert.equal(calls.length, 2);

    queue.push({ status: 401, body: { detail: "step_up_required" } });
    setStepUpHandler(async () => false);
    await assert.rejects(() => accessApi.createUser({ email: "x@b.c", full_name: "A", roles: [] }), (e: unknown) => e instanceof AccessApiError && e.code === "step_up_required");
  });

  it("does not loop forever when step-up keeps failing after approval", async () => {
    setStepUpHandler(async () => true);
    queue.push({ status: 401, body: { detail: "step_up_required" } }, { status: 401, body: { detail: "step_up_required" } });
    await assert.rejects(() => accessApi.deleteUser("u1"), (e: unknown) => e instanceof AccessApiError && e.status === 401);
    assert.equal(calls.length, 2);                                   // exactly one retry
  });

  it("reports a lost session on authentication_required, but not for anonymous probes", async () => {
    let lost = 0;
    setUnauthenticatedHandler(() => { lost++; });
    queue.push({ status: 401, body: { detail: "authentication_required" } });
    await assert.rejects(() => accessApi.users());
    assert.equal(lost, 1);
    queue.push({ status: 401, body: { detail: "invalid_credentials" } });
    await assert.rejects(() => accessApi.login("a@b.c", "bad"));
    assert.equal(lost, 1);                                           // login failures are not "session lost"
  });

  it("never sends the token anywhere except same-origin relative URLs", async () => {
    setCsrfToken("secret");
    queue.push({ status: 200, body: {} });
    await accessApi.logout();
    assert.ok(calls[0].url.startsWith("/"));                         // relative: cannot leak cross-origin
  });
});
