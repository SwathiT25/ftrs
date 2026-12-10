import { MAX_PASSWORD } from "../../access/password-rules";

export { MAX_PASSWORD, missingPasswordClasses, passwordProblem, passwordRuleText, PASSWORD_RULE_WORDS } from "../../access/password-rules";

/** A readable temporary password (no look-alike characters) from the browser's secure random source, at least `minLength` long,
 *  always with an uppercase letter, a lowercase letter, a number and a symbol. */
export function makePassword(minLength = 12): string {
  const lower = "abcdefghijkmnpqrstuvwxyz", upper = "ABCDEFGHJKLMNPQRSTUVWXYZ", digits = "23456789";
  const alphabet = lower + upper + digits;
  const total = Math.min(MAX_PASSWORD, Math.max(16, minLength + 4));
  const bytes = crypto.getRandomValues(new Uint8Array(total + 3));
  const chars = Array.from(bytes.slice(0, total), (b) => alphabet[b % alphabet.length]);
  // Guarantee each kind in a random position (the dashes are the symbols, the last character is a digit).
  chars[bytes[total] % (total - 1)] = upper[bytes[total + 1] % upper.length];
  chars[(bytes[total] + 7) % (total - 1)] = lower[bytes[total + 2] % lower.length];
  const groups: string[] = [];
  for (let i = 0; i < chars.length; i += 5) groups.push(chars.slice(i, i + 5).join(""));
  return `${groups.join("-")}9`.slice(0, MAX_PASSWORD);
}
