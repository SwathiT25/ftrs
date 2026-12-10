import type { AdminRole } from "../../access/types";

/** Replace a person's single standard access level while preserving custom profiles. */
export function selectStandardRole(current: readonly string[], roleId: string, roles: readonly AdminRole[]): string[] {
  const custom = current.filter((id) => !roles.some((role) => role.role_id === id && role.is_system));
  return roleId ? [...new Set([...custom, roleId])] : custom;
}

/** Effective capabilities are additive across the selected access profiles. */
export function permissionsForSelectedRoles(roles: readonly AdminRole[], selectedIds: readonly string[]): string[] {
  const selected = new Set(selectedIds);
  return [...new Set(roles.filter((role) => selected.has(role.role_id)).flatMap((role) => role.permissions))];
}
