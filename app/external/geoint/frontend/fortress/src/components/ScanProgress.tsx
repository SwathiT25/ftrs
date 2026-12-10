import { useEffect, useMemo, useState } from "react";
import { formatDatesInText } from "@app/lib/date-format";
import { useOptionalSession } from "@app/access/SessionContext";
import { Button } from "@geoint/ui";
import { ChevronDown, ChevronUp, X } from "lucide-react";
import { askConfirm } from "@app/lib/confirm-ask";
import { elapsedText } from "../lib/scan-time";
import { cancelScanRun, pauseScanRun, resumeScanRun, fetchFortressScanStatus, SCAN_STARTED_EVENT, type FortressScanItemProgress, type FortressScanStatus } from "../lib/fortress";

export const value = (run: Record<string, unknown> | null | undefined, key: string): string => String(run?.[key] ?? "");

export function percent(run: Record<string, unknown> | null | undefined): number {
  const raw = Number(run?.progress_percent ?? 0);
  if (Number.isNaN(raw)) return 0;
  return Math.max(0, Math.min(100, raw));            // +Infinity is "done" (100), -Infinity is "not started" (0)
}

function elapsed(item: FortressScanItemProgress): string {
  return elapsedText(item.started_at_utc, item.finished_at_utc);
}

export function ItemProgress({ item }: { item: FortressScanItemProgress }) {
  const itemPercent = Math.max(0, Math.min(100, Number(item.progress_percent ?? 0)));
  return (
    <div className="space-y-1 border-t px-3 py-2 first:border-t-0">
      <div className="flex items-center justify-between gap-2 text-xs">
        <span className="truncate font-medium">{item.location_name || `Place ${item.location_id}`}</span>
        <span className="shrink-0 text-muted-foreground">{itemPercent.toFixed(0)}%</span>
      </div>
      <div className="h-1.5 overflow-hidden rounded-full bg-muted"><div className="h-full bg-primary transition-all" style={{ width: `${itemPercent}%` }} /></div>
      <p className="truncate text-[11px] text-muted-foreground">{formatDatesInText(item.message || item.stage || item.status)}{elapsed(item) ? ` · ${elapsed(item)}` : ""}</p>
    </div>
  );
}

// One shared poll for the whole page: every component that shows the scan status listens to the same request, however many there are.
const listeners = new Set<(s: FortressScanStatus | null) => void>();
let latest: FortressScanStatus | null = null;
let pollTimer = 0;
let polling = false;

function isOffline(): boolean {
  return typeof navigator !== "undefined" && navigator.onLine === false;
}

async function pollOnce(failures: number, fastMs: number): Promise<void> {
  let busy = false;
  let failed = failures;
  if (isOffline()) {
    // No point hammering a host we cannot reach; wait quietly and try again
    // when the browser reports it is back online (or on the next timer).
    failed = 0;
  } else {
    try {
      latest = await fetchFortressScanStatus();
      busy = Boolean(latest?.current_run);
      failed = 0;
      listeners.forEach((cb) => cb(latest));
    } catch { failed += 1; }
  }
  if (!polling) return;
  // Quick while something is queued or running, slow (6 s) when idle, and slower still after failures (a restarting server is not hammered).
  const wait = failed > 0 ? Math.min(60_000, 15_000 * failed) : busy ? fastMs : 6_000;
  pollTimer = window.setTimeout(() => void pollOnce(failed, fastMs), wait);
}

/** Ask for the status again right now (after a cancel or resume), instead of waiting for the next poll. */
export function refreshScanStatusNow(): void {
  if (!polling) return;
  window.clearTimeout(pollTimer);
  void pollOnce(0, 2500);
}

/** The live scan status, shared by every listener on the page. */
export function useScanStatus(fastMs = 2500): FortressScanStatus | null {
  const [status, setStatus] = useState<FortressScanStatus | null>(latest);
  useEffect(() => {
    listeners.add(setStatus);
    if (latest) setStatus(latest);
    if (!polling) { polling = true; void pollOnce(0, fastMs); }
    const onStarted = () => { refreshScanStatusNow(); window.setTimeout(refreshScanStatusNow, 1200); };     // a scan was just queued: show it now
    const onOnline = () => refreshScanStatusNow();                                                         // connectivity came back: catch up at once
    window.addEventListener(SCAN_STARTED_EVENT, onStarted);
    window.addEventListener("online", onOnline);
    return () => {
      window.removeEventListener(SCAN_STARTED_EVENT, onStarted);
      window.removeEventListener("online", onOnline);
      listeners.delete(setStatus);
      if (listeners.size === 0) { polling = false; window.clearTimeout(pollTimer); }
    };
  }, [fastMs]);
  return status;
}

