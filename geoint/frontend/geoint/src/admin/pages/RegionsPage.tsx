import { Suspense, useEffect, useMemo, useState } from "react";
import {
  Button,
  Dialog,
  DialogContent,
  DialogDescription,
  DialogHeader,
  DialogTitle,
  Input,
  Table,
  TableBody,
  TableCell,
  TableHead,
  TableHeader,
  TableRow,
  Textarea,
} from "@geoint/ui";
import { Download, Pencil, Plus, RefreshCcw, Trash2 } from "lucide-react";
import { accessApi } from "../../access/client";
import { useSession } from "../../access/SessionContext";
import { isName, NAME_RULE, nameProblem } from "../components/rules";
import type { AdminUser, RegionGroupSummary, RegionInfo } from "../../access/types";
import { useCustomerSlot } from "../../modules/registry";
import { UserRegionsEditor } from "../components/UserRegionsEditor";
import { Badge, Card, ConfirmDialog, EmptyState, ErrorNote, Field, MultiPicker, PageHeader, PageLoading, Spinner, TableScroll, Tabs, useAction, useDebounced, useLoad, useNotice } from "../ui";
import { downloadExcel } from "../export";

export { UserRegionsEditor };

function GroupDialog({ group, regions, onClose, onSaved, onPlacesChanged }: { group: RegionGroupSummary | null; regions: RegionInfo[]; onClose: () => void; onSaved: (m: string) => void; onPlacesChanged: () => void }) {
  const Tools = useCustomerSlot("admin.group-tools");
  const [name, setName] = useState(group?.name ?? "");
  const [description, setDescription] = useState(group?.description ?? "");
  const [members, setMembers] = useState<Set<string>>(new Set());
  const detail = useLoad(async () => (group ? accessApi.group(group.group_id) : null), [group?.group_id]);
  const { busy, error, run } = useAction();
  useEffect(() => {
    if (detail.data) setMembers(new Set(detail.data.location_ids.map(String)));
  }, [detail.data]);
  const items = useMemo(() => regions.map((r) => ({ id: String(r.location_id), label: r.location_name, hint: `#${r.location_id}` })), [regions]);
  const submit = async () => {
    const body = { name: name.trim(), description: description.trim() || undefined, location_ids: [...members].map(Number).sort((a, b) => a - b) };
    const r = await run(() => (group ? accessApi.updateGroup(group.group_id, body) : accessApi.createGroup(body)));
    if (r.ok) {
      onSaved(group ? `Group "${body.name}" updated.` : `Group "${body.name}" created.`);
      onClose();
    }
  };
  return (
    <Dialog open onOpenChange={(o) => !o && !busy && onClose()}>
      <DialogContent className="max-w-2xl">
        <DialogHeader>
          <DialogTitle>{group ? `Edit group: ${group.name}` : "Create region group"}</DialogTitle>
          <DialogDescription>A group is a named set of locations that can be granted to users in one step.</DialogDescription>
        </DialogHeader>
        <form className="space-y-4" onSubmit={(e) => { e.preventDefault(); void submit(); }}>
          <Field label="Name" hint={`${NAME_RULE}.`} error={nameProblem(name)}>{(id) => <Input id={id} value={name} onChange={(e) => setName(e.target.value)} aria-invalid={nameProblem(name) ? true : undefined} required />}</Field>
          <Field label="Description (optional)">{(id) => <Textarea id={id} rows={2} value={description} onChange={(e) => setDescription(e.target.value)} />}</Field>
          {detail.loading && group ? <Spinner /> : <MultiPicker label="Member locations" items={items} selected={members} onChange={setMembers} maxHeightClass="max-h-60" />}
          {Tools && <Suspense fallback={null}><Tools onAdd={(ids) => setMembers((m) => new Set([...m, ...ids.map(String)]))} onPlacesChanged={onPlacesChanged} /></Suspense>}
          <ErrorNote error={error ?? detail.error} />
          <div className="flex justify-end gap-2">
            <Button type="button" variant="outline" disabled={busy} onClick={onClose}>Cancel</Button>
            <Button type="submit" disabled={busy || !isName(name) || (!!group && (detail.loading || !detail.data))}>{busy ? "Saving..." : "Save"}</Button>
          </div>
        </form>
      </DialogContent>
    </Dialog>
  );
}

