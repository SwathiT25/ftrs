import assert from "node:assert/strict";
import { test } from "node:test";
import { ROLE_GROUPS, chosenIn, groupOf, groupsFor, isIncluded, selectInGroup, starterRoleFor, toggleRoleInGroup } from "./role-groups";

const g = (id: string) => ROLE_GROUPS.find((x) => x.id === id)!;

test("the imagery workspace lists every module with night light locked, another workspace only its own module and administration", () => {
  const img = groupsFor("imagery", "imagery");
  assert.deepEqual(img.map((x) => x.id), ["imagery", "gis", "osm", "nightlight", "admin"]);
  assert.equal(img.find((x) => x.id === "nightlight")?.locked, true);
  assert.equal(img.filter((x) => x.locked).length, 1);
  const night = groupsFor("nightlight", "imagery");
  assert.deepEqual(night.map((x) => x.id), ["nightlight", "admin"]);
  assert.equal(night[0].locked, undefined);
});
test("a role belongs to one module", () => {
  assert.equal(groupOf("nightlight_manager"), "nightlight"); assert.equal(groupOf("watchstander"), "imagery"); assert.equal(groupOf("my_custom"), null);
});
test("one role per module, and picking in one module leaves the others alone", () => {
  let v = selectInGroup([], g("imagery"), "watchstander");
  v = selectInGroup(v, g("nightlight"), "nightlight_viewer");
  v = selectInGroup(v, g("nightlight"), "nightlight_manager");
  assert.deepEqual([...v].sort(), ["nightlight_manager", "watchstander"]);
  assert.equal(chosenIn(v, g("nightlight")), "nightlight_manager");
  assert.deepEqual(selectInGroup(v, g("nightlight"), ""), ["watchstander"]);
});
test("an administrator level replaces the module roles and keeps custom profiles; a module role replaces it", () => {
  const withCustom = ["watchstander", "nightlight_viewer", "my_custom"];
  const admin = selectInGroup(withCustom, g("admin"), "customer_admin");
  assert.deepEqual([...admin].sort(), ["customer_admin", "my_custom"]);
  assert.deepEqual([...selectInGroup(admin, g("imagery"), "watchstander")].sort(), ["my_custom", "watchstander"]);
  assert.deepEqual(selectInGroup(admin, g("admin"), "platform_admin").sort(), ["my_custom", "platform_admin"]);
});

test("module roles are tick boxes: the manager brings the viewer, which then cannot be unticked", () => {
  const nl = g("nightlight");
  let v = toggleRoleInGroup([], nl, "nightlight_manager", true);
  assert.deepEqual([...v].sort(), ["nightlight_manager", "nightlight_viewer"]);
  assert.equal(isIncluded(v, "nightlight_viewer"), true);
  assert.deepEqual([...toggleRoleInGroup(v, nl, "nightlight_viewer", false)].sort(), ["nightlight_manager", "nightlight_viewer"]);
  v = toggleRoleInGroup(v, nl, "nightlight_manager", false);
  assert.deepEqual(v, ["nightlight_viewer"]);
  assert.deepEqual(toggleRoleInGroup(v, nl, "nightlight_viewer", false), []);
});
test("ticking a module role replaces an administrator level; the starter role follows the workspace", () => {
  assert.deepEqual([...toggleRoleInGroup(["customer_admin", "my_custom"], g("imagery"), "watchstander", true)].sort(), ["my_custom", "watchstander"]);
  assert.equal(starterRoleFor("imagery", "imagery"), "watchstander"); assert.equal(starterRoleFor("nightlight", "imagery"), "nightlight_viewer");
});
