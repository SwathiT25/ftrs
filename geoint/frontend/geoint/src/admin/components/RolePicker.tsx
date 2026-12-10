import { useMemo, useState } from "react";
import { Button } from "@geoint/ui";
import type { AdminRole, PermissionInfo } from "../../access/types";
import { plainPermission } from "../plain";
import { Checkbox, RadioPicker } from "../ui";
import { PermissionPicker } from "./PermissionPicker";
import { isPersonalRole, rolePermissions, sameSet } from "./personal-access";
import { permissionsForSelectedRoles } from "./role-assignment";
import { chosenIn, groupsFor, isIncluded, selectInGroup, toggleRoleInGroup } from "./role-groups";
import { useActiveWorkspace } from "../../modules/workspace";
import { DEFAULT_WORKSPACE } from "../../lib/workspace-mode";
import { Lock } from "lucide-react";

/** Lets the administrator tick exactly what this one person may do, whatever the roles say. `override` is null while the roles decide. */
export interface PersonCapabilities {
  catalog: PermissionInfo[];
  override: Set<string> | null;
  onOverride: (next: Set<string> | null) => void;
}

const SYSTEM_ROLE_ORDER = ["watchstander", "gis_user", "osm_analyst", "nightlight_viewer", "nightlight_manager", "regional_operator", "customer_admin", "platform_admin"];

function ordered(roles: AdminRole[]): AdminRole[] {
  return [...roles].sort((a, b) => {
    const ai = SYSTEM_ROLE_ORDER.indexOf(a.role_id);
    const bi = SYSTEM_ROLE_ORDER.indexOf(b.role_id);
    if (ai >= 0 || bi >= 0) return (ai < 0 ? SYSTEM_ROLE_ORDER.length : ai) - (bi < 0 ? SYSTEM_ROLE_ORDER.length : bi);
    return (a.label ?? a.name).localeCompare(b.label ?? b.name);
  });
}

