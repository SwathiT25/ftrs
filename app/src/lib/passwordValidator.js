/** Platform password contract: 8–128 characters, non-blank, no class rules. */
export const PASSWORD_MIN_LENGTH = 8
export const PASSWORD_MAX_LENGTH = 128
const passwordLength = password => Array.from(password).length
export const PASSWORD_RULES = [
  { id: 'len', label: '8–128 characters', test: p => passwordLength(p) >= PASSWORD_MIN_LENGTH && passwordLength(p) <= PASSWORD_MAX_LENGTH },
]

export function validatePassword(password) {
  const value = typeof password === 'string' ? password : ''
  const errors = []
  if (!value.trim()) errors.push('Password is required.')
  else if (passwordLength(value) < PASSWORD_MIN_LENGTH || passwordLength(value) > PASSWORD_MAX_LENGTH) {
    errors.push('Password must be 8–128 characters.')
  }
  return { valid: errors.length === 0, errors }
}

export function getPasswordError(password) {
  return validatePassword(password).errors[0] || null
}
