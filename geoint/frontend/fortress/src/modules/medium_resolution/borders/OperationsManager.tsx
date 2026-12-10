import { useState } from "react";
import { formatDate } from "@app/lib/date-format";
import { Button, Table, TableBody, TableCell, TableHead, TableHeader, TableRow } from "@geoint/ui";
import { ClipboardList, Eye, MapPinned, Pencil, Play, Plus, RefreshCw, Trash2 } from "lucide-react";
import { deleteOperation, fmt, KIND_LABEL, listOperations, type Operation } from "../../../lib/borders";
import { Badge, Card, ConfirmDialog, EmptyState, ErrorNote, Spinner, TableScroll, useLoad, useNotice } from "@app/admin/ui";
import { AutoOperationDialog, describe, EditOperationDialog, ResultsDialog, RunDialog, runTone, TargetsDialog } from "./OperationDialogs";
import { NewOperationDialog } from "./NewOperationDialog";
import { useNarrow } from "../../../lib/useNarrow";

export interface OperationsManagerApi { reload: () => void }

/**
 * The scan operations list with everything you can do to one: create, run (dry run first), edit, see its targets, show it on the map, delete.
 * Used by the admin page (table) and by the map panel (compact cards); `onShowOnMap` adds the "show on the map" action where there is a map.
 */