function useCanControlScans(): boolean {
  const session = useOptionalSession();
  return session ? session.session.roles.some((role) => role === "customer_admin" || role === "platform_admin") : true;
}

/** Pause, resume, or cancel an active scan. The server applies controls at safe checkpoints. */
export function CancelScanButton({ run }: { run: Record<string, unknown> }) {
  const allowed = useCanControlScans();
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  if (!allowed) return null;
  const message = String(run.current_message ?? "");
  const stopping = /^Cancelling/i.test(message);
  const pausing = /^Pausing/i.test(message);
  const paused = /^Paused/i.test(message);
  const togglePause = async () => {
    setBusy(true); setError(null);
    try {
      if (paused) await resumeScanRun(String(run.run_id));
      else await pauseScanRun(String(run.run_id));
      refreshScanStatusNow();
    } catch (e) { setError(e instanceof Error ? e.message : paused ? "Could not resume." : "Could not pause."); }
    finally { setBusy(false); }
  };
  const cancel = async () => {
    if (!(await askConfirm({ title: "Cancel this scan?", message: "The scan will stop at its next safe checkpoint. Completed places are kept, and unfinished places can be resumed.", confirmLabel: "Cancel scan" }))) return;
    setBusy(true); setError(null);
    try { await cancelScanRun(String(run.run_id)); refreshScanStatusNow(); } catch (e) { setError(e instanceof Error ? e.message : "Could not cancel."); } finally { setBusy(false); }
  };
  return (
    <span className="inline-flex flex-col items-end gap-1">
      <span className="inline-flex gap-2">
        <Button type="button" size="sm" variant="outline" onClick={() => void togglePause()} disabled={busy || stopping || pausing}>
          {busy && paused ? "Resuming…" : pausing ? "Pausing…" : paused ? "Resume scan" : "Pause scan"}
        </Button>
        <Button type="button" size="sm" variant="outline" onClick={() => void cancel()} disabled={busy || stopping}>{stopping ? "Cancelling…" : "Cancel scan"}</Button>
      </span>
      {error && <span role="alert" className="text-xs text-destructive">{error}</span>}
    </span>
  );
}

/** Shown when the last scan was cancelled: how many places were left, and a button to continue with them. */
export function ScanResumeBanner({ status }: { status: FortressScanStatus | null }) {
  const allowed = useCanControlScans();
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const last = status?.last_run;
  const runId = last ? String(last.run_id ?? "") : "";
  const [dismissedRunId, setDismissedRunId] = useState(() => {
    try { return typeof window === "undefined" ? "" : window.localStorage.getItem("fortress.dismissed-scan-resume-run") ?? ""; }
    catch { return ""; }
  });
  if (!allowed || !last || status?.current_run || String(last.status) !== "cancelled") return null;
  if (runId && dismissedRunId === runId) return null;
  const placesTotal = Number(last.total_locations ?? 0);
  const placesFinished = Number(last.succeeded_locations ?? 0)
    + Number(last.failed_locations ?? 0)
    + Number(last.skipped_locations ?? 0)
    + Number(last.baseline_missing_locations ?? 0);
  const placesRemaining = Math.max(0, placesTotal - placesFinished);
  const resume = async () => {
    setBusy(true); setError(null);
    try { await resumeScanRun(String(last.run_id)); refreshScanStatusNow(); } catch (e) { setError(e instanceof Error ? e.message : "Could not resume."); } finally { setBusy(false); }
  };
  return (
    <div role="status" className="flex flex-wrap items-center justify-between gap-3 rounded-md border border-amber-500/40 bg-amber-500/10 p-3 text-sm" data-testid="scan-cancelled">
      <span className="min-w-0 flex-1">{placesRemaining > 0 ? `This scan was cancelled. ${placesRemaining} ${placesRemaining === 1 ? "place remains" : "places remain"} unscanned.` : "This scan was cancelled; no places remain to scan."}</span>
      <span className="inline-flex shrink-0 items-center gap-2">
        {placesRemaining > 0 && <Button type="button" size="sm" onClick={() => void resume()} disabled={busy}>{busy ? "Resuming…" : "Resume scan"}</Button>}
        <Button
          type="button"
          size="icon"
          variant="ghost"
          className="h-8 w-8"
          aria-label="Dismiss this cancelled scan reminder"
          title="Dismiss"
          onClick={() => {
            if (!runId) return;
            try { window.localStorage.setItem("fortress.dismissed-scan-resume-run", runId); } catch { /* state still hides it for this view */ }
            setDismissedRunId(runId);
          }}
        ><X className="h-4 w-4" aria-hidden="true" /></Button>
      </span>
      {error && <span role="alert" className="w-full text-xs text-destructive">{error}</span>}
    </div>
  );
}

