import assert from "node:assert/strict";
import test from "node:test";
import { makePassword, missingPasswordClasses, passwordProblem } from "./invite-password";

test("a password shorter than the server's rule is refused at once, with the numbers", () => {
  assert.match(passwordProblem("Ab1!efg", 12) ?? "", /7 of at least 12/);
  assert.equal(passwordProblem("Abcdef1!ghij", 12), null);
  assert.match(passwordProblem("A1!" + "a".repeat(130), 12) ?? "", /at most 128/);
});

test("it says which kind of character is missing", () => {
  assert.deepEqual(missingPasswordClasses("abcdefghijkl"), ["an uppercase letter", "a number", "a symbol such as ! ? - _ @ #"]);
  assert.match(passwordProblem("abcdefghijkl", 10) ?? "", /^Add an uppercase letter, a number and a symbol/);
  assert.match(passwordProblem("ABCDEFGHIJKL1!", 10) ?? "", /a lowercase letter/);
  assert.match(passwordProblem("Abcdefghijkl!", 10) ?? "", /^Add a number\./);
  assert.match(passwordProblem("Abcdefghijkl1", 10) ?? "", /a symbol/);
  assert.deepEqual(missingPasswordClasses("Tr1cky-Horse-Staple-7!"), []);
});

test("a generated password always meets the rule, whatever the minimum is", () => {
  for (const min of [8, 10, 12, 16, 40, 128]) {
    for (let i = 0; i < 50; i++) assert.equal(passwordProblem(makePassword(min), min), null, `min ${min}`);
  }
});