function GroupsTab({ canEdit, notice }: { canEdit: boolean; notice: (m: string) => void }) {
  const groups = useLoad(() => accessApi.groups(), []);
  const regions = useLoad(() => accessApi.regions(), []);
  const [editor, setEditor] = useState<{ group: RegionGroupSummary | null } | null>(null);
  const [deleting, setDeleting] = useState<RegionGroupSummary | null>(null);
  const items = groups.data?.items ?? [];
  const exportRows = () => downloadExcel("geoint-regions", [
    { key: "name", label: "Region group" }, { key: "description", label: "Description" }, { key: "source", label: "Source" }, { key: "member_count", label: "Locations" }, { key: "user_count", label: "Users" },
  ], items);
  return (
    <div className="space-y-3" role="tabpanel" id="panel-groups" aria-labelledby="tab-groups">
      <div className="flex justify-end gap-2">
        {items.length > 0 && <Button type="button" variant="outline" onClick={exportRows}><Download className="me-2 h-4 w-4" aria-hidden="true" />Excel</Button>}
        {canEdit && <Button type="button" onClick={() => setEditor({ group: null })} disabled={regions.loading}><Plus className="me-2 h-4 w-4" aria-hidden="true" />Create group</Button>}
      </div>
      <ErrorNote error={groups.error ?? regions.error} onRetry={() => { groups.reload(); regions.reload(); }} />
      {!groups.data && groups.loading && <PageLoading label="Loading places…" />}
      {groups.data && items.length === 0 && <EmptyState title="No region groups" hint="Create a group to grant several locations at once." />}
      {items.length > 0 && (
        <TableScroll>
          <Table>
            <TableHeader>
              <TableRow>
                <TableHead>Group</TableHead>
                <TableHead>Source</TableHead>
                <TableHead className="text-end">Locations</TableHead>
                <TableHead className="text-end">Users</TableHead>
                <TableHead><span className="sr-only">Actions</span></TableHead>
              </TableRow>
            </TableHeader>
            <TableBody>
              {items.map((g) => (
                <TableRow key={g.group_id}>
                  <TableCell>
                    <div className="font-medium">{g.name}</div>
                    {g.description && <div className="text-xs text-muted-foreground">{g.description}</div>}
                  </TableCell>
                  <TableCell><Badge tone="neutral" icon={false}>{g.source}</Badge></TableCell>
                  <TableCell className="text-end">{g.member_count}</TableCell>
                  <TableCell className="text-end">{g.user_count}</TableCell>
                  <TableCell>
                    {canEdit && (
                      <div className="flex justify-end gap-1">
                        <Button type="button" size="sm" variant="ghost" onClick={() => setEditor({ group: g })} aria-label={`Edit ${g.name}`}><Pencil className="h-4 w-4" aria-hidden="true" /></Button>
                        <Button type="button" size="sm" variant="ghost" onClick={() => setDeleting(g)} aria-label={`Delete ${g.name}`}><Trash2 className="h-4 w-4" aria-hidden="true" /></Button>
                      </div>
                    )}
                  </TableCell>
                </TableRow>
              ))}
            </TableBody>
          </Table>
        </TableScroll>
      )}
      {editor && (
        <GroupDialog
          key={editor.group?.group_id ?? "new"}
          group={editor.group}
          regions={regions.data?.items ?? []}
          onClose={() => setEditor(null)}
          onSaved={(m) => { notice(m); groups.reload(); }}
          onPlacesChanged={regions.reload}
        />
      )}
      <ConfirmDialog
        open={deleting !== null}
        onOpenChange={(o) => !o && setDeleting(null)}
        title={`Delete group "${deleting?.name ?? ""}"?`}
        description={deleting && deleting.user_count > 0 ? `${deleting.user_count} user(s) currently get access through this group and will lose it.` : "This cannot be undone."}
        confirmLabel="Delete group"
        destructive
        onConfirm={async () => {
          if (!deleting) return;
          await accessApi.deleteGroup(deleting.group_id);
          notice(`Group "${deleting.name}" deleted.`);
          groups.reload();
        }}
      />
    </div>
  );
}

