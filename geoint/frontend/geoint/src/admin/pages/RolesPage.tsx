import { useMemo, useState } from "react";
import {
  Button,
  Dialog,
  DialogContent,
  DialogDescription,
  DialogHeader,
  DialogTitle,
  Input,
  Select,
  Table,
  TableBody,
  TableCell,
  TableHead,
  TableHeader,
  TableRow,
  Textarea,
  Tooltip,
  TooltipContent,
  TooltipTrigger,
} from "@geoint/ui";
import { Eye, Lock, Pencil, Plus, RotateCcw, Trash2 } from "lucide-react";
import { plainCategory, plainPermission } from "../plain";
import { accessApi } from "../../access/client";
import { useSession } from "../../access/SessionContext";
import { isRoleId, ROLE_ID_RULE, roleIdProblem } from "../components/rules";
import type { AdminRole, PermissionInfo } from "../../access/types";
import { PermissionPicker } from "../components/PermissionPicker";
import { Badge, ConfirmDialog, EmptyState, ErrorNote, Field, PageHeader, PageLoading, Spinner, TableScroll, Tabs, useAction, useLoad, useNotice } from "../ui";


function RoleDialog({ role, permissions, baseUserPermissions, open, onOpenChange, onSaved }: { role: AdminRole | null; permissions: PermissionInfo[]; baseUserPermissions: string[]; open: boolean; onOpenChange: (o: boolean) => void; onSaved: (msg: string) => void }) {
  const editing = role !== null;
  const standard = Boolean(role?.is_system);             // a standard role: only its capabilities change
  const [roleId, setRoleId] = useState(role?.role_id ?? "");
  const [name, setName] = useState(role?.name ?? "");
  const [label, setLabel] = useState(role?.label ?? "");
  const [description, setDescription] = useState(role?.description ?? "");
  const [scope, setScope] = useState<"granted" | "all">(role?.region_scope ?? "granted");
  const [starter, setStarter] = useState("user");
  const [perms, setPerms] = useState<Set<string>>(new Set(role?.permissions ?? baseUserPermissions));
  const { busy, error, run } = useAction();
  const idOk = editing || isRoleId(roleId);
  const valid = (standard || (idOk && name.trim().length > 0)) && perms.size > 0;

  const chooseStarter = (value: string) => {
    setStarter(value);
    const next = new Set(value === "blank" ? [] : baseUserPermissions);
    if (value === "view_only") next.delete("geoint.locations.create");
    if (value === "scanner") next.add("geoint.scan.run");
    setPerms(next);
  };

  const submit = async () => {
    if (!valid) return;
    if (role && standard) {
      const r = await run(() => accessApi.updateRole(role.role_id, { permissions: [...perms].sort() }));
      if (r.ok) { onSaved(`Role "${role.label ?? role.name}" updated.`); onOpenChange(false); }
      return;
    }
    const body = { name: name.trim(), label: label.trim() || undefined, description: description.trim() || undefined, permissions: [...perms].sort(), region_scope: scope };
    const r = await run(() => (role ? accessApi.updateRole(role.role_id, body) : accessApi.createRole({ role_id: roleId, ...body })));
    if (r.ok) {
      onSaved(editing ? `Role "${name.trim()}" updated.` : `Role "${name.trim()}" created.`);
      onOpenChange(false);
    }
  };

  return (
    <Dialog open={open} onOpenChange={(o) => !busy && onOpenChange(o)}>
      <DialogContent className="max-w-2xl">
        <DialogHeader>
          <DialogTitle>{editing ? `Edit role: ${role.label ?? role.name}` : "Create custom role"}</DialogTitle>
            <DialogDescription>{standard ? "Tick or untick the capabilities everyone with this standard role has. The name and place visibility stay as they are. It applies to every person who holds the role." : "Choose the capabilities this custom profile adds. A person keeps one standard access level and can receive several custom profiles. Place visibility is assigned separately, and permission to add a place is not limited by assigned places."}</DialogDescription>
        </DialogHeader>
        <form className="space-y-4" onSubmit={(e) => { e.preventDefault(); void submit(); }}>
          {!standard && <>
          {!editing && <Field label="Start with" hint="You can change every permission below.">
            {(id) => (
              <Select id={id} value={starter} onChange={(e) => chooseStarter(e.target.value)}>
                <option value="user">User · add places, assigned visibility, no scans</option>
                <option value="view_only">Assigned-place access · no place creation or scans</option>
                <option value="scanner">User + start scans</option>
                <option value="blank">Start with no permissions</option>
              </Select>
            )}
          </Field>}
          <div className="grid gap-3 sm:grid-cols-2">
            <Field label="Role ID" hint={editing ? "Cannot be changed." : `${ROLE_ID_RULE}.`} error={editing ? null : roleIdProblem(roleId)}>
              {(id) => <Input id={id} value={roleId} disabled={editing} onChange={(e) => setRoleId(e.target.value)} aria-invalid={!idOk && roleId !== ""} autoComplete="off" />}
            </Field>
            <Field label="Name">{(id) => <Input id={id} value={name} onChange={(e) => setName(e.target.value)} required />}</Field>
            <Field label="Display label (optional)">{(id) => <Input id={id} value={label} onChange={(e) => setLabel(e.target.value)} />}</Field>
            <Field label="Places this role can see" hint="This controls visibility, not where a person may add a place.">
              {(id) => (
                <Select id={id} value={scope} onChange={(e) => setScope(e.target.value === "all" ? "all" : "granted")}>
                  <option value="granted">Places assigned to each person</option>
                  <option value="all">All places</option>
                </Select>
              )}
            </Field>
          </div>
          <Field label="Description (optional)">{(id) => <Textarea id={id} value={description} rows={2} onChange={(e) => setDescription(e.target.value)} />}</Field>
          </>}
          <PermissionPicker permissions={permissions} selected={perms} onChange={setPerms} label={standard ? "What everyone with this role may do" : "What this role may do"} />
          <ErrorNote error={error} />
          <div className="flex justify-end gap-2">
            <Button type="button" variant="outline" disabled={busy} onClick={() => onOpenChange(false)}>Cancel</Button>
            <Button type="submit" disabled={busy || !valid}>{busy ? "Saving..." : editing ? "Save changes" : "Create role"}</Button>
          </div>
        </form>
      </DialogContent>
    </Dialog>
  );
}

