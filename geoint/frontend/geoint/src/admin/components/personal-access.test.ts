import assert from "node:assert/strict";
import test from "node:test";
import type { AdminRole } from "../../access/types";
import { isPersonalRole, personalRoleId, planPersonalAccess, rolePermissions, sameSet } from "./personal-access";

const role = (role_id: string, permissions: string[], extra: Partial<AdminRole> = {}): AdminRole => ({ role_id, name: role_id, label: null, description: null, source: "admin", is_system: false, region_scope: "granted", permissions, members: 0, ...extra });
const roles = [
  role("watchstander", ["a", "b"], { is_system: true, source: "module" }),
  role("customer_admin", ["a", "b", "c"], { is_system: true, source: "module", region_scope: "all" }),
  role("super", ["*"], { is_system: true, source: "module", region_scope: "all" }),
  role("scanner", ["b", "d"]),
];

test("a personal role id is short, lower-case and recognisable", () => {
  const id = personalRoleId("ABCDEF0123456789ABCDEF0123456789");
  assert.equal(id, "p_abcdef012345");
  assert.ok(isPersonalRole(id) && !isPersonalRole("scanner"));
});

test("an all-access role counts every permission of the catalogue", () => {
  assert.deepEqual([...rolePermissions(roles, ["super"], ["a", "b", "z"])].sort(), ["a", "b", "z"]);
});

test("a chosen set equal to what the roles give needs no personal role", () => {
  assert.ok(sameSet(rolePermissions(roles, ["watchstander", "scanner"], []), new Set(["a", "b", "d"])));
  assert.ok(!sameSet(new Set(["a"]), new Set(["a", "b"])));
});

test("the personal role carries only what shared profiles do not give, and keeps all-place visibility", () => {
  const plan = planPersonalAccess(roles, ["customer_admin", "scanner"], new Set(["a", "b", "d", "x"]));
  assert.deepEqual(plan.sharedIds, ["scanner"]);
  assert.deepEqual(plan.personalPermissions, ["a", "x"]);
  assert.equal(plan.scope, "all");
});

test("a person limited to assigned places stays limited", () => {
  assert.equal(planPersonalAccess(roles, ["watchstander"], new Set(["a"])).scope, "granted");
});