/** Choose one standard access level plus any custom profiles, then review the combined capabilities. */
export function RolePicker({
  roles,
  label = "Access roles",
  value,
  onChange,
  maxHeightClass,
  disabled,
  capabilities,
}: {
  capabilities?: PersonCapabilities;
  roles: AdminRole[];
  label?: string;
  value: string[];
  onChange: (ids: string[]) => void;
  maxHeightClass?: string;
  disabled?: boolean;
}) {
  const selected = useMemo(() => new Set(value), [value]);
  const systemRoles = useMemo(() => ordered(roles.filter((role) => role.is_system)), [roles]);
  const customRoles = useMemo(() => ordered(roles.filter((role) => !role.is_system && !isPersonalRole(role.role_id))), [roles]);
  const hasPersonal = value.some(isPersonalRole);
  const catalogIds = useMemo(() => (capabilities?.catalog ?? []).map((p) => p.permission_id), [capabilities?.catalog]);
  const workspace = useActiveWorkspace().id;
  const groups = useMemo(() => groupsFor(workspace, DEFAULT_WORKSPACE), [workspace]);
  const firstOpen = groups.find((g) => !g.locked)?.id ?? groups[0]?.id ?? "imagery";
  const [moduleId, setModuleId] = useState<string>(workspace === DEFAULT_WORKSPACE ? "imagery" : firstOpen);
  const group = groups.find((g) => g.id === moduleId) ?? groups[0];
  const roleById = useMemo(() => new Map(roles.map((r) => [r.role_id, r])), [roles]);
  const chosenRoles = value.filter((id) => roleById.get(id)?.is_system && groups.some((g) => g.roleIds.includes(id)));
  const permissions = useMemo(() => {
    return permissionsForSelectedRoles(roles, value).sort((a, b) => plainPermission(a).name.localeCompare(plainPermission(b).name));
  }, [roles, value]);

  // Picking another access level or profile starts again from what the roles give; a personal capability choice is dropped.
  const change = (ids: string[]) => { capabilities?.onOverride(null); onChange(ids); };
  const selectInModule = (roleId: string) => { if (group && !group.locked) change(selectInGroup(value.filter((id) => !isPersonalRole(id)), group, roleId)); };
  const tick = (roleId: string, on: boolean) => { if (group && !group.locked) change(toggleRoleInGroup(value.filter((id) => !isPersonalRole(id)), group, roleId, on)); };
  const toggleCustomRole = (roleId: string, checked: boolean) => {
    if (checked) change([...new Set([...value, roleId])]);
    else change(value.filter((id) => id !== roleId));
  };
  const fromRoles = useMemo(() => (capabilities ? rolePermissions(roles, value, catalogIds) : new Set<string>()), [capabilities, roles, value, catalogIds]);
  const chosen = capabilities?.override ?? fromRoles;
  const pickCapabilities = (next: Set<string>) => capabilities?.onOverride(sameSet(next, fromRoles) ? null : next);

  const moduleItems = group ? [
    { id: "", label: group.none },
    ...group.roleIds.map((rid) => roleById.get(rid)).filter((r): r is AdminRole => !!r).map((role) => ({
      id: role.role_id, label: role.label ?? role.name, disabled: !!group.locked || (role.assignable === false && !selected.has(role.role_id)),
    })),
  ] : [];

  return (
    <div className="space-y-2">
      <div className="text-sm font-medium">{label} <span className="font-normal text-muted-foreground">({selected.size} selected)</span></div>
      <p className="text-xs text-muted-foreground">Pick a module, then that module's role: one role per module. An administrator level covers every module. Custom profiles (User Management → Roles) add specific capabilities.</p>
      <label className="block text-xs font-medium">Module
        <select aria-label="Module" value={group?.id ?? ""} onChange={(e) => setModuleId(e.target.value)} disabled={disabled} className="mt-1 h-9 w-full rounded-md border border-input bg-background px-2 text-sm">
          {groups.map((g) => <option key={g.id} value={g.id}>{g.label}{g.locked ? " (locked)" : ""}{chosenIn(value, g) ? ` · ${roleById.get(chosenIn(value, g))?.label ?? chosenIn(value, g)}` : ""}</option>)}
        </select>
      </label>
      {group?.locked && <p className="flex items-center gap-1.5 rounded-md border border-dashed p-2 text-xs text-muted-foreground" role="note"><Lock className="h-3.5 w-3.5 shrink-0" aria-hidden="true" />{group.lockedNote}</p>}
      {group && group.id === "admin" && <RadioPicker label="Administrator level" items={moduleItems} value={chosenIn(value, group)} onChange={selectInModule} maxHeightClass={maxHeightClass ?? "max-h-56"} disabled={disabled || group.locked} />}
      {group && group.id !== "admin" && (
        <fieldset disabled={disabled || group.locked} className="space-y-0.5 rounded-md border border-border p-2">
          <legend className="px-1 text-xs font-medium text-muted-foreground">{group.label}</legend>
          {group.roleIds.map((rid) => roleById.get(rid)).filter((r): r is AdminRole => !!r).map((role) => (
            <Checkbox key={role.role_id} checked={selected.has(role.role_id) || isIncluded(value, role.role_id)} disabled={isIncluded(value, role.role_id) || (role.assignable === false && !selected.has(role.role_id))}
              onChange={(on) => tick(role.role_id, on)} label={<span className="font-medium" title={role.description ?? undefined}>{role.label ?? role.name}</span>} />))}
        </fieldset>)}
      {chosenRoles.length > 0 && <p className="text-xs text-muted-foreground">Roles: {chosenRoles.map((id) => roleById.get(id)?.label ?? id).join(" · ")}</p>}
      {customRoles.length > 0 && (
        <fieldset disabled={disabled} className="space-y-1">
          <legend className="text-sm font-medium">Additional capabilities</legend>
          <div className={`overflow-auto rounded-md border border-border p-2 ${maxHeightClass ?? "max-h-56"}`}>
            {customRoles.map((role) => (
              <Checkbox
                key={role.role_id}
                checked={selected.has(role.role_id)}
                disabled={role.assignable === false && !selected.has(role.role_id)}
                onChange={(checked) => toggleCustomRole(role.role_id, checked)}
                label={<span className="font-medium">{role.label ?? role.name}</span>}
                hint={<>{role.description ?? "No description."}{role.assignable === false && <span className="ms-1">You cannot grant this profile.</span>}</>}
              />
            ))}
          </div>
        </fieldset>
      )}
      {roles.length === 0 && <p className="rounded-md border p-3 text-sm text-muted-foreground">No roles are available.</p>}
      {selected.size > 0 && (
        <details className="rounded-md border border-border bg-muted/20 px-3 py-2 text-sm">
          <summary className="cursor-pointer font-medium">What this person may do · {capabilities ? `${chosen.size} capabilities` : permissions.includes("*") ? "all permissions" : `${permissions.length} capabilities`}{capabilities?.override ? " · changed for this person" : hasPersonal ? " · chosen for this person" : ""}</summary>
          {capabilities ? (
            <div className="mt-2 space-y-2">
              <p className="text-xs text-muted-foreground">Tick or untick any capability. The change applies to this person only; the roles above stay as they are for everyone else.</p>
              <PermissionPicker permissions={capabilities.catalog} selected={chosen} onChange={pickCapabilities} disabled={disabled} label="This person may" />
              {capabilities.override && <Button type="button" size="sm" variant="outline" onClick={() => capabilities.onOverride(null)}>Go back to what the roles give</Button>}
            </div>
          ) : permissions.includes("*") ? (
            <p className="mt-2 text-sm text-muted-foreground">This access level grants all available permissions.</p>
          ) : (
            <ul className="mt-2 space-y-1">
              {permissions.map((id) => {
                const permission = plainPermission(id);
                return <li key={id}><span className="font-medium">{permission.name}</span>{permission.help && <span className="block text-xs text-muted-foreground">{permission.help}</span>}</li>;
              })}
            </ul>
          )}
        </details>
      )}
    </div>
  );
}