function ViewRoleDialog({ role, permissions, onClose }: { role: AdminRole | null; permissions: PermissionInfo[]; onClose: () => void }) {
  const grouped = useMemo(() => {
    const map = new Map<string, PermissionInfo[]>();
    const info = new Map(permissions.map((p) => [p.permission_id, p]));
    for (const id of role?.permissions ?? []) {
      const p = info.get(id) ?? { permission_id: id, owner: "", category: "other", description: null };
      map.set(p.category, [...(map.get(p.category) ?? []), p]);
    }
    return [...map.entries()].sort(([a], [b]) => a.localeCompare(b));
  }, [role, permissions]);
  return (
    <Dialog open={role !== null} onOpenChange={(o) => !o && onClose()}>
      <DialogContent>
        <DialogHeader>
          <DialogTitle>{role?.label ?? role?.name}</DialogTitle>
          <DialogDescription>{role?.description ?? "No description."}</DialogDescription>
        </DialogHeader>
        {role?.permissions.includes("*") && <p className="text-sm">This role may do everything.</p>}
        {grouped.length === 0 && <p className="text-sm text-muted-foreground">No permissions.</p>}
        {grouped.map(([cat, list]) => (
          <div key={cat}>
            <h4 className="text-xs font-semibold uppercase tracking-wide text-muted-foreground">{plainCategory(cat)}</h4>
            <ul className="mt-1 space-y-1">
              {list.map((p) => (
                <li key={p.permission_id} className="text-sm">
                  <span className="font-medium">{plainPermission(p.permission_id, p.description).name}</span> <span className="font-mono text-[10px] opacity-60">{p.permission_id}</span>
                  <span className="block text-xs text-muted-foreground">{plainPermission(p.permission_id, p.description).help}</span>
                </li>
              ))}
            </ul>
          </div>
        ))}
        <div className="flex justify-end"><Button type="button" onClick={onClose}>Close</Button></div>
      </DialogContent>
    </Dialog>
  );
}

