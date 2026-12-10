/** The rule for a NEW password, the same one the server enforces (access/service.py): a minimum length (the site sets it), at most 128
 *  characters, and an uppercase letter, a lowercase letter, a number and a symbol. Forms use it to say what is wrong while the person types. */
export const MAX_PASSWORD = 128;
export const PASSWORD_RULE_WORDS = "an uppercase letter, a lowercase letter, a number and a symbol";

/** What a password still lacks, in plain words (empty when it has everything). */
export function missingPasswordClasses(password: string): string[] {
  const out: string[] = [];
  if (!/\p{Lu}/u.test(password)) out.push("an uppercase letter");
  if (!/\p{Ll}/u.test(password)) out.push("a lowercase letter");
  if (!/\p{Nd}/u.test(password)) out.push("a number");
  if (!Array.from(password).some((c) => !/[\p{L}\p{N}\s]/u.test(c))) out.push("a symbol such as ! ? - _ @ #");
  return out;
}

const joinWords = (items: string[]): string => (items.length === 1 ? items[0] : `${items.slice(0, -1).join(", ")} and ${items[items.length - 1]}`);

/** What is wrong with a password, in plain words, or null when it is acceptable. */
export function passwordProblem(password: string, minLength: number): string | null {
  if (password.length < minLength) return `Too short: ${password.length} of at least ${minLength} characters.`;
  if (password.length > MAX_PASSWORD) return `Too long: at most ${MAX_PASSWORD} characters.`;
  const missing = missingPasswordClasses(password);
  if (missing.length) return `Add ${joinWords(missing)}.`;
  return null;
}

/** The one-line rule shown under a password box. */
export const passwordRuleText = (minLength: number): string => `At least ${minLength} characters, with ${PASSWORD_RULE_WORDS}.`;
