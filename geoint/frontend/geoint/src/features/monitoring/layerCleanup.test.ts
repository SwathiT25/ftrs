import assert from "node:assert/strict";
import { test } from "node:test";
import { cleanupMessage } from "./layerCleanup";

test("the question counts the layers and says the history keeps the earlier comparisons", () => {
  assert.match(cleanupMessage(1), /^1 layer is on the map/);
  assert.match(cleanupMessage(7), /^7 layers are on the map/);
  assert.match(cleanupMessage(3), /Processing history/);
});
