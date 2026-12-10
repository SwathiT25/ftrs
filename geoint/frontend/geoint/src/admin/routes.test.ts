import assert from "node:assert/strict";
import test from "node:test";
import { idFromLocation, isAdminPath, pathFor } from "./routes";

test("each page has a readable address, and the account page is not under /admin", () => {
  assert.equal(pathFor("users"), "/admin/users");
  assert.equal(pathFor("account"), "/account");
});
test("the admin app serves /admin, /admin/<page> and /account only", () => {
  for (const p of ["/admin", "/admin/", "/admin/users", "/account", "/account/"]) assert.equal(isAdminPath(p), true, p);
  for (const p of ["/", "/administrator", "/accounts", "/fortress/admin"]) assert.equal(isAdminPath(p), false, p);
});
test("the page id is read from the address, and from an old #/id link", () => {
  assert.equal(idFromLocation({ pathname: "/admin/roles", hash: "" }), "roles");
  assert.equal(idFromLocation({ pathname: "/account", hash: "" }), "account");
  assert.equal(idFromLocation({ pathname: "/admin/", hash: "" }), "");
  assert.equal(idFromLocation({ pathname: "/admin/", hash: "#/audit" }), "audit");
});