function UserAccessTab() {
  const [q, setQ] = useState("");
  const dq = useDebounced(q);
  const [picked, setPicked] = useState<AdminUser | null>(null);
  const results = useLoad(() => accessApi.users({ q: dq || undefined, limit: 10 }), [dq]);
  return (
    <div className="space-y-4" role="tabpanel" id="panel-access" aria-labelledby="tab-access">
      <Card>
        <Field label="Find a user" hint="Search by email or name.">
          {(id) => <Input id={id} type="search" value={q} onChange={(e) => setQ(e.target.value)} placeholder="Search users..." />}
        </Field>
        <ErrorNote error={results.error} className="mt-2" />
        <ul className="mt-2 max-h-48 space-y-1 overflow-auto" aria-label="Matching users">
          {(results.data?.items ?? []).map((u) => (
            <li key={u.user_id}>
              <button
                type="button"
                aria-pressed={picked?.user_id === u.user_id}
                onClick={() => setPicked(u)}
                className={`flex min-h-10 w-full flex-col rounded-md px-3 py-1 text-start text-sm hover:bg-accent focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring ${picked?.user_id === u.user_id ? "bg-accent" : ""}`}
              >
                <span className="font-medium">{u.full_name || u.email}</span>
                <span className="text-xs text-muted-foreground">{u.email}</span>
              </button>
            </li>
          ))}
          {results.data && results.data.items.length === 0 && <li className="px-3 py-2 text-sm text-muted-foreground">No users found.</li>}
        </ul>
      </Card>
      {picked ? (
        <div>
          <h2 className="mb-3 text-base font-semibold">Access for {picked.full_name || picked.email}</h2>
          <UserRegionsEditor key={picked.user_id} userId={picked.user_id} />
        </div>
      ) : (
        <EmptyState title="Select a user" hint="Pick a user above to edit their region access." />
      )}
    </div>
  );
}

export default function RegionsPage() {
  const { can } = useSession();
  const canEdit = can("geoint.admin.regions");
  const [tab, setTab] = useState<"groups" | "access">("groups");
  const [confirmReconcile, setConfirmReconcile] = useState(false);
  const notice = useNotice();
  return (
    <div className="space-y-4">
      <PageHeader
        title="Regions"
        description="Choose which places each person can see. Put places in a group (for example “Eastern Ladakh”) and give the whole group to people in one step."
        actions={canEdit && <Button type="button" variant="outline" onClick={() => setConfirmReconcile(true)}><RefreshCcw className="me-2 h-4 w-4" aria-hidden="true" />Clean up removed places</Button>}
      />
      {notice.node}
      <Tabs label="Regions sections" value={tab} onChange={setTab} tabs={[{ id: "groups", label: "Groups" }, ...(can("geoint.admin.users") ? [{ id: "access" as const, label: "User access" }] : [])]} />
      {tab === "groups" || !can("geoint.admin.users") ? <GroupsTab canEdit={canEdit} notice={notice.show} /> : <UserAccessTab />}
      <ConfirmDialog
        open={confirmReconcile}
        onOpenChange={setConfirmReconcile}
        title="Clean up removed places?"
        description="Places that were removed are taken out of every person's access and every group. This cannot be undone."
        confirmLabel="Clean up"
        destructive
        onConfirm={async () => {
          const r = await accessApi.reconcileRegions();
          notice.show(`Cleaned up: ${r.grants_removed} grant(s) and ${r.group_members_removed} group membership(s) removed.`);
        }}
      />
    </div>
  );
}
