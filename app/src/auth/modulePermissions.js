/**
 * Preserve the legacy "no permission rows means unrestricted" behavior while
 * treating an explicitly returned empty or malformed module list as deny-all.
 */
export function isModuleAllowed(user, moduleKey) {
  if (!user) return false
  if (user.role === 'admin') return true
  if (!Object.prototype.hasOwnProperty.call(user, 'allowed_modules')) return true
  if (!Array.isArray(user.allowed_modules)) return false
  if (user.allowed_modules.some(key => typeof key !== 'string')) return false
  return user.allowed_modules.includes(moduleKey)
}
