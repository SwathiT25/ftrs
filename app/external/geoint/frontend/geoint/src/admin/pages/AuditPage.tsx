import { Fragment, useCallback, useEffect, useRef, useState } from "react";
import { DateTimeInput } from "../../components/DateInput";
import {
  Button,
  Input,
  Select,
  Table,
  TableBody,
  TableCell,
  TableHead,
  TableHeader,
  TableRow,
} from "@geoint/ui";
import { ChevronDown, ChevronRight, Download, ShieldCheck } from "lucide-react";
import { accessApi } from "../../access/client";
import type { AuditEvent, AuditQuery } from "../../access/types";
import { toApiIso } from "../format";
import { plainAction } from "../plain";
import { formatDateTimeSeconds } from "../../lib/date-format";
import { Badge, EmptyState, ErrorNote, Field, PageHeader, PageLoading, Spinner, StatusBadge, TableScroll, errorMessage, useAction } from "../ui";

interface Filters {
  actor: string;
  action: string;
  outcome: string;
  since: string;
  until: string;
}
const EMPTY: Filters = { actor: "", action: "", outcome: "", since: "", until: "" };
const PAGE = 50;

function describeAuditAction(event: AuditEvent): string {
  if (event.action === "auth.confirm" && event.outcome === "denied") {
    return "Password confirmation was not accepted";
  }
  if (event.action === "access.denied.no_policy") {
    const route = event.resource_type === "route" && event.resource_id ? ` · ${event.resource_id}` : "";
    return `Request denied: no access rule for this route${route}`;
  }
  return plainAction(event.action);
}

function buildQuery(f: Filters): AuditQuery {
  return {
    actor: f.actor.trim() || undefined,
    action: f.action.trim() || undefined,
    outcome: f.outcome || undefined,
    since: toApiIso(f.since) ?? undefined,
    until: toApiIso(f.until) ?? undefined,
    limit: PAGE,
  };
}

