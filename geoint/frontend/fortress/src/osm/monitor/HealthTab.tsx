import { Badge, Card, EmptyState, ErrorNote, Section, Spinner, Time, useLoad } from "@app/admin/ui";
import { CheckCircle2, CircleAlert, Clock, Info, XCircle } from "lucide-react";
import { fetchHealth, type Health, type Status } from "./api";
import { STAGE_WORD, secondsText } from "./logic";
import RunProgress from "./RunProgress";
import { fetchTileSyncRegions, fetchTileSyncStatus } from "./tilesyncApi";
import { ago } from "../osm";

const ICON: Record<Status, { Icon: typeof Info; cls: string }> = {
  ok: { Icon: CheckCircle2, cls: "text-emerald-600 dark:text-emerald-400" }, info: { Icon: Info, cls: "text-primary" }, none: { Icon: Clock, cls: "text-muted-foreground" },
  warn: { Icon: CircleAlert, cls: "text-amber-600 dark:text-amber-400" }, fail: { Icon: XCircle, cls: "text-destructive" },
};
const DOT: Record<Status, string> = { ok: "bg-emerald-500", info: "bg-primary", none: "bg-slate-400", warn: "bg-amber-500", fail: "bg-destructive" };
const REGION_WORD: Record<Status, string> = { ok: "OK", info: "Info", none: "Not read yet", warn: "Stale", fail: "Failed" };
const RUN_TONE = (st: string) => (st === "ok" || st === "idle" ? "ok" : st === "failed" ? "bad" : "warn") as "ok" | "bad" | "warn";
const RUN_BAR = (st: string) => (st === "ok" || st === "idle" ? "bg-emerald-500" : st === "failed" ? "bg-destructive" : "bg-amber-500");
const STAGE_TONE: Record<string, string> = { ok: "text-emerald-600 dark:text-emerald-400", failed: "text-destructive", skipped: "text-muted-foreground", stopped: "text-amber-600 dark:text-amber-400" };

