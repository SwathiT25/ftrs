import assert from "node:assert/strict";
import test from "node:test";
import { hasCustomerWorkspaceAccess } from "./entry";

test("a user with access to a customer Places page can open the sidecar without admin powers", () => {
  const can = (permission: string) => permission === "geoint.imagery.view";
  const customerPages = [{
    id: "locations", section: "places", label: "Places", group: "Places",
    permission: "geoint.imagery.view", component: () => null,
  }];

  assert.equal(hasCustomerWorkspaceAccess(can, customerPages), true);
  assert.equal(hasCustomerWorkspaceAccess(can), false);
});
