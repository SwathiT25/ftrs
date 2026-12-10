import assert from "node:assert/strict";
import test from "node:test";
import { parseBulkUsers } from "./bulk-users";

test("usernames, e-mails and names are read one per line", () => {
  const r = parseBulkUsers("asha.k, Asha Kumar\n\nRahul@Example.com\nvikram_s;Vikram S\n");
  assert.deepEqual(r.map((l) => [l.login, l.name, l.problem]), [["asha.k", "Asha Kumar", undefined], ["rahul@example.com", "", undefined], ["vikram_s", "Vikram S", undefined]]);
});

test("bad and repeated lines are flagged with their line number", () => {
  const r = parseBulkUsers("ok_user\nab\nok_user");
  assert.equal(r[1].problem?.includes("not a valid"), true);
  assert.equal(r[2].problem, "ok_user is listed twice");
  assert.equal(r[2].n, 3);
});