/** Overall progress of the scan that is running now, and each place's progress. Renders nothing when no scan is running. */
export function ScanProgressCard({ status }: { status: FortressScanStatus | null }) {
  const current = status?.current_run;
  const run = current?.run;
  const items = useMemo(() => current?.items ?? [], [current]);
  
  // Collapsible state
  const [expanded, setExpanded] = useState(false);
  
  if (!current || !run) return null;
  const overall = percent(run);
  const hasItems = items.length > 0;
  
  return (
    <div 
      className="space-y-3 rounded-md border p-3"
      role="status" 
      aria-live="polite" 
      data-testid="scan-progress"
    >
      {/* Clickable header to toggle expansion */}
      <button
        className="w-full text-left"
        onClick={() => hasItems && setExpanded(!expanded)}
        aria-label={expanded ? "Collapse scan details" : "Expand scan details"}
        aria-expanded={expanded}
      >
        <div className="mb-1.5 flex items-center justify-between gap-3">
          <div className="flex-1 min-w-0">
            {value(run, "run_label") && <p className="truncate text-xs font-semibold text-primary">{value(run, "run_label")}</p>}
            <span className="text-sm font-medium truncate">
              {formatDatesInText(String(value(run, "current_message") || "Scanning"))}
            </span>
            {/^Cancelling/i.test(String(run.current_message ?? "")) && (
              <p className="text-xs text-amber-700 dark:text-amber-300">
                Stopping at next safe step. Incomplete satellite tiles are kept and reused if you resume.
              </p>
            )}
            {/^Pausing/i.test(String(run.current_message ?? "")) && (
              <p className="text-xs text-amber-700 dark:text-amber-300">
                Pausing at next safe step; a tile request in progress will finish or time out first.
              </p>
            )}
            {/^Paused/i.test(String(run.current_message ?? "")) && (
              <p className="text-xs text-amber-700 dark:text-amber-300">
                This scan is paused. Resume it to continue with unfinished places.
              </p>
            )}
          </div>
          
          <div className="flex items-center gap-2">
            <CancelScanButton run={run} />
            <span className="font-mono px-2 py-0.5 text-xs rounded border bg-background/50 text-foreground">
              {overall.toFixed(0)}%
            </span>
            {hasItems && (
              expanded ? (
                <ChevronUp className="h-4 w-4 text-muted-foreground shrink-0" />
              ) : (
                <ChevronDown className="h-4 w-4 text-muted-foreground shrink-0" />
              )
            )}
          </div>
        </div>
        
        <div className="h-2 overflow-hidden rounded-full bg-muted">
          <div className="h-full bg-primary transition-all duration-300" style={{ width: `${overall}%` }} />
        </div>
        
        <div className="mt-2 flex flex-wrap gap-x-4 gap-y-1 text-xs text-muted-foreground">
          <span>Places: {String(run.total_locations ?? items.length)}</span>
          <span>Done: {String(run.succeeded_locations ?? 0)}</span>
          <span>Failed: {String(run.failed_locations ?? 0)}</span>
          <span>No earlier picture: {String(run.baseline_missing_locations ?? 0)}</span>
        </div>
      </button>
      
      {/* Expanded details - only shown when expanded */}
      {expanded && hasItems && (
        <div className="mt-3 max-h-64 overflow-y-auto rounded-md border bg-muted/20">
          {items.map((item) => (
            <ItemProgress item={item} key={item.item_id} />
          ))}
        </div>
      )}
    </div>
  );
}
