import { useCallback, useState } from "react";
import { formatDate, formatDateTime, formatDatesInText } from "@app/lib/date-format";
import { Button, Dialog, DialogContent, DialogDescription, DialogHeader, DialogTitle } from "@geoint/ui";
import { ChevronDown, ChevronUp, Database, RefreshCw, ShieldCheck, Wifi } from "lucide-react";
import { accessApi } from "@app/access/client";
import type { SecurityInfo, SystemInfo } from "@app/access/types";
import { Badge, Card, ErrorNote, Section, Spinner, Time, useLoad, useNotice } from "@app/admin/ui";
import { call } from "../../../lib/api";
import { fetchFortressPreingestState, fetchFortressPreingestStatus, syncFortressPreingested, type FortressPreingestState, type FortressPreingestSyncStatus } from "../../../lib/fortress";

type ScanStatus = {
  enabled: boolean;
  current_run: { run: { status: string; stage?: string | null; progress_percent?: number | null; current_message?: string | null }; items?: unknown[] } | null;
  last_run: { status: string; finished_at_utc?: string | null; total_locations?: number; succeeded_locations?: number; failed_locations?: number; skipped_locations?: number; alert_count?: number; error_summary?: string | null; current_message?: string | null } | null;
  queued_runs: number;
  scheduler: { paused: boolean; last_heartbeat_utc?: string | null } | null;
};
type IngestStatus = { enabled: boolean; local_time: string; timezone: string; running: boolean; last: { status: string; message?: string | null; finished_at_utc?: string | null; failed_places?: number; ingested_places?: number } | null };
type DataSummary = { places: { total: number; up_to_date: number; this_week: number; older: number; never: number }; pictures: { stored: number; newest: string | null }; nas_ok: boolean; health: { name: string; ok: boolean; detail: string }[] };
type Preingest = FortressPreingestState;
type FortressSettings = { enabled: boolean; local_time: string; timezone: string; alert_enabled: boolean; recipient_emails?: string | null; planet_api_key_configured: boolean; planet_plan_id_configured: boolean };
type Snapshot = { system: SystemInfo; security: SecurityInfo; scan: ScanStatus; ingest: IngestStatus; data: DataSummary; preingest: Preingest; settings: FortressSettings };

const tone = (ok: boolean): "ok" | "warn" | "bad" => (ok ? "ok" : "warn");
const runLabel = (status?: string | null) => status === "completed" ? "Completed" : status === "completed_with_errors" ? "Completed with errors" : status === "running" ? "Running" : status === "queued" ? "Queued" : status === "cancelled" ? "Cancelled" : status || "No run yet";

