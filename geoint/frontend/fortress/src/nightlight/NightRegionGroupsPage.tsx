/** Administration > Places & regions > Region groups, in the night-light workspace: a named set of night-light regions that can be given to people in one step (the satellite workspace has the same page for places).
 *  A viewer sees the regions they were given (a group, or single regions); a manager or administrator sees them all. */
import { useMemo, useState } from "react";
import { Button, Dialog, DialogContent, DialogDescription, DialogHeader, DialogTitle, Input, Table, TableBody, TableCell, TableHead, TableHeader, TableRow, Textarea } from "@geoint/ui";
import { Pencil, Plus, Trash2 } from "lucide-react";
import { Badge, Card, ConfirmDialog, EmptyState, ErrorNote, Field, MultiPicker, PageHeader, Spinner, TableScroll, useAction, useLoad, useNotice } from "@app/admin/ui";
import { deleteGroup, fetchGroups, fetchRegions, saveGroup, type RegionGroup, type RegionRow } from "./api";

const NAME_RULE = /^[A-Za-z0-9][A-Za-z0-9 ._-]{1,63}$/;

function GroupDialog({ group, regions, onClose, onSaved }: { group: RegionGroup | null; regions: RegionRow[]; onClose: () => void; onSaved: (m: string) => void }) {
  const [name, setName] = useState(group?.name ?? "");
  const [description, setDescription] = useState(group?.description ?? "");
  const [members, setMembers] = useState<Set<string>>(new Set((group?.region_ids ?? []).map(String)));
  const { busy, error, run } = useAction();
  const items = useMemo(() => regions.map((r) => ({ id: String(r.region_id), label: r.name, hint: `#${r.region_id} · ${r.kind === "preset" ? "JPSS preset" : "added or drawn"}` })), [regions]);
  const problem = name.trim() && !NAME_RULE.test(name.trim()) ? "2-64 letters, digits, spaces, dots, dashes or underscores; start with a letter or digit." : "";
  const submit = async () => {
    const body = { name: name.trim(), description: description.trim(), region_ids: [...members].map(Number).sort((a, b) => a - b) };
    const r = await run(() => saveGroup(group?.group_id ?? null, body));
    if (r.ok) { onSaved(group ? `Group "${body.name}" updated.` : `Group "${body.name}" created.`); onClose(); }
  };
  return (
    <Dialog open onOpenChange={(o) => !o && !busy && onClose()}>
      <DialogContent className="max-w-2xl">
        <DialogHeader><DialogTitle>{group ? `Edit group: ${group.name}` : "Create region group"}</DialogTitle><DialogDescription>A group is a named set of night-light regions that can be given to people in one step.</DialogDescription></DialogHeader>
        <form className="space-y-4" onSubmit={(e) => { e.preventDefault(); void submit(); }}>
          <Field label="Name" error={problem}>{(id) => <Input id={id} value={name} onChange={(e) => setName(e.target.value)} aria-invalid={!!problem} autoFocus maxLength={64} />}</Field>
          <Field label="Description (optional)">{(id) => <Textarea id={id} rows={2} value={description} onChange={(e) => setDescription(e.target.value)} maxLength={300} />}</Field>
          <MultiPicker label="Member regions" items={items} selected={members} onChange={setMembers} maxHeightClass="max-h-60" />
          <ErrorNote error={error} />
          <div className="flex justify-end gap-2"><Button type="button" variant="outline" onClick={onClose} disabled={busy}>Cancel</Button><Button type="submit" disabled={busy || !name.trim() || !!problem}>{busy ? "Saving…" : group ? "Save" : "Create group"}</Button></div>
        </form>
      </DialogContent>
    </Dialog>
  );
}

export default function NightRegionGroupsPage() {
  const groups = useLoad(fetchGroups, [], 0);
  const regions = useLoad(fetchRegions, [], 0);
  const notice = useNotice();
  const act = useAction();
  const [dialog, setDialog] = useState<{ group: RegionGroup | null } | null>(null);
  const [remove, setRemove] = useState<RegionGroup | null>(null);
  const names = useMemo(() => new Map((regions.data ?? []).map((r) => [r.region_id, r.name])), [regions.data]);
  const list = groups.data ?? [];
  return (
    <div className="space-y-4">
      <PageHeader title="Region groups" description="Group night-light regions, then give a group to people (User management > a person > Regions). A night-light viewer sees only the regions and groups they were given; managers and administrators see every region."
        actions={<Button onClick={() => setDialog({ group: null })} disabled={!regions.data}><Plus className="mr-1 h-4 w-4" aria-hidden="true" />Create group</Button>} />
      {notice.node}
      <ErrorNote error={groups.error ?? regions.error ?? act.error} onRetry={groups.reload} />
      {groups.loading && !groups.data ? <Spinner /> : list.length === 0 ? (
        <EmptyState title="No region groups yet" hint="Create one, add regions to it, then give it to a person."><Button onClick={() => setDialog({ group: null })}>Create group</Button></EmptyState>
      ) : (
        <Card className="p-0"><TableScroll><Table>
          <TableHeader><TableRow><TableHead>Group</TableHead><TableHead>Regions</TableHead><TableHead className="text-right">People</TableHead><TableHead>Created</TableHead><TableHead className="text-right">Actions</TableHead></TableRow></TableHeader>
          <TableBody>{list.map((g) => (
            <TableRow key={g.group_id}>
              <TableCell className="min-w-[12rem] font-medium">{g.name}{g.description && <span className="block text-xs font-normal text-muted-foreground">{g.description}</span>}</TableCell>
              <TableCell className="max-w-[26rem]"><Badge tone="neutral">{g.region_ids.length}</Badge>{" "}<span className="text-xs text-muted-foreground">{g.region_ids.slice(0, 4).map((id) => names.get(id) ?? `#${id}`).join(", ")}{g.region_ids.length > 4 ? ` +${g.region_ids.length - 4}` : ""}</span></TableCell>
              <TableCell className="text-right tabular-nums">{g.people}</TableCell>
              <TableCell className="whitespace-nowrap text-xs text-muted-foreground">{(g.created_by ?? "").replace(/^user:/, "") || "-"}</TableCell>
              <TableCell className="text-right"><div className="flex justify-end gap-1">
                <Button size="sm" variant="ghost" onClick={() => setDialog({ group: g })} aria-label={`Edit ${g.name}`}><Pencil className="h-4 w-4" /></Button>
                <Button size="sm" variant="ghost" onClick={() => setRemove(g)} aria-label={`Delete ${g.name}`}><Trash2 className="h-4 w-4" /></Button>
              </div></TableCell>
            </TableRow>))}</TableBody>
        </Table></TableScroll></Card>)}
      {dialog && regions.data && <GroupDialog group={dialog.group} regions={regions.data} onClose={() => setDialog(null)} onSaved={(m) => { notice.show(m); groups.reload(); }} />}
      {remove && <ConfirmDialog open onOpenChange={(o) => !o && setRemove(null)} title={`Delete ${remove.name}?`} description={remove.people ? `${remove.people} ${remove.people === 1 ? "person has" : "people have"} this group; they stop seeing its regions (unless given another way). The regions themselves stay.` : "The regions themselves stay."} confirmLabel="Delete" destructive
        onConfirm={async () => { await deleteGroup(remove.group_id); notice.show(`Deleted ${remove.name}.`); setRemove(null); groups.reload(); }} />}
    </div>
  );
}
