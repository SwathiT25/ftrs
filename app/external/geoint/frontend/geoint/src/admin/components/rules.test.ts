import assert from "node:assert/strict";
import test from "node:test";
import { isLogin, isName, isRoleId, loginProblem, nameProblem, roleIdProblem } from "./rules";

test("sign-in names follow the server's rule", () => {
  for (const ok of ["kavin_r", "asha.k", "Rahul@Example.com", "a.b@c.in"]) assert.equal(isLogin(ok), true, ok);
  for (const bad of ["ab", "-abc", "a b c", "x@y", "a@b.c", `${"a".repeat(65)}@x.com`]) assert.equal(isLogin(bad), false, bad);
  assert.equal(loginProblem(""), null);                                    // nothing is said about an empty box
  assert.match(loginProblem("ab") ?? "", /3–64/);
});

test("group and service-account names follow the server's rule", () => {
  assert.equal(isName("Eastern Ladakh"), true);
  for (const bad of ["x", "Eastern Ladakh (north)", " "]) assert.equal(isName(bad), false, bad);
  assert.match(nameProblem("a(b)") ?? "", /Not allowed/);
});

test("role ids: 3-41 characters, lowercase, digits and underscore, no hyphen", () => {
  for (const ok of ["ops_lead", "abc", "a" + "b".repeat(40)]) assert.equal(isRoleId(ok), true, ok);
  for (const bad of ["ab", "ops-lead", "1abc", "Ops", "a" + "b".repeat(41)]) assert.equal(isRoleId(bad), false, bad);
  assert.match(roleIdProblem("ops-lead") ?? "", /3–41/);
});
