import { useEffect, useMemo, useState } from "react";
import { formatDate } from "@app/lib/date-format";
import { DateInput } from "../../../components/DateInput";
import { Button, Dialog, DialogContent, DialogDescription, DialogHeader, DialogTitle, Input } from "@geoint/ui";
import { Loader2, Search } from "lucide-react";
import { AutoScanSwitch } from "../../../components/AutoScanSwitch";
import { SchedulePicker, scheduleOf } from "../../../components/SchedulePicker";
import { ScanProgressCard, ScanResumeBanner, useScanStatus } from "../../../components/ScanProgress";
import { PasswordConfirmScanDialog } from "../../../components/PasswordConfirmScanDialog";
import {
  fetchFortressLocations, fetchFortressPreingestState, fetchFortressPreingestStatus, fetchFortressSettings, preflightFortressScan,
  runFortressNow, syncFortressPreingested, updateFortressSettings, validateFortressPlanet,
  type FortressLocation, type FortressPlanetValidation, type FortressPreingestState, type FortressPreingestSyncStatus,
  type FortressScanPreflightMissing, type FortressSettings,
} from "../../../lib/fortress";
import { Badge, Card, ErrorNote, Field, PageHeader, Section, Spinner, useNotice } from "@app/admin/ui";
import { useCan } from "@app/access/SessionContext";
import { placeSizeText } from "@app/features/monitoring/areas";
import { markerChip, markerNote } from "@app/features/monitoring/marker";
import { FIRST_ARCHIVE_DAY, dateWindowProblem, missingLine, tilesNote } from "../../../lib/scancost";

const today = () => { const d = new Date(); return `${d.getFullYear()}-${String(d.getMonth() + 1).padStart(2, "0")}-${String(d.getDate()).padStart(2, "0")}`; };
const message = (e: unknown) => (e instanceof Error ? e.message : "Something went wrong");

interface MissingPrompt { ids: number[]; missing: FortressScanPreflightMissing[]; before?: string; after: string; compare: boolean }

/**
 * Scan settings: choose places and a date and scan now. Also where the automatic scan, alert rules and the satellite-imagery
 * connection live, in plain words (the technical parts are under "Advanced").
 */
const areaError = (v: number) => (!Number.isFinite(v) || v < 500 ? "Must be at least 500 m²." : undefined);
const shareError = (v: number) => (!Number.isFinite(v) || v < 0 || v > 100 ? "Must be between 0 and 100 %." : undefined);
const alertLimitProblem = (s: { min_changed_area_sq_m: number; min_changed_area_percent: number }) => areaError(s.min_changed_area_sq_m) ?? shareError(s.min_changed_area_percent) ?? null;