export default function RolesPage() {
  const { can } = useSession();
  const canEdit = can("geoint.admin.users");
  const roles = useLoad(() => accessApi.roles(), []);
  const perms = useLoad(() => accessApi.permissions(), []);
  const notice = useNotice();
  const [editor, setEditor] = useState<{ role: AdminRole | null } | null>(null);
  const [viewing, setViewing] = useState<AdminRole | null>(null);
  const [deleting, setDeleting] = useState<AdminRole | null>(null);
  const [resetting, setResetting] = useState<AdminRole | null>(null);
  const [roleGroup, setRoleGroup] = useState<"standard" | "custom">("standard");
  const [customQuery, setCustomQuery] = useState("");

  const items = roles.data?.items ?? [];
  const permList = perms.data?.items ?? [];
  const standardRoles = items.filter((role) => role.is_system);
  const customRoles = items.filter((role) => !role.is_system);
  const visibleItems = (roleGroup === "standard" ? standardRoles : customRoles)
    .filter((role) => roleGroup !== "custom" || `${role.label ?? ""} ${role.name} ${role.role_id} ${role.description ?? ""}`.toLowerCase().includes(customQuery.trim().toLowerCase()));

  return (
    <div className="space-y-4">
      <PageHeader
        title="Roles"
        description="Three standard roles cover the usual access needs; the capabilities of User and Admin can be changed with the pencil. Create a custom role only when someone needs a specific mix of permissions."
        actions={canEdit && <Button type="button" onClick={() => setEditor({ role: null })} disabled={perms.loading || roles.loading}><Plus className="me-2 h-4 w-4" aria-hidden="true" />Create role</Button>}
      />
      {notice.node}
      <ErrorNote error={roles.error ?? perms.error} onRetry={() => { roles.reload(); perms.reload(); }} />
      {!roles.data && roles.loading && <PageLoading label="Loading roles…" />}
      {roles.data && <Tabs
        label="Role category"
        value={roleGroup}
        onChange={setRoleGroup}
        tabs={[{ id: "standard", label: `Standard roles · ${standardRoles.length}` }, { id: "custom", label: `Custom roles · ${customRoles.length}` }]}
      />}
      {roleGroup === "custom" && customRoles.length > 0 && <Input value={customQuery} onChange={(e) => setCustomQuery(e.target.value)} placeholder="Search custom roles" aria-label="Search custom roles" />}
      {roles.data && visibleItems.length === 0 && <EmptyState title={roleGroup === "standard" ? "No standard roles" : customQuery ? "No custom role matches" : "No custom roles yet"} hint={roleGroup === "custom" && !customQuery ? "Create a custom role only when someone needs a specific mix of capabilities." : undefined} />}
      {visibleItems.length > 0 && (
        <TableScroll>
          <Table>
            <TableHeader>
              <TableRow>
                <TableHead>Role</TableHead>
                <TableHead>Type</TableHead>
                <TableHead>Place visibility</TableHead>
                <TableHead className="text-end">Members</TableHead>
                <TableHead className="text-end">Permissions</TableHead>
                <TableHead><span className="sr-only">Actions</span></TableHead>
              </TableRow>
            </TableHeader>
            <TableBody>
              {visibleItems.map((r) => (
                <TableRow key={r.role_id}>
                  <TableCell>
                    <div className="font-medium">{r.label ?? r.name}</div>
                    <div className="font-mono text-xs text-muted-foreground">{r.role_id}</div>
                  </TableCell>
                  <TableCell>
                    {r.is_system ? (
                      <Tooltip>
                        <TooltipTrigger asChild>
                          <span tabIndex={0} className="inline-flex"><Badge tone="info"><Lock className="h-3 w-3" aria-hidden="true" />System</Badge>{r.customized && <Badge tone="warn" icon={false} className="ms-1">Changed</Badge>}</span>
                        </TooltipTrigger>
                        <TooltipContent>{r.editable ? "Standard role: its capabilities can be changed here" : "Read-only: fixed by the product"}</TooltipContent>
                      </Tooltip>
                    ) : (
                      <Badge tone="neutral" icon={false}>Custom</Badge>
                    )}
                  </TableCell>
                  <TableCell>{r.region_scope === "all" ? "All regions" : "Granted regions"}</TableCell>
                  <TableCell className="text-end">{r.members}</TableCell>
                  <TableCell className="text-end">{r.permissions.includes("*") ? "All" : r.permissions.length}</TableCell>
                  <TableCell>
                    <div className="flex justify-end gap-1">
                      <Button type="button" size="sm" variant="ghost" onClick={() => setViewing(r)} aria-label={`View permissions of ${r.name}`}><Eye className="h-4 w-4" aria-hidden="true" /></Button>
                      {canEdit && r.is_system && r.editable && (
                        <>
                          <Button type="button" size="sm" variant="ghost" onClick={() => setEditor({ role: r })} aria-label={`Edit ${r.label ?? r.name}`} title="Change what this standard role may do"><Pencil className="h-4 w-4" aria-hidden="true" /></Button>
                          {r.customized && <Button type="button" size="sm" variant="ghost" onClick={() => setResetting(r)} aria-label={`Back to default for ${r.label ?? r.name}`} title="Back to the product's default capabilities"><RotateCcw className="h-4 w-4" aria-hidden="true" /></Button>}
                        </>
                      )}
                      {canEdit && !r.is_system && (
                        <>
                          <Button type="button" size="sm" variant="ghost" onClick={() => setEditor({ role: r })} aria-label={`Edit ${r.name}`}><Pencil className="h-4 w-4" aria-hidden="true" /></Button>
                          <Button type="button" size="sm" variant="ghost" onClick={() => setDeleting(r)} disabled={r.members > 0} title={r.members > 0 ? `${r.members} user(s) still hold this role: move them to another role first` : undefined} aria-label={`Delete ${r.name}`}><Trash2 className="h-4 w-4" aria-hidden="true" /></Button>
                        </>
                      )}
                    </div>
                  </TableCell>
                </TableRow>
              ))}
            </TableBody>
          </Table>
        </TableScroll>
      )}
      {editor && (
        <RoleDialog
          key={editor.role?.role_id ?? "new"}
          role={editor.role}
          permissions={permList}
          baseUserPermissions={standardRoles.find((r) => r.role_id === "watchstander")?.permissions ?? []}
          open
          onOpenChange={(o) => !o && setEditor(null)}
          onSaved={(m) => { notice.show(m); roles.reload(); }}
        />
      )}
      <ViewRoleDialog role={viewing} permissions={permList} onClose={() => setViewing(null)} />
      <ConfirmDialog
        open={resetting !== null}
        onOpenChange={(o) => !o && setResetting(null)}
        title={`Back to default for "${resetting?.label ?? resetting?.name ?? ""}"?`}
        description="The role goes back to the capabilities the product defines. This applies to every person who holds it."
        confirmLabel="Back to default"
        onConfirm={async () => {
          if (!resetting) return;
          await accessApi.resetRole(resetting.role_id);
          notice.show(`Role "${resetting.label ?? resetting.name}" is back to its default.`);
          roles.reload();
        }}
      />
      <ConfirmDialog
        open={deleting !== null}
        onOpenChange={(o) => !o && setDeleting(null)}
        title={`Delete role "${deleting?.name ?? ""}"?`}
        description={deleting && deleting.members > 0 ? `${deleting.members} user(s) still hold this role; the server will refuse until they are reassigned.` : "This cannot be undone."}
        confirmLabel="Delete role"
        destructive
        onConfirm={async () => {
          if (!deleting) return;
          await accessApi.deleteRole(deleting.role_id);
          notice.show(`Role "${deleting.name}" deleted.`);
          roles.reload();
        }}
      />
    </div>
  );
}
