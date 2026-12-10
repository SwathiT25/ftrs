import assert from "node:assert/strict";
import test from "node:test";
import { friendlyDevice, initials } from "./device";

test("browsers read as a short name", () => {
  assert.equal(friendlyDevice("Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0 Safari/537.36"), "Chrome on Linux");
  assert.equal(friendlyDevice("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 Chrome/120 Safari/537.36 Edg/120"), "Edge on Windows");
  assert.equal(friendlyDevice("curl/8.5.0"), "Command line (curl)");
  assert.equal(friendlyDevice(null), "Unknown device");
});
test("initials", () => {
  assert.equal(initials("Kavin R", "admin"), "KR");
  assert.equal(initials("", "admin"), "AD");
});
