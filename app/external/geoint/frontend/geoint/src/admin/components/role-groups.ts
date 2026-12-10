/** Standard roles are grouped by the module they belong to: a person gets at most one role per module (satellite imagery, GIS, OSM, night light), or an administrator level that covers all of them. */

export interface RoleGroup {
  id: "imagery" | "gis" | "osm" | "nightlight" | "admin";
  label: string;
  roleIds: string[];
  /** The "no access" choice's wording. */
  none: string;
  /** Shown but not selectable: the module is not part of this workspace yet. */
  locked?: boolean;
  lockedNote?: string;
}

export const ROLE_GROUPS: RoleGroup[] = [
  { id: "imagery", label: "Satellite imagery (medium resolution)", roleIds: ["watchstander"], none: "No satellite-imagery access" },
  { id: "gis", label: "GIS", roleIds: ["gis_user"], none: "No GIS workstation access" },
  { id: "osm", label: "OSM monitor", roleIds: ["osm_analyst"], none: "No OSM monitor access" },
  { id: "nightlight", label: "Night light", roleIds: ["nightlight_viewer", "nightlight_manager"], none: "No night-light access" },
  { id: "admin", label: "Administration", roleIds: ["customer_admin", "platform_admin"], none: "Not an administrator" },
];

/** The groups to offer in a workspace. The default (satellite imagery) workspace lists everything but shows night light locked; another workspace lists only its own module and administration. */
export function groupsFor(workspace: string, defaultWorkspace: string): RoleGroup[] {
  if (workspace === defaultWorkspace) return ROLE_GROUPS.map((g) => (g.id === "nightlight" ? { ...g, locked: true, lockedNote: "Night light is a separate workspace. Switch to it (top bar) to give night-light roles." } : g));
  return ROLE_GROUPS.filter((g) => g.id === workspace || g.id === "admin");
}

export const groupOf = (roleId: string): RoleGroup["id"] | null => ROLE_GROUPS.find((g) => g.roleIds.includes(roleId))?.id ?? null;

/** Pick (or clear, with an empty roleId) the role of one group. One per group; an administrator level replaces the module roles (it already includes them), and a module role replaces an administrator level. */
export function selectInGroup(current: readonly string[], group: RoleGroup, roleId: string): string[] {
  const admin = ROLE_GROUPS.find((g) => g.id === "admin")!;
  let next = current.filter((id) => !group.roleIds.includes(id));
  if (roleId && group.id === "admin") next = next.filter((id) => groupOf(id) === null);          // keep only custom profiles
  if (roleId && group.id !== "admin") next = next.filter((id) => !admin.roleIds.includes(id));
  return roleId ? [...new Set([...next, roleId])] : next;
}

/** The role chosen in a group (or ""). */
export const chosenIn = (current: readonly string[], group: RoleGroup): string => group.roleIds.find((id) => current.includes(id)) ?? "";

/** The role a new person starts with: the plain User in the default workspace, the module's viewer in another (a night-light person is not a satellite-imagery User). */
export const starterRoleFor = (workspace: string, defaultWorkspace: string): string => (workspace === defaultWorkspace ? "watchstander" : `${workspace}_viewer`);

/** A role that already includes another of its module: ticking the manager ticks the viewer too, and the viewer cannot be unticked while the manager is. */
export const INCLUDES: Record<string, string[]> = { nightlight_manager: ["nightlight_viewer"] };

/** Tick or untick one role of a module (the module roles are tick boxes; the administrator levels are a choice, see selectInGroup). */
export function toggleRoleInGroup(current: readonly string[], group: RoleGroup, roleId: string, on: boolean): string[] {
  const admin = ROLE_GROUPS.find((g) => g.id === "admin")!;
  const withoutAdmin = current.filter((id) => !admin.roleIds.includes(id));          // a module role replaces an administrator level (which already covers every module)
  if (on) return [...new Set([...withoutAdmin, roleId, ...(INCLUDES[roleId] ?? [])])];
  const needed = new Set(withoutAdmin.filter((id) => id !== roleId).flatMap((id) => INCLUDES[id] ?? []));
  return needed.has(roleId) ? [...current] : current.filter((id) => id !== roleId);
}

/** Whether a role is ticked only because a higher one includes it (its box is shown ticked and cannot be changed). */
export const isIncluded = (current: readonly string[], roleId: string): boolean => current.some((id) => id !== roleId && (INCLUDES[id] ?? []).includes(roleId));