export default function ManualScanPage() {
  const canConfigure = useCan("geoint.scan.configure");
  const [settings, setSettings] = useState<FortressSettings | null>(null);
  const [places, setPlaces] = useState<FortressLocation[]>([]);
  const [picked, setPicked] = useState<Set<number>>(new Set());
  const [filter, setFilter] = useState("");
  const [compare, setCompare] = useState(false);
  const [after, setAfter] = useState(today);
  const [before, setBefore] = useState(today);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [prompt, setPrompt] = useState<MissingPrompt | null>(null);
  const [planet, setPlanet] = useState<FortressPlanetValidation | null>(null);
  const [sync, setSync] = useState<FortressPreingestSyncStatus | null>(null);
  const [syncState, setSyncState] = useState<FortressPreingestState | null>(null);
  const [syncJob, setSyncJob] = useState<string | null>(null);
  const [pendingScan, setPendingScan] = useState<{ request: MissingPrompt; acquireMissing: boolean } | null>(null);
  const notice = useNotice();
  const scan = useScanStatus();
  const running = Boolean(scan?.current_run);

  useEffect(() => {
    let live = true;
    Promise.all([
      canConfigure ? fetchFortressSettings() : Promise.resolve(null),
      fetchFortressLocations(),
      canConfigure ? fetchFortressPreingestState() : Promise.resolve(null),
    ]).then(
      ([s, l, p]) => { if (!live) return; setSettings(s); setPlaces(l.filter((x) => x.source !== "border")); setSyncState(p); setPicked(new Set()); },
      (e) => live && setError(message(e)),
    );
    return () => { live = false; };
  }, [canConfigure]);

  useEffect(() => {
    if (!syncJob) return;
    let live = true;
    const poll = async () => {
      try {
        const next = await fetchFortressPreingestStatus(syncJob);
        if (!live) return;
        setSync(next);
        if (!["queued", "running"].includes(next.status)) { setSyncJob(null); setSyncState((c) => (c ? { ...c, needs_sync: false, latest: next } : c)); }
      } catch (e) { if (live) setError(message(e)); }
    };
    void poll();
    const t = window.setInterval(() => void poll(), 1500);
    return () => { live = false; window.clearInterval(t); };
  }, [syncJob]);

  const shown = useMemo(() => {
    const q = filter.trim().toLowerCase();
    return places.filter((p) => p.active && (!q || p.location_name.toLowerCase().includes(q)));
  }, [places, filter]);
  const chosen = [...picked].filter((id) => places.some((p) => p.location_id === id && p.active));

  const run = async (acquireMissing: boolean, request: MissingPrompt, password = "") => {
    const r = await runFortressNow(true, request.after, request.ids, request.compare ? request.before : undefined, request.compare, acquireMissing, password);
    notice.show(`Scan started for ${request.ids.length} place${request.ids.length === 1 ? "" : "s"}. Progress is shown below.`);
    return r;
  };

  const scanNow = async () => {
    setBusy(true); setError(null);
    try {
      if (!chosen.length) throw new Error("Choose at least one place.");
      if (compare && (!before || !after)) throw new Error("Choose both dates.");
      if (compare && before >= after) throw new Error("The earlier date must come before the scan date.");
      const windowProblem = dateWindowProblem(after, compare ? before : null);
      if (windowProblem) throw new Error(windowProblem);
      const request: MissingPrompt = { ids: chosen, missing: [], before: compare ? before : undefined, after, compare };
      const check = await preflightFortressScan({ afterDate: after, beforeDate: request.before, compareTwoDates: compare, locationIds: chosen });
      if (!check.ready) { setPrompt({ ...request, missing: check.missing }); return; }
      if (!canConfigure) {
        setPendingScan({ request, acquireMissing: false });
        return;
      }
      await run(false, request);
    } catch (e) { setError(message(e)); } finally { setBusy(false); }
  };

  const downloadAndScan = async () => {
    if (!prompt) return;
    const request = prompt;
    setPrompt(null);
    if (!canConfigure) {
      setPendingScan({ request, acquireMissing: true });
      return;
    }
    setBusy(true); setError(null);
    try { await run(true, request); } catch (e) { setError(message(e)); } finally { setBusy(false); }
  };

  const save = async () => {
    if (!settings) return;
    const problem = alertLimitProblem(settings);
    if (problem) { setError(problem); return; }
    if (settings.frequency === "weekly" && !(settings.weekdays ?? []).length) { setError("Choose at least one weekday for the weekly scan."); return; }
    setBusy(true); setError(null);
    try { setSettings(await updateFortressSettings(settings)); notice.show("Saved."); } catch (e) { setError(message(e)); } finally { setBusy(false); }
  };
  const limitProblem = settings ? alertLimitProblem(settings) : null;
  const set = <K extends keyof FortressSettings>(key: K, v: FortressSettings[K]) => setSettings((s) => (s ? { ...s, [key]: v } : s));
  const num = (key: keyof FortressSettings, v: string) => { const n = Number(v); if (Number.isFinite(n)) set(key, n as never); };

  const startSync = async () => {
    setBusy(true); setError(null);
    try { const r = await syncFortressPreingested(); setSyncJob(r.job_id); setSync(r); } catch (e) { setError(message(e)); } finally { setBusy(false); }
  };
  const testPlanet = async () => {
    setBusy(true); setError(null);
    try { setPlanet(await validateFortressPlanet()); } catch (e) { setPlanet(null); setError(message(e)); } finally { setBusy(false); }
  };

  if (canConfigure && !settings && !error) return <Spinner />;
  const syncing = sync?.status === "queued" || sync?.status === "running";
  const confidence = Math.round((settings?.change_threshold ?? 0) * 100);

  return (
    <div className="space-y-6">
      <PageHeader
        title={canConfigure ? "Scan settings" : "Scan assigned places"}
        description={canConfigure
          ? "Run a scan now, set up automatic scanning, choose when to raise an alert, and manage the satellite connection."
          : "Choose only places assigned to you or added by you. This scan will run for the selected places only."}
      />
      {notice.node}
      <ErrorNote error={error} />

      {settings && <Section title="Automatic scanning" description="Choose how often to scan your monitored places and when to start. Save your changes, then turn on automatic scanning with your password.">
        <Card className="w-full max-w-none space-y-5 p-4 sm:p-5">
          <AutoScanSwitch enabled={settings.enabled} onChange={(enabled) => set("enabled", enabled)} />
          <div className="grid min-w-0 gap-6 lg:grid-cols-[minmax(0,1.15fr)_minmax(16rem,0.85fr)]">
          <SchedulePicker value={scheduleOf(settings)} disabled={busy} onChange={(v) => setSettings((s) => (s ? { ...s, ...v } : s))} />
          <div className="grid content-start gap-4 border-t pt-5 sm:grid-cols-2 lg:grid-cols-1 lg:border-s lg:border-t-0 lg:ps-6 lg:pt-0">
            <Field label="Time of day" hint="The automatic scan starts at this time.">{(id) => <Input id={id} type="time" value={settings.local_time} onChange={(e) => set("local_time", e.target.value)} />}</Field>
            <Field label="Time zone" hint="For example Asia/Kolkata.">{(id) => <Input id={id} value={settings.timezone} onChange={(e) => set("timezone", e.target.value)} />}</Field>
          </div>
          </div>
          <div className="flex flex-wrap items-center justify-between gap-4 border-t pt-4">
          <p className="max-w-xl text-xs leading-relaxed text-muted-foreground">Border and region operations you switch to automatic under <a className="underline" href="#/operations">Border &amp; region scans</a> have their own interval and join the scan on their days.</p>
          <Button onClick={() => void save()} disabled={busy || !!limitProblem}>Save changes</Button>
          </div>
        </Card>
      </Section>}

      <Section title="Scan now" description={canConfigure ? "Pick the places and the date, then scan. We look for changes in that day's picture." : "Pick one or more of your places and a date. Only those places will be scanned."}>
        <Card className="space-y-4 p-4">
          <div className="grid gap-3 sm:grid-cols-2">
            <Field label={compare ? "Scan date (the newer picture)" : "Scan date"}>{(id) => <DateInput id={id} value={after} min={FIRST_ARCHIVE_DAY} max={today()} onChange={setAfter} />}</Field>
            <Field label="Earlier date" hint={compare ? "Compared with the scan date." : "Switch on “Compare with an earlier date” to use it."}>{(id) => <DateInput id={id} value={before} disabled={!compare} min={FIRST_ARCHIVE_DAY} max={today()} onChange={setBefore} />}</Field>
          </div>
          <label className="flex items-center gap-2 text-sm"><input type="checkbox" className="h-4 w-4" checked={compare} onChange={(e) => setCompare(e.target.checked)} />Compare with an earlier date instead of the usual previous picture</label>

          <div className="space-y-2">
            <div className="flex flex-wrap items-center gap-2">
              <div className="relative min-w-48 flex-1"><Search className="pointer-events-none absolute left-2.5 top-2.5 h-4 w-4 text-muted-foreground" aria-hidden="true" /><Input className="pl-8" placeholder="Search places" aria-label="Search places" value={filter} onChange={(e) => setFilter(e.target.value)} /></div>
              <Button type="button" size="sm" variant="outline" onClick={() => setPicked(new Set([...picked, ...shown.map((p) => p.location_id)]))}>Select all shown</Button>
              <Button type="button" size="sm" variant="outline" onClick={() => setPicked(new Set())}>Clear</Button>
              <span className="text-sm text-muted-foreground" aria-live="polite">{chosen.length} chosen</span>
            </div>
            <ul className="max-h-72 divide-y overflow-y-auto rounded-md border" aria-label="Places">
              {shown.map((p) => (
                <li key={p.location_id}>
                  <label className="flex cursor-pointer items-center gap-3 px-3 py-1.5 text-sm hover:bg-accent/40">
                    <input type="checkbox" className="h-4 w-4" checked={picked.has(p.location_id)} onChange={(e) => { const n = new Set(picked); if (e.target.checked) n.add(p.location_id); else n.delete(p.location_id); setPicked(n); }} />
                    <span className="min-w-0 flex-1"><span className="block truncate font-medium">{p.location_name}</span>{markerNote(p.marker, (v) => formatDate(v)) && <span className={`block truncate text-xs ${p.marker?.state === "failing" ? "text-destructive" : "text-muted-foreground"}`} data-testid="marker-note">{markerNote(p.marker, (v) => formatDate(v))}</span>}</span><span className="hidden sm:inline"><Badge tone={markerChip(p.marker).tone}>{markerChip(p.marker).label}</Badge></span>
                    <span className="hidden max-w-[14rem] truncate text-xs text-muted-foreground md:inline" title={placeSizeText(p)}>{p.center_lat != null ? `${p.center_lat.toFixed(3)}, ${p.center_lon?.toFixed(3)}${placeSizeText(p) ? ` · ${placeSizeText(p)}` : ""}` : ""}</span>
                    <span className="w-24 text-right text-xs text-muted-foreground">{p.last_imagery_date ? `last picture ${formatDate(p.last_imagery_date)}` : "no picture yet"}</span>
                  </label>
                </li>
              ))}
              {shown.length === 0 && <li className="p-4 text-sm text-muted-foreground">No places match.</li>}
            </ul>
            <p className="text-xs text-muted-foreground">Places are added and edited under <a className="underline" href="#/locations">Places</a>.</p>
          </div>

          <div className="flex items-center gap-3">
            <Button onClick={() => void scanNow()} disabled={busy || running || chosen.length === 0}>{busy ? <><Loader2 className="mr-1 h-4 w-4 animate-spin" aria-hidden="true" />Checking…</> : running ? "A scan is running" : `Scan ${chosen.length} place${chosen.length === 1 ? "" : "s"}`}</Button>
            {running && <Badge tone="info">Running</Badge>}
          </div>
          <ScanProgressCard status={scan} />
          {canConfigure && <ScanResumeBanner status={scan} />}
        </Card>
      </Section>

      {settings && <>
        <p className="rounded-md border bg-muted/30 p-3 text-sm">Missing satellite pictures are checked against the Data Store under <a className="underline" href="#/data">Data → Picture check</a>, every day at the time set there, or by hand.</p>

        <Section title="When to raise an alert" description="Changes below these limits are ignored, so people are only alerted about changes that matter.">
          <Card className="space-y-3 p-4">
            <label className="flex items-center gap-2 text-sm"><input type="checkbox" className="h-4 w-4" checked={settings.alert_enabled} onChange={(e) => set("alert_enabled", e.target.checked)} />Send an alert (bell and e-mail) when a change is big enough</label>
            <div className="grid gap-3 sm:grid-cols-3">
              <Field label="How sure the system must be (%)" hint="Higher means fewer, surer detections.">{(id) => <Input id={id} type="number" min={0} max={100} step={5} value={confidence} onChange={(e) => num("change_threshold", String(Math.max(0, Math.min(100, Number(e.target.value))) / 100))} />}</Field>
              <Field label="Area that raises an alert (m²)" hint="At least 500: a change under 500 m² never raises an alert." error={areaError(settings.min_changed_area_sq_m)}>{(id) => <Input id={id} type="number" min={500} value={settings.min_changed_area_sq_m} onChange={(e) => num("min_changed_area_sq_m", e.target.value)} />}</Field>
              <Field label="Share that raises an alert (%)" hint="0 = do not use this rule. 0–100." error={shareError(settings.min_changed_area_percent)}>{(id) => <Input id={id} type="number" min={0} max={100} step={0.01} value={settings.min_changed_area_percent} onChange={(e) => num("min_changed_area_percent", e.target.value)} />}</Field>
            </div>
            <p className="text-xs text-muted-foreground">An alert is raised when the change is at least 500 m² and it reaches the area above or the share above (either one is enough). Who receives the e-mail is set under Alerts.</p>
          </Card>
        </Section>

        <details className="rounded-lg border">
          <summary className="cursor-pointer select-none px-4 py-3 text-sm font-semibold">Advanced</summary>
          <div className="space-y-5 border-t p-4">
            <div className="space-y-2">
              <h3 className="text-sm font-semibold">Satellite imagery connection</h3>
              <p className="text-sm text-muted-foreground">Pictures are downloaded from the satellite provider with a key stored on the server. {settings.planet_api_key_configured ? "A key is set." : "No key is set."}</p>
              <div className="flex flex-wrap items-end gap-3">
                <Field label="Detail level (zoom)" hint="15 is the standard.">{(id) => <Input id={id} className="w-28" type="number" min={0} max={18} step={1} value={settings.planet_zoom_level} onChange={(e) => num("planet_zoom_level", e.target.value)} />}</Field>
                <Button type="button" size="sm" variant="outline" onClick={() => void testPlanet()} disabled={busy}>Test the connection</Button>
              </div>
              {planet && <p className={`text-sm ${planet.valid !== false ? "text-emerald-600" : "text-destructive"}`} role="status">{planet.valid !== false ? "Connection works." : "Connection failed."} {planet.message ?? ""}</p>}
            </div>

            <div className="space-y-2">
              <h3 className="text-sm font-semibold">Pictures we already have</h3>
              <p className="text-sm text-muted-foreground">{syncState?.needs_sync ? "New older pictures were found on the storage drive." : "The list of stored pictures is up to date."} Update the list after copying new pictures to the drive.</p>
              <Button type="button" size="sm" variant="outline" onClick={() => void startSync()} disabled={busy || syncing}>{syncing ? <><Loader2 className="mr-1 h-3.5 w-3.5 animate-spin" aria-hidden="true" />Updating…</> : "Update the list now"}</Button>
              {sync && <p className="text-xs text-muted-foreground" aria-live="polite">{syncing ? `${Math.round(Number(sync.progress_percent ?? 0))}% · ${sync.message ?? "Working…"}` : sync.status === "completed" ? `Done: ${sync.imagery} pictures, ${sync.changes} changes.` : sync.error ?? sync.status}</p>}
            </div>
          </div>
        </details>

        <div className="flex justify-end"><Button onClick={() => void save()} disabled={busy || !!limitProblem}>Save changes</Button></div>
      </>}

      <Dialog open={Boolean(prompt)} onOpenChange={(o) => !o && setPrompt(null)}>
        <DialogContent className="max-w-lg">
          <DialogHeader>
            <DialogTitle>Some pictures are missing</DialogTitle>
            <DialogDescription>These pictures are not stored yet. Download them from the satellite provider and scan?</DialogDescription>
          </DialogHeader>
          <ul className="max-h-56 space-y-1 overflow-y-auto rounded-md border bg-muted/20 p-3 text-sm">
            {(prompt?.missing ?? []).map((m) => <li key={`${m.location_id}-${m.role}-${m.date}`}>{missingLine(m, (v) => formatDate(v))}</li>)}
          </ul>
          {tilesNote(prompt?.missing ?? []) && <p className="text-sm font-medium" role="status" data-testid="tiles-note">{tilesNote(prompt?.missing ?? [])}</p>}
          <div className="flex justify-end gap-2">
            <Button variant="outline" onClick={() => setPrompt(null)}>Cancel</Button>
            <Button onClick={() => void downloadAndScan()}>Download and scan</Button>
          </div>
        </DialogContent>
      </Dialog>

      {pendingScan && (
        <PasswordConfirmScanDialog
          count={pendingScan.request.ids.length}
          onCancel={() => setPendingScan(null)}
          onConfirm={async (password) => {
            await run(pendingScan.acquireMissing, pendingScan.request, password);
            setPendingScan(null);
          }}
        />
      )}
    </div>
  );
}