export default function AuditPage() {
  const [draft, setDraft] = useState<Filters>(EMPTY);
  const [applied, setApplied] = useState<Filters>(EMPTY);
  const [rows, setRows] = useState<AuditEvent[]>([]);
  const [next, setNext] = useState<number | null>(null);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<unknown>(null);
  const [open, setOpen] = useState<Set<number>>(new Set());
  const [verdict, setVerdict] = useState<{ ok: boolean; checked: number; problems: string[] } | null>(null);
  const verify = useAction();
  const exporter = useAction();
  const gen = useRef(0);

  const load = useCallback(async (f: Filters, before?: number) => {
    const id = ++gen.current;
    setLoading(true);
    setError(null);
    try {
      const page = await accessApi.audit({ ...buildQuery(f), before_seq: before });
      if (id !== gen.current) return;
      setRows((prev) => (before === undefined ? page.items : [...prev, ...page.items]));
      setNext(page.next_before_seq);
    } catch (e) {
      if (id === gen.current) setError(e);
    } finally {
      if (id === gen.current) setLoading(false);
    }
  }, []);

  useEffect(() => {
    setOpen(new Set());
    void load(applied);
  }, [applied, load]);

  const sinceBad = draft.since !== "" && toApiIso(draft.since) === null;
  const untilBad = draft.until !== "" && toApiIso(draft.until) === null;

  const toggle = (seq: number) =>
    setOpen((s) => {
      const n = new Set(s);
      if (n.has(seq)) n.delete(seq);
      else n.add(seq);
      return n;
    });

  const runVerify = async () => {
    setVerdict(null);
    const r = await verify.run(() => accessApi.auditVerify());
    if (r.ok) setVerdict(r.value);
  };

  // Fetch (not navigate) so a step-up prompt can interrupt, then hand the blob to the browser.
  const exportCsv = async () => {
    await exporter.run(async () => {
      const res = await fetch(accessApi.auditExportUrl("excel", { actor: applied.actor.trim() || undefined, action: applied.action.trim() || undefined, outcome: applied.outcome || undefined, since: toApiIso(applied.since) ?? undefined, until: toApiIso(applied.until) ?? undefined }), { credentials: "same-origin" });
      if (!res.ok) {
        let msg = `Export failed (${res.status}).`;
        try {
          const body = (await res.json()) as { message?: unknown; detail?: unknown };
          if (typeof body.message === "string") msg = body.message;
          else if (typeof body.detail === "string") msg = body.detail;
        } catch {
          /* non-JSON body */
        }
        throw new Error(msg);
      }
      const blob = await res.blob();
      const url = URL.createObjectURL(blob);
      const a = document.createElement("a");
      a.href = url;
      a.download = "geoint-activity.xls";
      document.body.appendChild(a);
      a.click();
      a.remove();
      URL.revokeObjectURL(url);
    });
  };

  return (
    <div className="space-y-4">
      <PageHeader
        title="Activity log"
        description="Who did what, and when: sign-ins and every change an administrator makes. Entries cannot be edited afterwards."
        actions={
          <>
            <Button type="button" variant="outline" onClick={() => void runVerify()} disabled={verify.busy}><ShieldCheck className="me-2 h-4 w-4" aria-hidden="true" />{verify.busy ? "Checking…" : "Check nothing was changed"}</Button>
            <Button type="button" variant="outline" onClick={() => void exportCsv()} disabled={exporter.busy}><Download className="me-2 h-4 w-4" aria-hidden="true" />{exporter.busy ? "Preparing…" : "Download Excel (current filters)"}</Button>
          </>
        }
      />
      <ErrorNote error={verify.error} />
      <ErrorNote error={exporter.error} />
      {verdict && (
        <div role="status" className="text-sm">
          {verdict.ok ? (
            <Badge tone="ok">All {verdict.checked} entries are intact</Badge>
          ) : (
            <div className="space-y-1">
              <Badge tone="bad">{verdict.problems.length} problem(s) found in the log</Badge>
              <ul className="list-disc ps-5 text-red-600 dark:text-red-400">{verdict.problems.map((p, i) => <li key={i} className="break-words">{p}</li>)}</ul>
            </div>
          )}
        </div>
      )}

      <form
        className="grid gap-3 rounded-lg border border-border bg-card p-3 sm:grid-cols-2 lg:grid-cols-5"
        onSubmit={(e) => { e.preventDefault(); if (!sinceBad && !untilBad) setApplied(draft); }}
      >
        <Field label="Person">{(id) => <Input id={id} value={draft.actor} onChange={(e) => setDraft({ ...draft, actor: e.target.value })} placeholder="name or e-mail" />}</Field>
        <Field label="Action code (optional)">{(id) => <Input id={id} value={draft.action} onChange={(e) => setDraft({ ...draft, action: e.target.value })} placeholder="e.g. operation.run" />}</Field>
        <Field label="Result">
          {(id) => (
            <Select id={id} value={draft.outcome} onChange={(e) => setDraft({ ...draft, outcome: e.target.value })}>
              <option value="">Any</option>
              <option value="success">Worked</option>
              <option value="denied">Refused</option>
              <option value="error">Failed</option>
            </Select>
          )}
        </Field>
        <Field label="From">{(id) => <DateTimeInput id={id} value={draft.since} onChange={(v) => setDraft({ ...draft, since: v })} />}</Field>
        <Field label="To">{(id) => <DateTimeInput id={id} value={draft.until} onChange={(v) => setDraft({ ...draft, until: v })} />}</Field>
        <div className="flex gap-2 sm:col-span-2 lg:col-span-5">
          <Button type="submit" disabled={loading || sinceBad || untilBad}>Apply filters</Button>
          <Button type="button" variant="outline" onClick={() => { setDraft(EMPTY); setApplied(EMPTY); }}>Reset</Button>
        </div>
      </form>

      <ErrorNote error={error} onRetry={() => void load(applied)} />
      {loading && rows.length === 0 && <PageLoading label="Loading activity…" />}
      {!loading && !error && rows.length === 0 && <EmptyState title="Nothing matches" hint="Try clearing the filters." />}
      {rows.length > 0 && (
        <TableScroll>
          <Table>
            <TableHeader>
              <TableRow>
                <TableHead className="w-8"><span className="sr-only">Details</span></TableHead>
                <TableHead>When</TableHead>
                <TableHead>Who</TableHead>
                <TableHead>What happened</TableHead>
                <TableHead>Result</TableHead>
              </TableRow>
            </TableHeader>
            <TableBody>
              {rows.map((ev) => {
                const isOpen = open.has(ev.seq);
                const hasDetails = ev.details !== null && Object.keys(ev.details).length > 0;
                return (
                  <Fragment key={ev.seq}>
                    <TableRow>
                      <TableCell>
                        {hasDetails && (
                          <button type="button" aria-expanded={isOpen} aria-label={`${isOpen ? "Hide" : "Show"} details of event ${ev.seq}`} onClick={() => toggle(ev.seq)} className="flex h-8 w-8 items-center justify-center rounded hover:bg-accent focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring">
                            {isOpen ? <ChevronDown className="h-4 w-4" aria-hidden="true" /> : <ChevronRight className="h-4 w-4" aria-hidden="true" />}
                          </button>
                        )}
                      </TableCell>
                      <TableCell className="whitespace-nowrap">{formatDateTimeSeconds(ev.created_at)}</TableCell>
                      <TableCell className="break-all">{ev.actor.replace(/^user:/, "")}</TableCell>
                      <TableCell>
                        <span>{describeAuditAction(ev)}</span>
                        <span className="ms-2 font-mono text-[11px] text-muted-foreground">· {ev.action}</span>
                      </TableCell>
                      <TableCell><StatusBadge status={ev.outcome} /></TableCell>
                    </TableRow>
                    {isOpen && hasDetails && (
                      <TableRow>
                        <TableCell />
                        <TableCell colSpan={4}>
                          <p className="mb-1 text-xs text-muted-foreground">Entry {ev.seq}{ev.ip ? ` · from ${ev.ip}` : ""}{ev.resource_type ? ` · ${ev.resource_type}${ev.resource_id ? `:${ev.resource_id}` : ""}` : ""}</p>
                          <pre className="max-h-64 overflow-auto rounded-md bg-muted p-3 text-xs">{JSON.stringify(ev.details, null, 2)}</pre>
                        </TableCell>
                      </TableRow>
                    )}
                  </Fragment>
                );
              })}
            </TableBody>
          </Table>
        </TableScroll>
      )}
      {next !== null && (
        <div className="flex justify-center">
          <Button type="button" variant="outline" disabled={loading} onClick={() => void load(applied, next)}>{loading ? "Loading..." : "Load more"}</Button>
        </div>
      )}
      <span className="sr-only" aria-live="polite">{error ? errorMessage(error) : `${rows.length} events shown`}</span>
    </div>
  );
}