export default function OperationsDashboardPage() {
  const load = useLoad<Snapshot>(async () => {
    const [system, security, scan, ingest, data, preingest, settings] = await Promise.all([
      accessApi.system(),
      accessApi.security(),
      call<ScanStatus>("/fortress/scan/status"),
      call<IngestStatus>("/fortress/ingest/status"),
      call<DataSummary>("/fortress/data/summary"),
      call<Preingest>("/fortress/preingest/status"),
      call<FortressSettings>("/fortress/settings"),
    ]);
    return { system, security, scan, ingest, data, preingest, settings };
  }, [], 15_000);

  const reload = useCallback(() => load.reload(), [load.reload]);
  const d = load.data;
  const last = d?.scan.last_run;
  
  // Sync Modal State
  const [showSyncModal, setShowSyncModal] = useState(false);
  const [sync, setSync] = useState<FortressPreingestSyncStatus | { status: string; progress_percent?: number; message?: string | null; error?: string | null; imagery?: number; changes?: number } | null>(null);
  const [syncing, setSyncing] = useState(false);
  const notice = useNotice();

  const startSync = async () => {
    setSyncing(true);
    try {
      const r = await syncFortressPreingested();
      setSync({ status: "running", progress_percent: 0, message: "Starting sync..." });
      // Poll for sync status
      const poll = async () => {
        try {
          const status = await fetchFortressPreingestStatus(r.job_id);
          setSync(status);
          if (status.status === "completed" || status.status === "failed") {
            setSyncing(false);
            if (status.status === "completed") {
              notice.show(`Sync completed: ${status.imagery || 0} images, ${status.changes || 0} changes`);
            }
            return;
          }
          setTimeout(poll, 2000);
        } catch (e) {
          setSyncing(false);
          setSync({ status: "failed", error: "Failed to fetch sync status" });
        }
      };
      setTimeout(poll, 2000);
    } catch (e) {
      setSyncing(false);
      setSync({ status: "failed", error: e instanceof Error ? e.message : "Failed to start sync" });
    }
  };

  return (
    <div className="space-y-6">
      <div className="flex flex-wrap items-start justify-between gap-2"><div><h2 className="text-lg font-semibold">Operations</h2><p className="mt-1 text-sm text-muted-foreground">Scan readiness, picture freshness, ingestion and the historical catalog. Refreshes by itself.</p></div><Button variant="outline" size="sm" onClick={reload} disabled={load.loading}><RefreshCw className={`me-2 h-4 w-4 ${load.loading ? "animate-spin" : ""}`} aria-hidden="true" />Refresh</Button></div>
      <ErrorNote error={load.error} onRetry={reload} />
      {!d && load.loading && <Spinner />}
      {d && <>
        <div className="grid gap-3 sm:grid-cols-3">
          <Card><p className="text-sm text-muted-foreground">Monitored sectors</p><p className="mt-1 text-2xl font-semibold">{d.data.places.total}</p><p className="text-xs text-muted-foreground">{d.data.places.older} older than seven days</p></Card>
          <Card><p className="text-sm text-muted-foreground">Pictures stored</p><p className="mt-1 text-2xl font-semibold">{d.data.pictures.stored.toLocaleString("en-IN")}</p><p className="text-xs text-muted-foreground">Newest: {d.data.pictures.newest ? formatDate(d.data.pictures.newest) : "none"}</p></Card>
          <Card><p className="text-sm text-muted-foreground">Automatic scan</p><p className="mt-1"><Badge tone={d.scan.enabled ? "ok" : "neutral"}>{d.scan.enabled ? "On" : "Off"}</Badge></p><p className="text-xs text-muted-foreground">{d.scan.scheduler?.paused ? "Scheduled scans paused" : "Scheduler running"}</p><p className="mt-1 text-xs text-muted-foreground">Pausing the scheduler stops future scheduled runs; a scan already in progress continues.</p></Card>
        </div>

        <Section title="Scan and ingestion" description="The latest persisted state, including failures that need operator action.">
          <div className="grid gap-3 lg:grid-cols-2">
            {/* Change-detection scan - Cleaner design */}
            <Card className="space-y-3">
              <div className="flex items-center justify-between gap-2">
                <div className="flex-1 min-w-0">
                  <h3 className="font-medium truncate">Change-detection scan</h3>
                  <div className="flex items-baseline gap-2">
                    <Badge tone={d.scan.current_run?.run.status === "running" ? "info" : (last?.status === "completed" || last?.status === "completed_with_errors") ? "ok" : "neutral"}>
                      {d.scan.current_run?.run.status === "running" ? "Running" : (last?.status === "completed_with_errors" ? "Scan completed" : runLabel(last?.status))}
                    </Badge>
                    {last?.status === "completed_with_errors" && (last.failed_locations ?? 0) > 0 && (
                      <span className="text-xs text-muted-foreground">
                        {last.failed_locations} awaiting imagery
                      </span>
                    )}
                  </div>
                </div>
              </div>
              <p className="text-sm text-muted-foreground">
                {d.scan.current_run 
                  ? `${d.scan.current_run.run.stage || "Working"} · ${d.scan.current_run.run.progress_percent ?? 0}%`
                  : last 
                    ? `${last.succeeded_locations ?? 0} analyzed · ${(last.failed_locations ?? 0) + (last.skipped_locations ?? 0)} pending new imagery`
                    : "No scan has run yet."}
              </p>
              {last?.finished_at_utc && <p className="text-xs text-muted-foreground">Last completed on {formatDateTime(last.finished_at_utc)}</p>}
              {last?.current_message && last.status !== "cancelled" && last.status !== "completed" && (
                <p className="text-xs text-muted-foreground">{formatDatesInText(last.current_message)}</p>
              )}
            </Card>
            
            {/* Picture check - Cleaner design */}
            <Card className="space-y-2">
              <div className="flex items-center justify-between gap-2">
                <h3 className="font-medium">Picture check (Data Store)</h3>
                <Badge tone={d.ingest.last?.status === "failed" ? "bad" : d.ingest.last?.status === "completed" ? "ok" : "neutral"}>
                  {d.ingest.last?.status === "failed" ? "Last check failed" : d.ingest.last?.status === "completed" ? "Last check passed" : "Not run yet"}
                </Badge>
              </div>
              <p className="text-sm text-muted-foreground">
                {d.ingest.last?.message ? formatDatesInText(d.ingest.last.message) : "No picture check has run yet."}
              </p>
              <p className="text-xs text-muted-foreground">
                Automatic daily check: {d.ingest.enabled ? `on, at ${d.ingest.local_time}` : "off (manual mode; configure under Data › Picture check)"}. 
              </p>
              {d.ingest.last?.finished_at_utc && <p className="text-xs text-muted-foreground">Last completed on {formatDateTime(d.ingest.last.finished_at_utc)}</p>}
            </Card>
          </div>
        </Section>

        <Section title="Data and provider readiness">
          <div className="grid gap-3 sm:grid-cols-2 lg:grid-cols-4">
            <Card className="space-y-2">
              <Wifi className="mb-2 h-5 w-5 text-cyan-600" aria-hidden="true" />
              <p className="font-medium">Data Store</p>
              <Badge tone={tone(d.data.nas_ok)}>{d.data.nas_ok ? "Readable" : "Unavailable"}</Badge>
            </Card>
            
            {/* Historical catalog - Clickable */}
            <Card className="space-y-2">
              <Database className="mb-2 h-5 w-5 text-blue-600" aria-hidden="true" />
              <div className="flex items-center justify-between">
                <div className="min-w-0">
                  <p className="font-medium truncate">Historical catalog</p>
                  <div className="flex items-baseline gap-2 mt-1">
                    <span className="text-xl font-semibold">{d.preingest.historical_imagery.toLocaleString("en-IN")}</span>
                    <span className="text-xs text-muted-foreground">imagery</span>
                  </div>
                  <div className="flex items-baseline gap-2">
                    <span className="text-xl font-semibold">{d.preingest.historical_changes.toLocaleString("en-IN")}</span>
                    <span className="text-xs text-muted-foreground">changes</span>
                  </div>
                </div>
                <button
                  type="button"
                  className="cursor-pointer bg-transparent border-0 p-0 text-start inline-flex"
                  onClick={() => d.preingest.needs_sync && setShowSyncModal(true)}
                  disabled={!d.preingest.needs_sync}
                >
                  <Badge tone={tone(!d.preingest.needs_sync)}>
                    {d.preingest.needs_sync ? (d.preingest.latest?.status === "failed" ? "Sync failed" : "Sync needed") : "Current"}
                  </Badge>
                </button>
              </div>
            </Card>
            
            <Card className="space-y-2">
              <ShieldCheck className="mb-2 h-5 w-5 text-emerald-600" aria-hidden="true" />
              <p className="font-medium">Access protection</p>
              <p className="text-sm text-muted-foreground">Mode: {d.security.mode}</p>
              <Badge tone={tone(d.security.mode === "enforce" && d.security.protect_core_gis)}>
                {d.security.mode === "enforce" ? "Enforced" : "Review policy"}
              </Badge>
            </Card>
            
            <Card className="space-y-2">
              <p className="font-medium">Provider credentials</p>
              <p className="text-sm text-muted-foreground">Planet plan: {d.settings.planet_plan_id_configured ? "configured" : "missing"}</p>
              <p className="text-sm text-muted-foreground">Planet key: {d.settings.planet_api_key_configured ? "configured" : "missing"}</p>
            </Card>
          </div>
        </Section>

        {/* Sync Progress Modal */}
        <Dialog open={showSyncModal} onOpenChange={(o) => { setShowSyncModal(o); if (!o) setSync(null); }}>
          <DialogContent className="sm:max-w-md">
            <DialogHeader>
              <DialogTitle>Historical Catalog Sync</DialogTitle>
              <DialogDescription>
                {d.preingest.needs_sync ? "New older pictures were found on the storage drive." : "The catalog is up to date."}
              </DialogDescription>
            </DialogHeader>
            
            <div className="space-y-4">
              <div className="space-y-2">
                <p className="text-sm">
                  <span className="font-medium">Imagery:</span> {d.preingest.historical_imagery.toLocaleString()}
                </p>
                <p className="text-sm">
                  <span className="font-medium">Changes:</span> {d.preingest.historical_changes.toLocaleString()}
                </p>
              </div>
              
              {d.preingest.needs_sync && (
                <Button onClick={startSync} disabled={syncing}>
                  {syncing ? (
                    <>
                      <RefreshCw className="mr-2 h-4 w-4 animate-spin" />
                      Syncing...
                    </>
                  ) : (
                    "Update catalog now"
                  )}
                </Button>
              )}
              
              {sync && (
                <div className="p-3 bg-muted/50 rounded-md">
                  <div className="flex justify-between mb-1">
                    <span className="text-sm font-medium">Progress</span>
                    <span className="text-sm">{Math.round(Number(sync.progress_percent ?? 0))}%</span>
                  </div>
                  <div className="h-2 overflow-hidden rounded-full bg-muted">
                    <div 
                      className="h-full bg-primary transition-all"
                      style={{ width: `${Math.round(Number(sync.progress_percent ?? 0))}%` }}
                    />
                  </div>
                  <p className="text-xs text-muted-foreground mt-2">
                    {sync.message ?? sync.status ?? "Working..."}
                  </p>
                  {sync.error && <p className="text-xs text-destructive mt-1">{sync.error}</p>}
                </div>
              )}
            </div>
          </DialogContent>
        </Dialog>

      </>}
    </div>
  );
}
