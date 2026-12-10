import { useEffect, useState } from "react";
import { Button } from "@geoint/ui";
import { AlertTriangle, CalendarClock, Download, ExternalLink, OctagonX, Play, RefreshCw, Save, Server, Terminal } from "lucide-react";
import { Badge, Card, EmptyState, ErrorNote, Section, Spinner, useAction, useLoad } from "@app/admin/ui";
import { downloadFile } from "./api";
import { openOnMap } from "./handoff";
import {
  fetchTileSyncAutosync,
  fetchTileSyncLogs,
  fetchTileSyncRegions,
  fetchTileSyncStatus,
  runTileSync,
  saveTileSyncAutosync,
  stopTileSync,
  tileSyncReportCsvUrl,
} from "./tilesyncApi";
import { autosyncCronExpr, autosyncHumanSummary, CONTINENT_REGIONS, CRON_PRESETS, DAYS_OF_WEEK, regionBadge } from "./tilesyncLogic";

/**
 * Administration tab for the integrated `osm_liveserver_nas` vector-tile replication
 * dashboard (:8094): live 5-stage Planetiler progress, 8-continent coverage, audit table,
 * logs, and on-demand run/stop controls behind GeoInt admin RBAC.
 */
export default function BasemapSyncTab({ onNotice }: { onNotice?: (msg: string) => void }) {
  const act = useAction();
  const [targetRegion, setTargetRegion] = useState("asia");
  const [showLogs, setShowLogs] = useState(false);
  const [fastPoll, setFastPoll] = useState(false);

  const status = useLoad(fetchTileSyncStatus, [], fastPoll ? 4_000 : 20_000);
  const regions = useLoad(fetchTileSyncRegions, [], fastPoll ? 6_000 : 30_000);
  const autosync = useLoad(fetchTileSyncAutosync, [], 60_000);
  const logs = useLoad(() => (showLogs ? fetchTileSyncLogs() : Promise.resolve(null)), [showLogs], fastPoll ? 4_000 : 30_000);

  const [schedEnabled, setSchedEnabled] = useState(false);
  const [schedCadence, setSchedCadence] = useState<"daily" | "weekly">("daily");
  const [schedTime, setSchedTime] = useState("22:00");
  const [schedDow, setSchedDow] = useState(0);
  const [schedRegion, setSchedRegion] = useState("asia");
  const [schedDirty, setSchedDirty] = useState(false);

  const asData = autosync.data;
  useEffect(() => {
    if (!asData || schedDirty) return;
    setSchedEnabled(asData.enabled);
    setSchedCadence(asData.cadence);
    setSchedTime(asData.time_ist);
    setSchedDow(asData.day_of_week);
    setSchedRegion(asData.region);
  }, [asData, schedDirty]);

  const st = status.data;
  const priority = (id: string) => (id === "asia" ? 0 : 1);
  const regList = [...(regions.data?.regions ?? [])].sort((a, b) => priority(a.id) - priority(b.id) || a.name.localeCompare(b.name));
  const running = Boolean(st?.pipeline_running);

  const fmtLastUpdated = (r: { end_time?: string | null; last_modified?: string | null; start_time?: string | null }) => {
    const raw = r.end_time || r.last_modified || r.start_time || "";
    if (!raw) return "Not updated yet";
    const d = new Date(raw);
    if (Number.isNaN(d.getTime())) return raw;
    const diffMs = Date.now() - d.getTime();
    const mins = Math.max(0, Math.round(diffMs / 60000));
    const rel = mins < 1 ? "just now" : mins < 60 ? `${mins} min ago` : mins < 1440 ? `${Math.round(mins / 60)} hr ago` : `${Math.round(mins / 1440)} days ago`;
    return `${d.toLocaleString()} (${rel})`;
  };

  useEffect(() => {
    setFastPoll(running);
  }, [running]);

  const reloadAll = () => {
    status.reload();
    regions.reload();
    autosync.reload();
    if (showLogs) logs.reload();
  };

  const saveSchedule = async () => {
    const r = await act.run(() =>
      saveTileSyncAutosync({
        enabled: schedEnabled,
        cadence: schedCadence,
        time_ist: schedTime,
        day_of_week: schedDow,
        region: schedRegion,
      })
    );
    if (r.ok) {
      setSchedDirty(false);
      autosync.reload();
      onNotice?.(
        r.value.enabled
          ? `Saved auto-sync schedule (${autosyncHumanSummary(r.value.cadence, r.value.time_ist, r.value.day_of_week)}).`
          : "Saved auto-sync schedule (paused)."
      );
    }
  };

  const triggerRun = async (reg = targetRegion) => {
    const r = await act.run(() => runTileSync(reg));
    if (r.ok) {
      onNotice?.(r.value.message || `Started basemap replication for "${reg}".`);
      window.setTimeout(reloadAll, 1500);
    }
  };

  const triggerStop = async () => {
    const r = await act.run(stopTileSync);
    if (r.ok) {
      onNotice?.(r.value.message || "Stopped active basemap replication.");
      window.setTimeout(reloadAll, 1500);
    }
  };

  const exportCsv = async () => {
    try {
      await downloadFile(tileSyncReportCsvUrl(), "osm_tilesync_report.csv");
    } catch (e) {
      onNotice?.(e instanceof Error ? e.message : "Could not download CSV report.");
    }
  };

  if (!st && status.loading) return <Spinner label="Loading basemap tile replication status…" />;

  const prog = st?.progress;
  const connected = Boolean(st?.connected);
  const snapshotMode = Boolean(st?.snapshot_mode || regions.data?.snapshot_mode);

  return (
    <div className="space-y-5">
      {!connected && (
        <div role="status" className="flex flex-wrap items-center gap-3 rounded-lg border bg-muted/30 p-3 text-sm">
          <Server className="h-4 w-4 shrink-0 text-muted-foreground" aria-hidden="true" />
          <div className="min-w-0 flex-1">
            <p className="font-medium text-foreground/90">
              {snapshotMode ? "Live tilesync offline — showing read-only snapshot data" : "Basemap tilesync dashboard unavailable"}
            </p>
            <p className="text-xs text-muted-foreground">
              {snapshotMode
                ? "Pipeline control and live logs are unavailable until the tilesync server is reachable."
                : "OSM basemap tiles are serving normally. Live Planetiler build status, logs, and pipeline controls will appear when the tilesync service is available."}
            </p>
          </div>
          <Button size="sm" variant="ghost" onClick={reloadAll}>
            <RefreshCw className="me-1.5 h-3.5 w-3.5" aria-hidden="true" />Retry
          </Button>
        </div>
      )}

      <ErrorNote error={act.error ?? status.error ?? regions.error} onRetry={reloadAll} />

      <div className="grid gap-3 sm:grid-cols-2 xl:grid-cols-4">
        <Card>
          <div className="p-3.5">
            <p className="text-xs uppercase tracking-wide text-muted-foreground">Pipeline & TileServer</p>
            <div className="mt-1 flex flex-wrap items-center gap-2">
              <Badge tone={running ? "info" : connected ? "ok" : "neutral"} icon={false}>{running ? "RUNNING" : connected ? "IDLE" : "OFFLINE"}</Badge>
              {st?.docker_tileserver && <Badge tone={st.docker_tileserver === "RUNNING" ? "ok" : "neutral"} icon={false}>Tiles: {st.docker_tileserver}</Badge>}
            </div>
            <p className="mt-1 text-xs text-muted-foreground">{st?.cron_status || "Schedule managed on host"}</p>
          </div>
        </Card>
        <Card>
          <div className="p-3.5">
            <p className="text-xs uppercase tracking-wide text-muted-foreground">24h Vector Tile Growth</p>
            <p className="mt-1 text-xl font-semibold tabular-nums">{st?.growth_summary?.increment_total || "--"}</p>
            <p className="mt-0.5 text-xs text-muted-foreground">Total archive: {st?.growth_summary?.curr_total || "--"}</p>
          </div>
        </Card>
        <Card>
          <div className="p-3.5">
            <p className="text-xs uppercase tracking-wide text-muted-foreground">Last Build Window</p>
            <p className="mt-1 text-xl font-semibold tabular-nums">{st?.pipeline_duration || "--"}</p>
            <p className="mt-0.5 truncate text-xs text-muted-foreground">{st?.pipeline_run_start ? `Started ${st.pipeline_run_start}` : "No recent run"}</p>
          </div>
        </Card>
        <Card>
          <div className="p-3.5">
            <p className="text-xs uppercase tracking-wide text-muted-foreground">NAS Storage</p>
            <p className="mt-1 text-xl font-semibold tabular-nums">{st?.nas_storage?.free || "--"} free</p>
            <p className="mt-0.5 text-xs text-muted-foreground">{st?.nas_storage ? `${st.nas_storage.used} / ${st.nas_storage.total} (${st.nas_storage.use_pct})` : "NAS stats unavailable"}</p>
          </div>
        </Card>
      </div>

      <Section
        title="Replication & report controls"
        description="Trigger an incremental geofabrik → osmium → Planetiler MBTiles sync on the tilesync host, or export telemetry."
      >
        <div className="flex flex-wrap items-center gap-2">
          <select
            aria-label="Target continent region"
            value={targetRegion}
            onChange={(e) => setTargetRegion(e.target.value)}
            disabled={!connected || act.busy}
            className="h-9 rounded-md border bg-background px-2.5 text-sm"
          >
            <option value="all">All 8 continents (sequential)</option>
            {CONTINENT_REGIONS.map((r) => (
              <option key={r.id} value={r.id}>{r.label}</option>
            ))}
          </select>
          <Button onClick={() => void triggerRun()} disabled={!connected || act.busy || running}>
            <Play className="me-1.5 h-4 w-4" aria-hidden="true" />Run update now
          </Button>
          {running && (
            <Button variant="outline" onClick={() => void triggerStop()} disabled={!connected || act.busy}>
              <OctagonX className="me-1.5 h-4 w-4" aria-hidden="true" />Stop active run
            </Button>
          )}
          <div className="ms-auto flex flex-wrap gap-2">
            <Button variant="outline" onClick={() => setShowLogs((v) => !v)} disabled={!connected}>
              <Terminal className="me-1.5 h-4 w-4" aria-hidden="true" />{showLogs ? "Hide logs" : "Build logs"}
            </Button>
            <Button variant="outline" onClick={() => void exportCsv()} disabled={!connected}>
              <Download className="me-1.5 h-4 w-4" aria-hidden="true" />CSV report
            </Button>
            <Button variant="outline" onClick={reloadAll}>
              <RefreshCw className="me-1.5 h-4 w-4" aria-hidden="true" />Refresh
            </Button>
          </div>
        </div>

        {running && prog && (
          <div className="mt-4 space-y-2 rounded-lg border bg-muted/30 p-3 text-sm">
            <div className="flex flex-wrap items-center justify-between gap-2">
              <span className="font-medium">
                Updating {prog.active_region_name || "region"} · Stage {prog.stage_index ?? 1}/5 ({prog.stage_name})
              </span>
              <span className="tabular-nums text-xs text-muted-foreground">
                {prog.completed_count}/{prog.total_count} regions · {prog.active_percent ?? 0}%
              </span>
            </div>
            <div className="h-2 overflow-hidden rounded-full bg-muted">
              <div className="h-full rounded-full bg-primary transition-all" style={{ width: `${Math.max(4, prog.active_percent ?? 0)}%` }} />
            </div>
            {prog.pipeline_steps?.length > 0 && (
              <div className="flex flex-wrap gap-2 pt-1 text-xs">
                {prog.pipeline_steps.map((s) => (
                  <Badge key={s.num} tone={s.status === "completed" ? "ok" : s.status === "active" ? "info" : "neutral"} icon={false}>
                    {s.num}. {s.name}
                  </Badge>
                ))}
              </div>
            )}
          </div>
        )}
      </Section>

      <Section
        title="Automated sync scheduler"
        description="Configure an IST schedule managed by GeoInt. Saving stores the schedule only and never triggers an immediate sync."
      >
        <div className="space-y-4">
          {asData?.host_conflict && (
            <div className="flex items-start gap-2 rounded-lg border border-amber-500/40 bg-amber-500/10 px-3 py-2 text-xs text-amber-200">
              <AlertTriangle className="mt-0.5 h-4 w-4 shrink-0 text-amber-400" aria-hidden="true" />
              <span>
                Upstream host crontab is also enabled ({asData.host_cron_status || "active"}). Disable one scheduler to avoid overlapping runs.
              </span>
            </div>
          )}

          <div className="flex flex-wrap items-center justify-between gap-3">
            <div className="flex items-center gap-2">
              <CalendarClock className="h-4 w-4 text-muted-foreground" aria-hidden="true" />
              <span className="text-sm font-medium">Scheduler state:</span>
              <Badge tone={schedEnabled ? "ok" : "neutral"} icon={false}>
                {schedEnabled ? "Enabled" : "Paused"}
              </Badge>
              {asData?.last_status && (
                <span className="text-xs text-muted-foreground">· Last: {asData.last_status}</span>
              )}
            </div>
            <Button
              type="button"
              variant={schedEnabled ? "outline" : "default"}
              size="sm"
              onClick={() => {
                setSchedEnabled((v) => !v);
                setSchedDirty(true);
              }}
              disabled={act.busy}
            >
              {schedEnabled ? "Pause schedule" : "Enable schedule"}
            </Button>
          </div>

          <div className="grid gap-3 md:grid-cols-4">
            <div className="space-y-1">
              <label className="text-xs font-medium text-muted-foreground">Cadence</label>
              <div className="flex gap-1.5">
                {(["daily", "weekly"] as const).map((c) => (
                  <Button
                    key={c}
                    type="button"
                    size="sm"
                    variant={schedCadence === c ? "default" : "outline"}
                    onClick={() => {
                      setSchedCadence(c);
                      setSchedDirty(true);
                    }}
                    disabled={act.busy}
                    className="flex-1 capitalize"
                  >
                    {c}
                  </Button>
                ))}
              </div>
            </div>

            {schedCadence === "weekly" && (
              <div className="space-y-1">
                <label htmlFor="autosync-dow" className="text-xs font-medium text-muted-foreground">Day of week</label>
                <select
                  id="autosync-dow"
                  value={schedDow}
                  onChange={(e) => {
                    setSchedDow(Number(e.target.value));
                    setSchedDirty(true);
                  }}
                  disabled={act.busy}
                  className="h-9 w-full rounded-md border bg-background px-2.5 text-sm"
                >
                  {DAYS_OF_WEEK.map((d) => (
                    <option key={d.value} value={d.value}>{d.label}</option>
                  ))}
                </select>
              </div>
            )}

            <div className="space-y-1">
              <label htmlFor="autosync-time" className="text-xs font-medium text-muted-foreground">Time (IST)</label>
              <input
                id="autosync-time"
                type="time"
                value={schedTime}
                onChange={(e) => {
                  setSchedTime(e.target.value);
                  setSchedDirty(true);
                }}
                disabled={act.busy}
                className="h-9 w-full rounded-md border bg-background px-2.5 text-sm tabular-nums"
              />
            </div>

            <div className="space-y-1">
              <label htmlFor="autosync-region" className="text-xs font-medium text-muted-foreground">Target continent</label>
              <select
                id="autosync-region"
                value={schedRegion}
                onChange={(e) => {
                  setSchedRegion(e.target.value);
                  setSchedDirty(true);
                }}
                disabled={act.busy}
                className="h-9 w-full rounded-md border bg-background px-2.5 text-sm"
              >
                <option value="all">All 8 continents</option>
                {CONTINENT_REGIONS.map((r) => (
                  <option key={r.id} value={r.id}>{r.label}</option>
                ))}
              </select>
            </div>
          </div>

          <div className="flex flex-wrap items-center gap-1.5">
            <span className="text-xs text-muted-foreground me-1">Off-peak presets:</span>
            {CRON_PRESETS.map((p) => (
              <Button
                key={p.time_ist}
                type="button"
                variant={schedTime === p.time_ist ? "default" : "outline"}
                size="sm"
                onClick={() => {
                  setSchedTime(p.time_ist);
                  setSchedDirty(true);
                }}
                disabled={act.busy}
                className="h-7 px-2 text-xs tabular-nums"
              >
                {p.label}
              </Button>
            ))}
          </div>

          <div className="flex flex-wrap items-center justify-between gap-2 rounded-lg border bg-muted/20 px-3 py-2 text-xs">
            <div className="space-y-0.5">
              <div>
                <span className="text-muted-foreground">Schedule: </span>
                <span className="font-medium">{autosyncHumanSummary(schedCadence, schedTime, schedDow)}</span>
                <span className="ms-2 font-mono text-muted-foreground">
                  ({autosyncCronExpr(schedCadence, schedTime, schedDow)})
                </span>
              </div>
              <div className="text-muted-foreground">
                {asData?.next_run_ist && !schedDirty
                  ? `Next scheduled run: ${new Date(asData.next_run_ist).toLocaleString()}`
                  : schedEnabled
                    ? "Save schedule to compute next run timestamp."
                    : "Scheduler paused — no automatic runs will be dispatched."}
              </div>
            </div>
            <Button onClick={() => void saveSchedule()} disabled={act.busy} size="sm">
              <Save className="me-1.5 h-3.5 w-3.5" aria-hidden="true" />
              Save schedule
            </Button>
          </div>
        </div>
      </Section>

      {showLogs && (
        <Section title="Live console & build logs" description={logs.data?.log_file ? `Log: ${logs.data.log_file}` : "Latest pipeline log stream"}>
          {logs.loading && !logs.data ? <Spinner /> : (
            <pre className="max-h-72 overflow-auto rounded-md border bg-slate-950 p-3 text-xs text-slate-200">
              {logs.data?.content || logs.data?.error || "No log lines yet."}
            </pre>
          )}
        </Section>
      )}

      <Section title="Worldwide coverage (8 continents)" description="Asia is the default priority region. Last updated times are shown in local time for clarity.">
        {regList.length === 0 ? (
          <EmptyState title="No regional telemetry" hint="Connect FORTRESS_OSM_TILESYNC_URL or verify osm_liveserver_nas snapshots." />
        ) : (
          <div className="grid gap-3 sm:grid-cols-2 xl:grid-cols-4">
            {regList.map((r) => {
              const badge = regionBadge(r);
              return (
                <Card key={r.id}>
                  <div className="space-y-2 p-3 text-sm">
                    <div className="flex items-center justify-between gap-2">
                      <h3 className="truncate font-semibold">{r.name}{r.id === "asia" ? <span className="ms-1.5 rounded bg-primary/15 px-1.5 py-0.5 text-[10px] font-medium text-primary">Priority</span> : null}</h3>
                      <Badge tone={badge.tone} icon={false}>{badge.text}</Badge>
                    </div>
                    <dl className="grid grid-cols-2 gap-x-2 gap-y-0.5 text-xs">
                      <dt className="text-muted-foreground">Last updated</dt>
                      <dd className="tabular-nums">{fmtLastUpdated(r)}</dd>
                      <dt className="text-muted-foreground">Sequence</dt>
                      <dd className="tabular-nums">{r.catchup_range}</dd>
                      <dt className="text-muted-foreground">MBTiles</dt>
                      <dd className="tabular-nums">{r.mbtiles_size} {r.increment_size && r.increment_size !== "--" ? `(${r.increment_size})` : ""}</dd>
                      <dt className="text-muted-foreground">Latest diff</dt>
                      <dd className="tabular-nums">{r.changes ? `${r.changes.total_formatted} edits` : r.diff_size}</dd>
                    </dl>
                    <div className="flex flex-wrap gap-1.5 pt-1">
                      {connected && (
                        <Button size="sm" variant="outline" disabled={act.busy || running} onClick={() => void triggerRun(r.id)}>
                          <Play className="me-1 h-3 w-3" aria-hidden="true" />Run
                        </Button>
                      )}
                      {r.map_url && (
                        <a href={r.map_url} target="_blank" rel="noreferrer" className="ms-auto inline-flex items-center gap-1 self-center text-xs text-primary hover:underline">
                          Tiles <ExternalLink className="h-3 w-3" aria-hidden="true" />
                        </a>
                      )}
                    </div>
                  </div>
                </Card>
              );
            })}
          </div>
        )}
      </Section>

      {regList.length > 0 && (
        <Section title="Execution timeline & increment audit" description="Latest run timing, diff payload size, and MBTiles growth per continent.">
          <div className="overflow-x-auto rounded-md border">
            <table className="w-full text-start text-xs">
              <thead className="border-b bg-muted/40 text-muted-foreground">
                <tr>
                  <th className="px-3 py-2 text-start font-medium">Region</th>
                  <th className="px-3 py-2 text-start font-medium">Last updated</th>
                  <th className="px-3 py-2 text-start font-medium">Duration</th>
                  <th className="px-3 py-2 text-start font-medium">Diff</th>
                  <th className="px-3 py-2 text-start font-medium">Growth</th>
                  <th className="px-3 py-2 text-start font-medium">MBTiles</th>
                  <th className="px-3 py-2 text-start font-medium">Status</th>
                </tr>
              </thead>
              <tbody className="divide-y">
                {regList.map((r) => (
                  <tr key={r.id} className="hover:bg-muted/30">
                    <td className="px-3 py-2 font-medium">{r.name}{r.id === "asia" ? <span className="ms-1.5 rounded bg-primary/15 px-1.5 py-0.5 text-[10px] font-medium text-primary">Priority</span> : null}</td>
                    <td className="px-3 py-2 tabular-nums text-muted-foreground">{fmtLastUpdated(r)}</td>
                    <td className="px-3 py-2 tabular-nums">{r.duration}</td>
                    <td className="px-3 py-2 tabular-nums">{r.diff_size}</td>
                    <td className="px-3 py-2 tabular-nums">{r.increment_size}</td>
                    <td className="px-3 py-2 tabular-nums">{r.mbtiles_size}</td>
                    <td className="px-3 py-2"><Badge tone={r.run_status === "COMPLETED" || r.run_status === "UP_TO_DATE" ? "ok" : r.run_status === "SNAPSHOT" ? "info" : "neutral"} icon={false}>{r.run_status}</Badge></td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        </Section>
      )}
    </div>
  );
}
