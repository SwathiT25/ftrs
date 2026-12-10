/** 90-day (3-month) raw granule retention tab in Night-light Data Hub. Nothing is deleted automatically: operators review dates > 90 days and decide per date or bulk whether to Keep or Delete raw granules. */
import { useState } from "react";
import { Check, RefreshCw, Trash2 } from "lucide-react";
import { Button, Dialog, DialogContent, DialogDescription, DialogHeader, DialogTitle, Table, TableBody, TableCell, TableHead, TableHeader, TableRow } from "@geoint/ui";
import { Badge, Card, ErrorNote, Spinner, TableScroll, useAction, useLoad, useNotice } from "@app/admin/ui";
import { decideAllRetention, decideRetention, fetchRetention } from "./api";
import { filterRetentionDates, retentionStatusMeta, sizeText } from "./hub-logic";
import { dayText, satLabel } from "./logic";

type PendingConfirm =
  | { kind: "single"; date: string; rawBytes: number; rawFiles: number }
  | { kind: "bulk"; count: number };

function Metric({ label, value, sub }: { label: string; value: string; sub: string }) {
  return (
    <div className="rounded-md border p-3">
      <p className="text-[11px] font-medium uppercase tracking-wide text-muted-foreground">{label}</p>
      <p className="mt-1 text-xl font-semibold tabular-nums">{value}</p>
      <p className="text-xs text-muted-foreground">{sub}</p>
    </div>
  );
}