export function OperationsManager({ compact = false, onShowOnMap, activeId, creating, onCloseCreate, initial, getMapBounds }: {
  compact?: boolean;
  onShowOnMap?: (op: Operation | null) => void;
  activeId?: string | null;
  creating?: boolean;
  onCloseCreate?: () => void;
  initial?: { codes: string[] | null; indiaN: number; foreignN: number; block: number };
  getMapBounds?: () => [number, number, number, number] | null;
}) {
  const narrow = useNarrow();
  const asCards = compact || narrow;                  // the map panel is narrow by design; on a phone the admin table becomes cards too
  const data = useLoad(listOperations, [], 20_000);
  const [createOpen, setCreateOpen] = useState(false);
  const [running, setRunning] = useState<Operation | null>(null);
  const [viewing, setViewing] = useState<Operation | null>(null);
  const [results, setResults] = useState<Operation | null>(null);
  const [editing, setEditing] = useState<Operation | null>(null);
  const [removing, setRemoving] = useState<Operation | null>(null);
  const [automating, setAutomating] = useState<Operation | null>(null);
  const notice = useNotice();
  const items = data.data ?? [];
  const showCreate = Boolean(creating) || createOpen;
  const closeCreate = () => { setCreateOpen(false); onCloseCreate?.(); };

  const actions = (op: Operation) => (
    <div className="flex flex-wrap justify-end gap-1">
      <Button size="sm" onClick={() => setRunning(op)}><Play className="mr-1 h-3.5 w-3.5" aria-hidden="true" />Run</Button>
      {onShowOnMap && <Button size="sm" variant={activeId === op.operation_id ? "secondary" : "ghost"} aria-pressed={activeId === op.operation_id} onClick={() => onShowOnMap(activeId === op.operation_id ? null : op)} aria-label={`Show ${op.name} on the map`} title="Show its targets on the map"><MapPinned className="h-4 w-4" /></Button>}
      <Button size="sm" variant={op.auto_enabled ? "secondary" : "ghost"} onClick={() => setAutomating(op)} aria-label={`Automatic scan of ${op.name}: ${op.auto_enabled ? "on" : "off"}`} title={op.auto_enabled ? "Automatic daily scan: ON" : "Scan this automatically…"}><RefreshCw className="h-4 w-4" /></Button>
      <Button size="sm" variant="ghost" onClick={() => setEditing(op)} aria-label={`Edit ${op.name}`} title="Edit"><Pencil className="h-4 w-4" /></Button>
      <Button size="sm" variant="ghost" onClick={() => setResults(op)} aria-label={`Results of ${op.name}`} title="Results of the scans"><ClipboardList className="h-4 w-4" /></Button>
      <Button size="sm" variant="ghost" onClick={() => setViewing(op)} aria-label={`Targets of ${op.name}`} title="Targets"><Eye className="h-4 w-4" /></Button>
      <Button size="sm" variant="ghost" onClick={() => setRemoving(op)} aria-label={`Delete ${op.name}`} title="Delete"><Trash2 className="h-4 w-4" /></Button>
    </div>
  );
  const progress = (op: Operation) => (
    <>
      <div className="tabular-nums">{fmt(op.targets_scanned)} / {fmt(op.targets_total)} scanned</div>
      <div className="mt-1 h-1.5 w-32 overflow-hidden rounded bg-muted" aria-hidden="true"><div className="h-full bg-primary" style={{ width: `${op.targets_total ? Math.round((op.targets_scanned / op.targets_total) * 100) : 0}%` }} /></div>
    </>
  );
  const lastRun = (op: Operation) => op.last_run_at
    ? <>{formatDate(op.last_run_at)} {op.last_run_status && <Badge tone={runTone(op.last_run_status)}>{op.last_run_status.replace(/_/g, " ")}</Badge>}</>
    : <span className="text-muted-foreground">Never run</span>;

  return (
    <div className="space-y-3">
      {notice.node}
      <ErrorNote error={data.error} onRetry={data.reload} />
      {data.loading && !data.data ? <Spinner /> : items.length === 0 ? (
        <EmptyState title="No operations yet" hint="Create one to scan a border, a list of places or new coordinates.">
          <Button onClick={() => setCreateOpen(true)}><Plus className="mr-1 h-4 w-4" aria-hidden="true" />New scan</Button>
        </EmptyState>
      ) : asCards ? (
        <ul className="space-y-2">
          {items.map((op) => (
            <li key={op.operation_id} className={`rounded-md border p-2 ${activeId === op.operation_id ? "border-primary bg-primary/5" : "bg-card"}`}>
              <div className="break-words font-medium">{op.name} <Badge tone="info" className="ml-1">{KIND_LABEL[op.kind]}</Badge>{op.auto_enabled && <Badge tone="warn" className="ml-1">Automatic · {op.schedule_text}</Badge>}</div>
              <div className="break-words text-xs text-muted-foreground">{describe(op)}</div>
              <div className="mt-2 flex flex-wrap items-center justify-between gap-2 text-xs"><div>{progress(op)}</div><div>{lastRun(op)}</div></div>
              <div className="mt-2">{actions(op)}</div>
            </li>
          ))}
        </ul>
      ) : (
        <Card className="p-0">
          <TableScroll>
            <Table>
              <TableHeader><TableRow><TableHead>Operation</TableHead><TableHead>Targets</TableHead><TableHead>Last run</TableHead><TableHead className="text-right">Actions</TableHead></TableRow></TableHeader>
              <TableBody>
                {items.map((op) => (
                  <TableRow key={op.operation_id}>
                    <TableCell><div className="font-medium">{op.name} <Badge tone="info" className="ml-1">{KIND_LABEL[op.kind]}</Badge>{op.auto_enabled && <Badge tone="warn" className="ml-1">Automatic · {op.schedule_text}</Badge>}</div><div className="text-xs text-muted-foreground">{describe(op)}</div></TableCell>
                    <TableCell className="whitespace-nowrap">{progress(op)}</TableCell>
                    <TableCell className="whitespace-nowrap">{lastRun(op)}</TableCell>
                    <TableCell className="text-right">{actions(op)}</TableCell>
                  </TableRow>
                ))}
              </TableBody>
            </Table>
          </TableScroll>
        </Card>
      )}
      {asCards && items.length > 0 && <Button size="sm" variant="outline" className="w-full" onClick={() => setCreateOpen(true)}><Plus className="mr-1 h-4 w-4" aria-hidden="true" />New scan</Button>}
      {showCreate && <NewOperationDialog initial={initial} getMapBounds={getMapBounds} onClose={closeCreate} onCreated={(op) => { closeCreate(); notice.show(`Created “${op.name}” with ${fmt(op.targets_total)} targets. Run it when you are ready.`); data.reload(); }} />}
      {running && <RunDialog op={running} onClose={() => setRunning(null)} onQueued={(m) => { setRunning(null); notice.show(m); data.reload(); }} />}
      {viewing && <TargetsDialog op={viewing} onClose={() => setViewing(null)} />}
      {results && <ResultsDialog op={results} onClose={() => setResults(null)} />}
      {editing && <EditOperationDialog getMapBounds={getMapBounds} op={editing} onClose={() => setEditing(null)} onSaved={(m) => { setEditing(null); notice.show(m); data.reload(); if (activeId === editing.operation_id) onShowOnMap?.(editing); }} />}
      {automating && <AutoOperationDialog op={automating} onClose={() => setAutomating(null)} onChanged={(m) => { setAutomating(null); notice.show(m); data.reload(); }} />}
      {removing && (
        <ConfirmDialog
          open
          onOpenChange={(o) => !o && setRemoving(null)}
          title={`Delete “${removing.name}”?`}
          description="The operation is removed. Targets that were never scanned are removed with it; scanned ones keep their imagery and history."
          confirmLabel="Delete"
          destructive
          onConfirm={async () => { await deleteOperation(removing.operation_id); notice.show(`Deleted “${removing.name}”.`); if (activeId === removing.operation_id) onShowOnMap?.(null); setRemoving(null); data.reload(); }}
        />
      )}
    </div>
  );
}
