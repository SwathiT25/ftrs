/**
 * passwordValidator.js
 * Centralised strong-password validation enforced on every auth form.
 *
 * Rules (matching backend):
 *   - Min 8 characters, max 16 characters
 *   - At least 1 uppercase letter (A–Z)
 *   - At least 1 lowercase letter (a–z)
 *   - At least 1 digit (0–9)
 *   - At least 1 special character (!@#$%^&*()_+-=[]{}|;':",.<>?/)
 */

export const PASSWORD_RULES = [
  { id: 'len',     label: '8–16 characters',          test: (p) => p.length >= 8 && p.length <= 16 },
  { id: 'upper',   label: 'At least 1 uppercase (A–Z)', test: (p) => /[A-Z]/.test(p) },
  { id: 'lower',   label: 'At least 1 lowercase (a–z)', test: (p) => /[a-z]/.test(p) },
  { id: 'digit',   label: 'At least 1 number (0–9)',    test: (p) => /[0-9]/.test(p) },
  { id: 'special', label: 'At least 1 special char',    test: (p) => /[!@#$%^&*()\-_=+[\]{}|;':",.<>?/\\]/.test(p) },
];

/**
 * Validate a password against all rules.
 * @param {string} password
 * @returns {{ valid: boolean, errors: string[] }}
 */
export function validatePassword(password) {
  if (!password) return { valid: false, errors: ['Password is required.'] };
  const errors = PASSWORD_RULES
    .filter((r) => !r.test(password))
    .map((r) => r.label);
  return { valid: errors.length === 0, errors };
}

/**
 * Returns a short human-readable error string, or null if valid.
 * Convenience wrapper for forms that only need one error message.
 * @param {string} password
 * @returns {string|null}
 */
export function getPasswordError(password) {
  const { valid, errors } = validatePassword(password);
  if (valid) return null;
  if (!password || password.length === 0) return 'Password is required.';
  // Build a clear message
  const failed = PASSWORD_RULES.filter((r) => !r.test(password));
  if (failed.some((r) => r.id === 'len')) {
    if (password.length < 8) return 'Password must be at least 8 characters.';
    if (password.length > 16) return 'Password must not exceed 16 characters.';
  }
  return `Password must include: ${failed.map((r) => r.label).join(', ')}.`;
}