/** Is the monitor really working? A running check first (with its progress), then one verdict with its reasons, the checks behind it, the collector, the recent runs and every watched region. */
export default function HealthTab({ health, onStop, busy = false }: { health?: Health | null; onStop?: () => void; busy?: boolean }) {
  const own = useLoad(fetchHealth, [], health ? 3_600_000 : 30_000);
  const tileStatus = useLoad(fetchTileSyncStatus, [], 60_000);
  const tileRegions = useLoad(fetchTileSyncRegions, [], 60_000);
  const h = health ?? own.data;
  if (!h) return own.error ? <ErrorNote error={own.error} onRetry={own.reload} /> : <Spinner />;
  const o = h.overall, col = h.collector;
  const longest = Math.max(1, ...h.recent_runs.map((r) => r.seconds ?? 0));
  const ts = tileStatus.data;
  const asiaRegion = (tileRegions.data?.regions ?? []).find((r) => r.id === "asia");
  return (
    <div className="space-y-5">
      {col.connected && col.active && <RunProgress active={col.active} onStop={onStop} busy={busy} />}
      {col.connected && !col.active && !!col.failure_streak && col.retry_at && (
        <p role="status" className="rounded-md border border-amber-400/50 bg-amber-50 p-3 text-sm dark:bg-amber-950/30">
          The last {col.failure_streak === 1 ? "check" : `${col.failure_streak} checks`} did not finish. The collector tries again by itself {new Date(col.retry_at).getTime() > Date.now() ? `at ${new Date(col.retry_at).toLocaleTimeString()}` : "now"}; it does not wait for tomorrow. Nothing is lost: every retry reads from the last good check.
        </p>
      )}

      <div className="grid gap-5 xl:grid-cols-[minmax(0,3fr)_minmax(0,2fr)]">
        <Card>
          <div className="flex flex-wrap items-center gap-4 p-4">
            <span className={`h-3.5 w-3.5 shrink-0 rounded-full ${DOT[o.status]}`} aria-hidden="true" />
            <div className="min-w-0 flex-1">
              <h2 className="text-base font-semibold">{o.headline}</h2>
              <p className="text-sm text-muted-foreground">{o.reasons.length ? o.reasons.join("  ·  ") : "The collector, the schedule, every watched region and the stored data are all in order."}</p>
            </div>
            <div className="flex flex-wrap gap-1.5">
              <Badge tone="ok" icon={false}>{o.counts.ok ?? 0} OK</Badge>
              {!!o.counts.warn && <Badge tone="warn" icon={false}>{o.counts.warn} warning{o.counts.warn === 1 ? "" : "s"}</Badge>}
              {!!o.counts.fail && <Badge tone="bad" icon={false}>{o.counts.fail} problem{o.counts.fail === 1 ? "" : "s"}</Badge>}
              {!!o.counts.none && <Badge tone="neutral" icon={false}>{o.counts.none} waiting</Badge>}
            </div>
          </div>
          <ul className="divide-y border-t">
            {h.checks.map((k) => {
              const { Icon, cls } = ICON[k.status];
              return (
                <li key={k.id} className="grid grid-cols-[1.25rem_minmax(8rem,13rem)_1fr] items-start gap-3 px-4 py-2.5 text-sm">
                  <Icon className={`mt-0.5 h-4 w-4 ${cls}`} aria-label={k.status} />
                  <span className="font-medium">{k.name}</span>
                  <span>{k.detail}{k.hint && <span className="block text-xs text-muted-foreground">→ {k.hint}</span>}</span>
                </li>
              );
            })}
          </ul>
        </Card>

        <div className="space-y-5">
          <Section title="Collector" description="The part that reads OpenStreetMap (its own container).">
            <dl className="grid grid-cols-[auto_1fr] gap-x-6 gap-y-2 text-sm">
              <dt className="text-muted-foreground">Connection</dt><dd className={col.connected ? "text-emerald-600 dark:text-emerald-400" : "text-destructive"}>{col.connected ? "Connected" : "Not reachable"}</dd>
              {!col.connected && <><dt className="text-muted-foreground">Why</dt><dd>{col.error}</dd></>}
              {col.connected && <>
                <dt className="text-muted-foreground">State</dt><dd>{col.running ? "Running a check now" : col.paused ? "Schedule paused" : "Idle, on schedule"}</dd>
                <dt className="text-muted-foreground">Schedule</dt><dd>{col.schedule ?? "-"}</dd>
                <dt className="text-muted-foreground">Last good check</dt><dd><Time iso={col.last_success} relative fallback="never" /></dd>
                <dt className="text-muted-foreground">Next check</dt><dd>{col.next_run && !["due now", "on request"].includes(col.next_run) ? <Time iso={col.next_run} relative /> : col.next_run ?? "-"}</dd>
              </>}
            </dl>
          </Section>
          <Section title="Recent runs" description="The last checks, newest first; the bar is how long each took.">
            {h.recent_runs.length === 0 ? <EmptyState title="No run yet" hint="Press Scan now." /> : (
              <ul className="space-y-2">
                {h.recent_runs.map((r) => (
                  <li key={r.run_id} className="rounded-md border p-2 text-sm">
                    <div className="flex items-center gap-2"><span className="text-muted-foreground">#{r.run_id}</span><Badge tone={RUN_TONE(r.status)} icon={false}>{r.status}</Badge>
                      <span className="ms-auto text-xs text-muted-foreground">{r.started_at ? ago(r.started_at) : ""}</span></div>
                    <div className="mt-1.5 flex items-center gap-2"><div className="h-1.5 flex-1 overflow-hidden rounded-full bg-muted" aria-hidden="true"><div className={`h-full rounded-full ${RUN_BAR(r.status)}`} style={{ width: `${Math.max(3, ((r.seconds ?? 0) / longest) * 100)}%` }} /></div>
                      <span className="w-14 text-end text-xs tabular-nums text-muted-foreground">{secondsText(r.seconds)}</span></div>
                    <p className="mt-1 text-xs text-muted-foreground">{r.rows_in.toLocaleString()} found · {r.rows_out.toLocaleString()} stored</p>
                    {r.error && <p className={`text-xs ${r.status === "interrupted" ? "text-amber-600 dark:text-amber-400" : "text-destructive"}`}>{r.error}</p>}
                    {!!r.stages?.length && (
                      <details className="mt-1 text-xs"><summary className="cursor-pointer text-muted-foreground">Steps</summary>
                        <ol className="mt-1 space-y-0.5">{r.stages.map((g) => <li key={g.stage} className="flex gap-2"><span className={`w-14 shrink-0 ${STAGE_TONE[g.status] ?? ""}`}>{g.status}</span><span className="flex-1">{STAGE_WORD[g.stage] ?? g.stage}{g.error ? <span className="block text-destructive">{g.error}</span> : null}</span><span className="text-muted-foreground">{secondsText(g.seconds)}</span></li>)}</ol>
                      </details>
                    )}
                  </li>
                ))}
              </ul>
            )}
          </Section>
        </div>
      </div>

      <Section title="Watched areas" description={`Every watched area, and when it was last read (it is read at least every ${h.poll_hours} hours).`}>
        <div className="grid gap-3 sm:grid-cols-2 xl:grid-cols-4">
          {Object.entries(h.regions).map(([name, r]) => (
            <Card key={name}>
              <div className="space-y-2 p-3 text-sm">
                <div className="flex items-center justify-between gap-2"><h3 className="truncate font-medium" title={name}>{name}</h3><Badge tone={r.status === "ok" ? "ok" : r.status === "fail" ? "bad" : r.status === "warn" ? "warn" : "neutral"} icon={false}>{r.paused ? "Paused" : REGION_WORD[r.status]}</Badge></div>
                <p className="text-xs text-muted-foreground">{r.reason}</p>
                <dl className="grid grid-cols-2 gap-x-3 gap-y-0.5 text-xs"><dt className="text-muted-foreground">Stored edits</dt><dd>{r.edits.toLocaleString()}</dd><dt className="text-muted-foreground">Without position</dt><dd>{r.no_coords}</dd><dt className="text-muted-foreground">Unnamed</dt><dd>{r.no_name}</dd><dt className="text-muted-foreground">Latest edit</dt><dd>{r.latest_edit ? ago(r.latest_edit) : "none"}</dd></dl>
              </div>
            </Card>
          ))}
        </div>
      </Section>

      {(ts || asiaRegion) && (
        <Section title="Basemap tile replication" description="Offline vector-tile build pipeline (`osm_liveserver_nas`).">
          <div className="flex flex-wrap items-center gap-4 text-sm">
            <Badge tone={ts?.connected ? "ok" : ts?.snapshot_mode ? "info" : "neutral"} icon={false}>
              {ts?.connected ? (ts.pipeline_running ? "Updating tiles" : "Tilesync connected") : ts?.snapshot_mode ? "Snapshot mode" : "Tilesync offline"}
            </Badge>
            {asiaRegion && (
              <span className="text-xs text-muted-foreground">
                Asia tiles: <b className="text-foreground">{asiaRegion.catchup_range}</b> · {asiaRegion.catchup_desc}
              </span>
            )}
            {ts?.growth_summary?.increment_total && ts.growth_summary.increment_total !== "--" && (
              <span className="text-xs text-muted-foreground">
                24h growth: <b className="text-foreground">{ts.growth_summary.increment_total}</b>
              </span>
            )}
          </div>
        </Section>
      )}
    </div>
  );
}
