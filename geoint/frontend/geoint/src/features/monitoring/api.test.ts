import assert from "node:assert/strict";
import { afterEach, beforeEach, test } from "node:test";
import { setActiveCustomer } from "../../modules/registry";
import { ApiError, apiUrl, call, errorCode, errorText } from "./api";
import { MissingApiPrefixError, joinApiPath, normalizePrefix } from "./prefix";

const realFetch = globalThis.fetch;
const urls: string[] = [];
beforeEach(() => {
  urls.length = 0;
  setActiveCustomer(null);
  globalThis.fetch = (async (url: string | URL | Request, init?: RequestInit) => {
    urls.push(String(url));
    void init;
    return new Response(JSON.stringify({ ok: true }), { status: 200, headers: { "content-type": "application/json" } });
  }) as typeof fetch;
});
afterEach(() => { globalThis.fetch = realFetch; setActiveCustomer(null); });

test("the prefix is normalised and there is NO default", () => {
  assert.equal(normalizePrefix("/fortress"), "/fortress");
  assert.equal(normalizePrefix("fortress"), "/fortress");
  assert.equal(normalizePrefix(" /fortress/ "), "/fortress");
  assert.equal(normalizePrefix("/a/b/"), "/a/b");
  for (const bad of [undefined, null, "", "  ", "/", "//", 5, {}]) assert.throws(() => normalizePrefix(bad), MissingApiPrefixError);
  assert.equal(joinApiPath("/fortress", "/imagery/inspect"), "/fortress/imagery/inspect");
  assert.equal(joinApiPath("fortress/", "imagery/inspect"), "/fortress/imagery/inspect");
  assert.throws(() => joinApiPath(undefined, "/x"), /apiPrefix/);
});

test("every call goes under the active customer's apiPrefix, with the request shape unchanged", async () => {
  setActiveCustomer({ id: "other_customer", version: "1", apiPrefix: "/monitor" });
  assert.equal(apiUrl("/imagery/uploads"), "/monitor/imagery/uploads");
  await call("/locations/polygon/check", { method: "POST", body: JSON.stringify({ geometry: {} }) });
  await call("/imagery/inspect", { method: "POST", body: new FormData() });
  assert.deepEqual(urls, ["/monitor/locations/polygon/check", "/monitor/imagery/inspect"]);
  setActiveCustomer({ id: "fortress_sicd", version: "1", apiPrefix: "/fortress" });
  await call("/analysis");
  assert.equal(urls[2], "/fortress/analysis");
});

test("with no customer, or a customer that set no apiPrefix, a call refuses instead of guessing a route", async () => {
  await assert.rejects(() => call("/imagery/uploads"), MissingApiPrefixError);
  setActiveCustomer({ id: "fortress_sicd", version: "1" });                          // even Fortress gets no hidden default
  await assert.rejects(() => call("/imagery/uploads"), MissingApiPrefixError);
  assert.deepEqual(urls, []);                                                        // nothing was sent
});

test("a failed call keeps the plain sentence, the status and the server's code", async () => {
  setActiveCustomer({ id: "t", version: "1", apiPrefix: "/m" });
  globalThis.fetch = (async () => new Response(JSON.stringify({ detail: { code: "place_limit", message: "You already have 20 places; the limit is 20." } }), { status: 409, headers: { "content-type": "application/json" } })) as typeof fetch;
  await assert.rejects(() => call("/locations/polygon"), (e: unknown) => e instanceof ApiError && e.status === 409 && e.code === "place_limit" && e.message === "You already have 20 places; the limit is 20.");
  assert.equal(errorText(403, { detail: "That password is not correct." }), "That password is not correct.");
  assert.equal(errorCode({ detail: "x" }), "");
});
