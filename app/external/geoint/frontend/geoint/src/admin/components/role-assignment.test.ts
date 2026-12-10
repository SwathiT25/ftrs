import assert from "node:assert/strict";
import test from "node:test";
import type { AdminRole } from "../../access/types";
import { permissionsForSelectedRoles, selectStandardRole } from "./role-assignment";

const role = (role_id: string, is_system: boolean, permissions: string[]): AdminRole => ({
  role_id,
  name: role_id,
  label: role_id,
  description: null,
  source: is_system ? "module" : "admin",
  is_system,
  region_scope: "granted",
  permissions,
  members: 0,
});

const roles = [
  role("watchstander", true, ["imagery.view", "locations.create"]),
  role("customer_admin", true, ["*"]),
  role("scanner", false, ["scan.run", "imagery.view"]),
];

test("changing standard access level preserves selected custom profiles", () => {
  assert.deepEqual(selectStandardRole(["watchstander", "scanner"], "customer_admin", roles), ["scanner", "customer_admin"]);
});

test("clearing the standard level preserves custom profiles", () => {
  assert.deepEqual(selectStandardRole(["watchstander", "scanner"], "", roles), ["scanner"]);
});

test("selected role capabilities combine without duplicate permissions", () => {
  assert.deepEqual(permissionsForSelectedRoles(roles, ["watchstander", "scanner"]), ["imagery.view", "locations.create", "scan.run"]);
});
