import assert from "node:assert/strict";
import { test } from "node:test";
import { PLATFORM_TEXT, READ_ONLY_TEXT, candidateItems, sameSelection, scopeAccess, scopeBody, scopeChanged, scopeNote, scopeSavedText, selectionOf } from "./admin-scope";

test("who sees the section and who can change it", () => {
  assert.deepEqual(scopeAccess({ targetRoles: ["customer_admin"], regionScope: "all", viewerRoles: ["platform_admin"] }), { kind: "editable", text: "" });
  assert.deepEqual(scopeAccess({ targetRoles: ["customer_admin"], regionScope: "all", viewerRoles: ["customer_admin"] }), { kind: "readonly", text: READ_ONLY_TEXT });
  assert.equal(READ_ONLY_TEXT, "Only a platform administrator can change this.");
  assert.deepEqual(scopeAccess({ targetRoles: ["platform_admin"], regionScope: "all", viewerRoles: ["platform_admin"] }), { kind: "platform", text: PLATFORM_TEXT });
  assert.equal(scopeAccess({ targetRoles: ["platform_admin"], regionScope: "all", viewerRoles: ["customer_admin"] }).kind, "platform");    // plain text for everyone
  assert.equal(scopeAccess({ targetRoles: ["watchstander"], regionScope: "granted", viewerRoles: ["platform_admin"] }).kind, "hidden");          // limited by sectors, not by this
  assert.equal(scopeAccess({ targetRoles: [], regionScope: "granted", viewerRoles: [] }).kind, "hidden");
});

test("the users to choose from: not the administrator, not a deleted user, no duplicates, sorted, e-mail as the hint", () => {
  const users = [
    { user_id: "me", email: "me@x.org", full_name: "Me" },
    { user_id: "b", email: "bob@x.org", full_name: "Bob" },
    { user_id: "a", email: "ann@x.org", full_name: "ann" },
    { user_id: "c", email: "carol@x.org", full_name: "" },
    { user_id: "d", email: "dead@x.org", full_name: "Dead", status: "deleted" },
    { user_id: "b", email: "bob@x.org", full_name: "Bob" },
  ];
  assert.deepEqual(candidateItems(users, "me"), [
    { id: "a", label: "ann", hint: "ann@x.org" },
    { id: "b", label: "Bob", hint: "bob@x.org" },
    { id: "c", label: "carol@x.org", hint: undefined },
  ]);
  const extra = [{ user_id: "z", email: "zed@x.org", full_name: "Zed" }, { user_id: "b", email: "bob@x.org", full_name: "Bob" }, { user_id: "me", email: "me@x.org" }];
  assert.deepEqual(candidateItems([], "me", extra).map((i) => i.id), ["b", "z"]);        // assigned users stay in the list even when the list itself was cut short
});

test("the body: users only for 'managed', never the administrator themself", () => {
  assert.deepEqual(scopeBody("all", new Set(["a", "b"]), "me"), { mode: "all", managed_users: [] });
  assert.deepEqual(scopeBody("managed", new Set(["a", "me", "b"]), "me"), { mode: "managed", managed_users: ["a", "b"] });
  assert.deepEqual(scopeBody("managed", new Set(), "me"), { mode: "managed", managed_users: [] });
});

test("what changed: the mode, or for 'managed' the chosen users", () => {
  const stored = { mode: "managed" as const, managed_users: [{ user_id: "a" }, { user_id: "b" }] };
  assert.equal(scopeChanged(stored, "managed", new Set(["b", "a"])), false);
  assert.equal(scopeChanged(stored, "managed", new Set(["a"])), true);
  assert.equal(scopeChanged(stored, "all", new Set(["a", "b"])), true);
  assert.equal(scopeChanged({ mode: "all", managed_users: [] }, "all", new Set(["x"])), false);   // users picked while 'all' is chosen do not count
  assert.equal(sameSelection(new Set(["a"]), new Set(["a"])), true);
  assert.deepEqual([...selectionOf(stored)], ["a", "b"]);
});

test("the words: the note while editing and the sentence after saving, with the number of assigned users", () => {
  assert.equal(scopeNote("all", 3), "");
  assert.equal(scopeNote("managed", 0), "No users are assigned yet: this administrator will see only their own places.");
  assert.equal(scopeNote("managed", 1), "This administrator will see their own places and those of 1 assigned user.");
  assert.equal(scopeNote("managed", 4), "This administrator will see their own places and those of 4 assigned users.");
  assert.equal(scopeSavedText({ mode: "all", managed_users: [] }), "Saved. This administrator sees every place.");
  assert.equal(scopeSavedText({ mode: "managed", managed_users: [{}, {}] }), "Saved. This administrator sees only themself and 2 assigned users.");
  assert.equal(scopeSavedText({ mode: "managed", managed_users: [{}] }), "Saved. This administrator sees only themself and 1 assigned user.");
});
