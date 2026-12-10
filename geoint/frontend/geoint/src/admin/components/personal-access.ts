import type { AdminRole } from "../../access/types";

/** A person's own capability choice is stored as a custom role named p_<first 12 characters of the person's id>. */
export const PERSONAL_PREFIX = "p_";
export const isPersonalRole = (roleId: string): boolean => roleId.startsWith(PERSONAL_PREFIX);
export const personalRoleId = (userId: string): string => PERSONAL_PREFIX + userId.toLowerCase().replace(/[^a-z0-9]/g, "").slice(0, 12);

const unionOf = (roles: readonly AdminRole[], ids: readonly string[], all: readonly string[]): Set<string> => {
  const picked = new Set(ids);
  const out = new Set<string>();
  for (const role of roles) {
    if (!picked.has(role.role_id)) continue;
    for (const p of role.permissions) {
      if (p === "*") all.forEach((a) => out.add(a));
      else out.add(p);
    }
  }
  return out;
};

/** What the chosen roles give together (the "*" of an all-access role means every permission in `catalog`). */
export const rolePermissions = (roles: readonly AdminRole[], ids: readonly string[], catalog: readonly string[]): Set<string> => unionOf(roles, ids, catalog);

export const sameSet = (a: ReadonlySet<string>, b: ReadonlySet<string>): boolean => a.size === b.size && [...a].every((x) => b.has(x));

export interface PersonalPlan {
  /** Shared custom profiles kept as they are. */
  sharedIds: string[];
  /** The capabilities the personal role must carry (what is not already given by a shared profile). */
  personalPermissions: string[];
  /** Whether the person sees every place (kept from the access level they had) or only the places given to them. */
  scope: "granted" | "all";
}

/**
 * The person is to be able to do exactly `desired`. The standard access level is replaced by a personal role that carries the capabilities
 * no shared custom profile already gives; the place visibility of the old level is kept.
 */
export function planPersonalAccess(roles: readonly AdminRole[], currentIds: readonly string[], desired: ReadonlySet<string>): PersonalPlan {
  const byId = new Map(roles.map((r) => [r.role_id, r]));
  const sharedIds = currentIds.filter((id) => { const r = byId.get(id); return r && !r.is_system && !isPersonalRole(id); });
  const sharedPerms = new Set(roles.filter((r) => sharedIds.includes(r.role_id)).flatMap((r) => r.permissions));
  const personalPermissions = [...desired].filter((p) => !sharedPerms.has(p)).sort();
  const scope = currentIds.some((id) => byId.get(id)?.region_scope === "all") ? "all" : "granted";
  return { sharedIds, personalPermissions, scope };
}