export function NightRetentionTab() {
  const notice = useNotice();
  const act = useAction();
  const ret = useLoad(() => fetchRetention(90), [], 30_000);
  const [filter, setFilter] = useState<"pending" | "all">("all");
  const [confirm, setConfirm] = useState<PendingConfirm | null>(null);
  const d = ret.data;
  const rows = d ? filterRetentionDates(d.dates, filter) : [];
  const pendingCount = d?.metrics.pending ?? 0;

  const onDecide = async (date: string, action: "keep" | "delete") => {
    const r = await act.run(() => decideRetention(date, action, 90));
    if (r.ok) {
      ret.reload();
      notice.show(action === "keep" ? `${dayText(date)} marked Keep.` : `Removed ${r.value.deleted_now_files ?? 0} raw file(s) (${sizeText(r.value.freed_now_bytes ?? 0)}) for ${dayText(date)}.`);
    }
  };

  const onBulk = async (action: "keep" | "delete") => {
    const r = await act.run(() => decideAllRetention(action, 90));
    if (r.ok) {
      ret.reload();
      const n = r.value.affected_dates?.length ?? 0;
      notice.show(action === "keep" ? `Marked ${n} pending night(s) as Keep.` : `Removed ${r.value.deleted_now_files ?? 0} raw file(s) across ${n} night(s) (${sizeText(r.value.freed_now_bytes ?? 0)} freed).`);
    }
  };

  return (
    <div className="space-y-3">
      {notice.node}
      <ErrorNote error={act.error ?? ret.error} onRetry={ret.reload} />
      {ret.loading && !d && <Spinner />}
      {d && !d.configured && (
        <Card className="border-amber-500/40 bg-amber-500/5 p-3 text-xs text-muted-foreground">
          <code>INGEST_NIGHTLIGHT_DATA</code> is not configured in the ingestion service, so raw granule folders cannot be scanned yet.
        </Card>
      )}
      {d && (
        <>
          <div className="grid gap-3 sm:grid-cols-2 lg:grid-cols-4">
            <Metric label="Pending (> 90 d)" value={String(d.metrics.pending)} sub="nights waiting for decision" />
            <Metric label="Storage on disk" value={sizeText(d.metrics.total_bytes)} sub={`Raw ${sizeText(d.metrics.raw_bytes)} · GeoTIFF ${sizeText(d.metrics.processed_bytes)}`} />
            <Metric label="Kept nights" value={String(d.metrics.kept)} sub="protected from cleanup" />
            <Metric label="Freed so far" value={sizeText(d.metrics.freed_bytes)} sub="raw granules deleted" />
          </div>

          <div className="flex flex-wrap items-center justify-between gap-2 text-xs">
            <div className="flex items-center gap-1.5" role="group" aria-label="Retention filter">
              {([["all", `All dates (${d.dates.length})`], ["pending", `Pending > 90 d (${pendingCount})`]] as const).map(([k, lbl]) => (
                <button key={k} type="button" aria-pressed={filter === k} onClick={() => setFilter(k)}
                  className={`rounded-full border px-2.5 py-1 ${filter === k ? "bg-primary text-primary-foreground" : "hover:bg-accent"}`}>{lbl}</button>
              ))}
            </div>
            <div className="flex flex-wrap items-center gap-2">
              <Button variant="outline" size="sm" disabled={ret.loading || act.busy} onClick={() => ret.reload()}><RefreshCw className="me-1.5 h-3.5 w-3.5" aria-hidden="true" />Rescan</Button>
              <Button variant="outline" size="sm" disabled={!pendingCount || act.busy} onClick={() => void onBulk("keep")}><Check className="me-1.5 h-3.5 w-3.5" aria-hidden="true" />Keep all pending</Button>
              <Button variant="destructive" size="sm" disabled={!pendingCount || act.busy} onClick={() => setConfirm({ kind: "bulk", count: pendingCount })}><Trash2 className="me-1.5 h-3.5 w-3.5" aria-hidden="true" />Delete pending</Button>
            </div>
          </div>

          <p className="text-xs text-muted-foreground">
            Nothing is ever deleted automatically. Deleting removes only downloaded raw and screened NetCDF granules older than 90 days; finished nightly GeoTIFF products and region statistics remain in Fortress.
          </p>

          {rows.length === 0 ? (
            <p className="py-6 text-center text-sm text-muted-foreground">{filter === "pending" ? "No nights older than 90 days need review." : "No downloaded raw granules or nightly GeoTIFFs found."}</p>
          ) : (
            <div className="max-h-96 overflow-auto"><TableScroll><Table>
              <TableHeader><TableRow>
                <TableHead>Date</TableHead><TableHead className="text-right">Age</TableHead><TableHead>Satellites</TableHead>
                <TableHead className="text-right">Raw size</TableHead><TableHead className="text-right">Processed</TableHead>
                <TableHead>Status</TableHead><TableHead className="text-right">Action</TableHead>
              </TableRow></TableHeader>
              <TableBody>{rows.map((r) => {
                const st = retentionStatusMeta(r.status);
                return (
                  <TableRow key={r.date}>
                    <TableCell className="tabular-nums">{dayText(r.date)}</TableCell>
                    <TableCell className="text-right tabular-nums">{r.age_days} d</TableCell>
                    <TableCell className="text-xs">{r.satellites.length ? r.satellites.map(satLabel).join(" + ") : "-"}</TableCell>
                    <TableCell className="text-right tabular-nums">{r.raw_files > 0 ? `${sizeText(r.raw_bytes)} (${r.raw_files})` : "-"}</TableCell>
                    <TableCell className="text-right tabular-nums">{r.processed_files > 0 ? sizeText(r.processed_bytes) : "-"}</TableCell>
                    <TableCell><Badge tone={st.tone}>{st.label}</Badge></TableCell>
                    <TableCell className="text-right">
                      <div className="flex justify-end gap-1.5">
                        {r.raw_files > 0 && r.status !== "kept" && (
                          <Button variant="outline" size="sm" disabled={act.busy} onClick={() => void onDecide(r.date, "keep")}>Keep</Button>
                        )}
                        {r.raw_files > 0 && (
                          <Button variant="outline" size="sm" disabled={act.busy} onClick={() => setConfirm({ kind: "single", date: r.date, rawBytes: r.raw_bytes, rawFiles: r.raw_files })}>Delete</Button>
                        )}
                      </div>
                    </TableCell>
                  </TableRow>
                );
              })}</TableBody>
            </Table></TableScroll></div>
          )}
        </>
      )}

      {confirm && (
        <Dialog open onOpenChange={(o) => !o && setConfirm(null)}>
          <DialogContent>
            <DialogHeader>
              <DialogTitle>{confirm.kind === "bulk" ? `Delete raw granules for ${confirm.count} pending night(s)?` : `Delete raw granules for ${dayText(confirm.date)}?`}</DialogTitle>
              <DialogDescription>
                {confirm.kind === "bulk"
                  ? "This deletes raw and screened NetCDF granules for all dates older than 90 days that have not been marked Keep. Finished nightly GeoTIFFs and analytics remain untouched."
                  : `This deletes ${confirm.rawFiles} raw/screened granule file(s) (${sizeText(confirm.rawBytes)}) on ${dayText(confirm.date)}. Finished GeoTIFF outputs and region history are preserved.`}
              </DialogDescription>
            </DialogHeader>
            <div className="flex justify-end gap-2">
              <Button variant="outline" onClick={() => setConfirm(null)}>Cancel</Button>
              <Button variant="destructive" onClick={() => { const c = confirm; setConfirm(null); if (c.kind === "bulk") void onBulk("delete"); else void onDecide(c.date, "delete"); }}>
                <Trash2 className="me-1.5 h-4 w-4" aria-hidden="true" />Delete raw granules
              </Button>
            </div>
          </DialogContent>
        </Dialog>
      )}
    </div>
  );
}
