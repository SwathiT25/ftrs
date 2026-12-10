/** Administration > Night-light operations > Data hub: the NASA download of the JPSS project, in the same shape as its Data Hub "Ingest" tab.
 *  Raw AOI (every granule touching the area in the 19:00-05:30 IST night) or Screened (sun, moon, cloud and view angle rank the granules, the best per night are kept);
 *  the area (box, centre + radius, or an outline), the nights (presets or a range), the satellites and the products; Dry run (list only), Download, Stop;
 *  progress; and the candidates and manifest tables the download writes. Nothing is downloaded unless the person presses Download. */
import { useMemo, useState } from "react";
import { Button, Dialog, DialogContent, DialogDescription, DialogHeader, DialogTitle, Input, Table, TableBody, TableCell, TableHead, TableHeader, TableRow } from "@geoint/ui";
import { CheckCircle2, Download, Eye, Play, Square, XCircle } from "lucide-react";
import { Badge, Card, ErrorNote, Field, PageHeader, Spinner, TableScroll, Tabs, useAction, useLoad, useNotice } from "@app/admin/ui";
import { cancelCollectorRun, fetchCollector, fetchDownload, runCollector, testNasaLogin } from "./api";
import { areaKm2, aoiProblem, boxAround, buildOptions, formProblem, INDIA_AOI, PRESETS, PRODUCTS, SATELLITES, sizeText, presetRange, type HubForm, type PresetId } from "./hub-logic";
import { NightRetentionTab } from "./NightRetentionTab";

type Table_ = "nights" | "candidates" | "manifest" | "retention";
const TABS: { id: Table_; label: string }[] = [
  { id: "nights", label: "Nights & passes" },
  { id: "candidates", label: "Candidates screen" },
  { id: "manifest", label: "Downloaded manifest" },
  { id: "retention", label: "Storage & 90-day retention" },
];
const num = (s: string): number => (s.trim() === "" ? NaN : Number(s));

export default function NightDataHubPage() {
  const notice = useNotice();
  const act = useAction();
  const hub = useLoad(fetchDownload, [], 60_000);
  const feeds = useLoad(fetchCollector, [], 4_000);
  const feed = feeds.data?.feed ?? null;
  const active = feed?.active_request ?? null;
  const [form, setForm] = useState<HubForm>({ pipeline: "primary", mode: "all_data", preset: "latest", start: "", end: "", aoi: [...INDIA_AOI], polygon: "", satellites: ["NOAA20", "NOAA21"], products: ["dnb", "cld", "img", "mod"], noFire: false });
  const [box, setBox] = useState<string[]>(INDIA_AOI.map(String));
  const [centre, setCentre] = useState({ lat: "", lon: "", km: "50" });
  const [table, setTable] = useState<Table_>(() => {
    const q = new URLSearchParams(window.location.search).get("tab");
    return q === "retention" || q === "manifest" || q === "candidates" || q === "nights" ? q : "nights";
  });
  const [nightFilter, setNightFilter] = useState("");
  const [account, setAccount] = useState<{ ok: boolean; message: string } | null>(null);
  const [confirm, setConfirm] = useState(false);
  const [alsoProcess, setAlsoProcess] = useState(true);                  // after a download, turn the granules into nights (stage 2)
  const d = hub.data;
  const set = (patch: Partial<HubForm>) => setForm((f) => ({ ...f, ...patch }));
  const aoi = useMemo(() => box.map(num), [box]);
  const f2 = { ...form, aoi };
  const problem = formProblem(f2);
  const now = new Date();
  const dates = form.preset === "custom" ? null : form.preset === "latest" ? "the latest finished night" : (() => { const r = presetRange(form.preset, now); return r.start === r.end ? r.start : `${r.start} to ${r.end}`; })();
  const canRun = Boolean(feed?.configured) && !active && !problem && !act.busy;
  const off = d && !d.acquire_enabled;
  const activePipe = form.pipeline ?? "primary";
  const noLogin = d && (activePipe === "primary" ? !d.token_set : (!d.username_set || !d.password_set));

  const toggle = (key: "satellites" | "products", id: string) => set({ [key]: form[key].includes(id) ? form[key].filter((x) => x !== id) : [...form[key], id] } as Partial<HubForm>);
  const run = async (dry: boolean, what: "download" | "process" = "download") => {
    const r = await act.run(() => runCollector(buildOptions(f2, dry, now, what, alsoProcess)));
    if (r.ok) { notice.show(what === "process" ? (dry ? "Dry run queued: it lists the nights it would make and writes nothing." : "Processing queued. The nights appear in the timeline when it is done.") : dry ? "Dry run queued: it lists what it would download and downloads nothing." : "Download queued. Watch the progress below."); feeds.reload(); hub.reload(); window.setTimeout(() => { feeds.reload(); hub.reload(); }, 3000); }
  };
  const stop = async () => { const id = active?.run?.run_id; if (id) { const r = await act.run(() => cancelCollectorRun(id)); if (r.ok) { notice.show("Stopping: the file being fetched finishes first."); feeds.reload(); } } };
  const test = async () => { const r = await act.run(() => testNasaLogin(activePipe)); if (r.ok) setAccount(r.value); };
  const centreToBox = () => { const lat = num(centre.lat), lon = num(centre.lon), km = num(centre.km); if ([lat, lon, km].every(Number.isFinite) && km > 0) setBox(boxAround(lat, lon, km).map(String)); };
  const pct = active?.progress_pct ?? active?.run?.progress_pct ?? null;
  const last = feed?.last_run;

  return (
    <div className="space-y-4">
      <PageHeader title="Data hub" description="Download VIIRS night-light granules from NASA (NOAA-20, NOAA-21, and Suomi-NPP): DNB radiance, cloud mask, I- and M-band, active fire and Black Marble, plus 90-day raw storage review. Nothing downloads or deletes automatically." />
      {notice.node}
      <ErrorNote error={act.error ?? hub.error ?? feeds.error} onRetry={hub.reload} />

      <Card className="flex flex-wrap items-center gap-3 p-4">
        <div className="min-w-[14rem] flex-1 space-y-1">
          <p className="text-xs font-medium uppercase tracking-wide text-muted-foreground">NASA Earthdata connection ({activePipe === "primary" ? "Primary · Bearer token CMR+NRT" : "Secondary · Earthdata login"})</p>
          <div className="flex flex-wrap items-center gap-2 text-sm">
            {d ? (d.token_set ? <Badge tone="ok">NASA_TOKEN set (Primary)</Badge> : <Badge tone={activePipe === "primary" ? "warn" : "neutral"}>NASA_TOKEN not set</Badge>) : <Spinner />}
            {d && (d.username_set && d.password_set ? <Badge tone="ok">Earthdata login set (Secondary)</Badge> : <Badge tone={activePipe === "secondary" ? "warn" : "neutral"}>Secondary login not set</Badge>)}
            {d && <Badge tone={d.acquire_enabled ? "ok" : "neutral"}>{d.acquire_enabled ? "NASA download is on" : "NASA download is off"}</Badge>}
            {account && <span className={`flex items-center gap-1 text-xs ${account.ok ? "text-emerald-500" : "text-destructive"}`}>{account.ok ? <CheckCircle2 className="h-3.5 w-3.5" /> : <XCircle className="h-3.5 w-3.5" />}{account.message}</span>}
          </div>
          <p className="text-xs text-muted-foreground">Data folder: {d?.configured ? `${d.counts.granules_on_disk.toLocaleString("en-US")} granules on disk · ${sizeText(d.counts.bytes_on_disk)}` : "not set up (a dry run still works)"}</p>
          <p className="text-xs text-muted-foreground">Auto scraper schedule: <span className="font-medium text-foreground">{feed?.schedule ?? "Hourly 21:00–07:00 IST (+ 10:00, 13:00, 16:00, 19:00 IST late-NASA retry)"}</span>{feed?.next_run ? ` · next run ${feed.next_run}` : ""} · Default pipeline: <span className="font-medium text-foreground">{d?.pipeline ?? "primary"}</span></p>
        </div>
        <Button variant="outline" size="sm" disabled={act.busy || !d?.acquire_enabled} onClick={() => void test()} title="Verifies NASA Earthdata authentication with the selected pipeline. Downloads nothing.">Test {activePipe}</Button>
      </Card>
      {(off || noLogin) && d && (
        <Card className="border-amber-500/40 bg-amber-500/5 p-4 text-sm">
          <p className="font-medium">To download from NASA</p>
          <ol className="ms-5 mt-1 list-decimal space-y-0.5 text-xs text-muted-foreground">
            {!d.acquire_enabled && <li>Set <code>INGEST_NIGHTLIGHT_ACQUIRE=on</code> and <code>INGEST_NIGHTLIGHT_PIPELINE=primary</code> in your <code>.env</code>.</li>}
            {activePipe === "primary" && !d.token_set && <li>Paste your NASA Earthdata Bearer token into <code>NASA_TOKEN=</code> in <code>.env</code> (primary &amp; default).</li>}
            {activePipe === "secondary" && (!d.username_set || !d.password_set) && <li>Set <code>EARTHDATA_USERNAME</code> and <code>EARTHDATA_PASSWORD</code> in <code>.env</code> (secondary earthaccess fallback).</li>}
            {!d.configured && <li>Set <code>GEOINT_NIGHTLIGHT_RAW_HOST_PATH</code> (for example <code>/path/to/Geoint_Night_Light</code>) where <code>nights/&lt;YYYY&gt;/&lt;date&gt;/passes/</code> are stored.</li>}
            <li>Restart the collector (<code>tools/geoint.sh up</code>), then press Test {activePipe}.</li>
          </ol>
          <p className="mt-1 text-xs text-muted-foreground">A dry run (list only) also needs <code>INGEST_NIGHTLIGHT_ACQUIRE=on</code> and a valid token/login because it searches NASA CMR/NRT.</p>
        </Card>)}

      <div className="grid gap-4 lg:grid-cols-2">
        <Card className="space-y-3 p-4">
          <p className="text-sm font-semibold">What to download</p>
          <div className="space-y-1">
            <p className="text-xs font-medium uppercase tracking-wide text-muted-foreground">Download pipeline</p>
            <div className="flex flex-wrap gap-1.5 text-xs" role="group" aria-label="Pipeline">
              {([["primary", "Primary · NASA Token (CMR + NRT)"], ["secondary", "Secondary · Earthdata Login"]] as const).map(([p, lbl]) => <button key={p} type="button" aria-pressed={activePipe === p} onClick={() => set({ pipeline: p })} className={`rounded-full border px-3 py-1 ${activePipe === p ? "bg-primary text-primary-foreground" : "hover:bg-accent"}`}>{lbl}</button>)}
            </div>
          </div>
          <div className="flex gap-1.5 text-xs" role="group" aria-label="Mode">
            {([["all_data", "Raw AOI (all data)"], ["download", "Screened (ranked)"]] as const).map(([m, l]) => <button key={m} type="button" aria-pressed={form.mode === m} onClick={() => set({ mode: m })} className={`rounded-full border px-3 py-1 ${form.mode === m ? "bg-primary text-primary-foreground" : "hover:bg-accent"}`}>{l}</button>)}
          </div>
          <p className="text-xs text-muted-foreground">{form.mode === "all_data" ? "Every granule of the chosen products that touches the area during the IST night (19:00 to 05:30). No sun, moon or cloud rules." : "Granules are ranked: overlap with the area, moon, sun below -18°, view angle, and the clear-sky share of the cloud mask. At most 10 per satellite and night are kept (at least 15% clear), with DNB + geolocation + cloud mask and the 375 m fire granules."}</p>

          <p className="pt-1 text-xs font-medium uppercase tracking-wide text-muted-foreground">Nights</p>
          <div className="flex flex-wrap gap-1.5 text-xs" role="group" aria-label="Nights">
            {PRESETS.map((p) => <button key={p.id} type="button" aria-pressed={form.preset === p.id} onClick={() => set({ preset: p.id })} className={`rounded-full border px-2.5 py-1 ${form.preset === p.id ? "bg-primary text-primary-foreground" : "hover:bg-accent"}`}>{p.label}</button>)}
            <button type="button" aria-pressed={form.preset === "custom"} onClick={() => set({ preset: "custom" as PresetId })} className={`rounded-full border px-2.5 py-1 ${form.preset === "custom" ? "bg-primary text-primary-foreground" : "hover:bg-accent"}`}>Range</button>
          </div>
          {form.preset === "custom"
            ? <div className="grid grid-cols-2 gap-2"><Field label="First night">{(id) => <Input id={id} type="date" value={form.start} onChange={(e) => set({ start: e.target.value })} />}</Field><Field label="Last night">{(id) => <Input id={id} type="date" value={form.end} onChange={(e) => set({ end: e.target.value })} />}</Field></div>
            : <p className="text-xs text-muted-foreground">Nights: {dates}. A night is named for the evening it starts (IST).</p>}

          <p className="pt-1 text-xs font-medium uppercase tracking-wide text-muted-foreground">Satellites</p>
          <div className="flex flex-wrap gap-3 text-xs">{SATELLITES.map((s) => <label key={s.id} className="flex items-center gap-1.5"><input type="checkbox" checked={form.satellites.includes(s.id)} onChange={() => toggle("satellites", s.id)} />{s.label}</label>)}</div>

          {form.mode === "all_data"
            ? <><p className="pt-1 text-xs font-medium uppercase tracking-wide text-muted-foreground">Products</p>
                <ul className="space-y-1 text-xs">{PRODUCTS.map((p) => <li key={p.id}><label className="flex items-start gap-1.5"><input className="mt-0.5" type="checkbox" checked={form.products.includes(p.id)} onChange={() => toggle("products", p.id)} /><span><b>{p.label}</b><span className="block text-muted-foreground">{p.note}</span></span></label></li>)}</ul></>
            : <label className="flex items-center gap-1.5 text-xs"><input type="checkbox" checked={form.noFire} onChange={(e) => set({ noFire: e.target.checked })} />Skip the 375 m active-fire granules</label>}
        </Card>

        <Card className="space-y-3 p-4">
          <p className="text-sm font-semibold">Area</p>
          <div className="grid grid-cols-2 gap-2">
            {(["West", "South", "East", "North"] as const).map((l, i) => <Field key={l} label={`${l} (°)`}>{(id) => <Input id={id} inputMode="decimal" value={box[i]} onChange={(e) => setBox(box.map((v, j) => (j === i ? e.target.value : v)))} aria-label={`${l} bound`} />}</Field>)}
          </div>
          <p className="text-xs text-muted-foreground">{aoiProblem(aoi) || `About ${Math.round(areaKm2(aoi)).toLocaleString("en-US")} km². The default is the India box (67.5-98.5°E, 5.5-38°N).`}{" "}<button type="button" className="underline" onClick={() => setBox(INDIA_AOI.map(String))}>Reset to India</button></p>
          <p className="pt-1 text-xs font-medium uppercase tracking-wide text-muted-foreground">Or a point and a radius</p>
          <div className="grid grid-cols-[1fr_1fr_5rem_auto] items-end gap-2">
            <Field label="Latitude">{(id) => <Input id={id} inputMode="decimal" value={centre.lat} onChange={(e) => setCentre({ ...centre, lat: e.target.value })} />}</Field>
            <Field label="Longitude">{(id) => <Input id={id} inputMode="decimal" value={centre.lon} onChange={(e) => setCentre({ ...centre, lon: e.target.value })} />}</Field>
            <Field label="km">{(id) => <Input id={id} inputMode="decimal" value={centre.km} onChange={(e) => setCentre({ ...centre, km: e.target.value })} />}</Field>
            <Button type="button" variant="outline" size="sm" onClick={centreToBox}>Make box</Button>
          </div>
          <Field label="Or an outline (GeoJSON, or [[lat, lon], ...])" hint="Its bounding box is searched and its outline is used for the overlap. Leave empty to use the box.">
            {(id) => <textarea id={id} rows={3} value={form.polygon} onChange={(e) => set({ polygon: e.target.value })} className="w-full rounded-md border bg-background px-2 py-1 font-mono text-xs" placeholder='[[13.0, 77.0], [13.0, 80.0], [14.0, 80.0]]' />}
          </Field>
        </Card>
      </div>

      <Card className="space-y-3 p-4">
        <div className="flex flex-wrap items-center gap-2">
          <Button variant="outline" disabled={!canRun || !d?.acquire_enabled} onClick={() => void run(true)} title="Searches NASA and lists what would be downloaded; downloads nothing"><Eye className="me-2 h-4 w-4" aria-hidden="true" />Dry run</Button>
          <Button disabled={!canRun || !d?.acquire_enabled || !d?.configured} onClick={() => setConfirm(true)}><Download className="me-2 h-4 w-4" aria-hidden="true" />Download</Button>
          <Button variant="outline" disabled={!canRun || !d?.configured} onClick={() => void run(false, "process")} title="Turns the granules already on disk into nights (filters, 15 arc-second grid, QA) and registers them. No NASA."><Play className="me-2 h-4 w-4" aria-hidden="true" />Process downloaded</Button>
          <Button variant="outline" disabled={!active || act.busy} onClick={() => void stop()}><Square className="me-2 h-4 w-4" aria-hidden="true" />Stop</Button>
          <label className="flex items-center gap-1.5 text-xs text-muted-foreground"><input type="checkbox" checked={alsoProcess} onChange={(e) => setAlsoProcess(e.target.checked)} />Process after downloading</label>
          {problem && <span className="text-xs text-destructive" role="alert">{problem}</span>}
          {!feed?.configured && feeds.data && <span className="text-xs text-muted-foreground">{feed?.reason ?? feeds.data.reason ?? "The collector is not reachable."}</span>}
        </div>
        <div className="space-y-1.5" aria-live="polite">
          <div className="flex items-center justify-between text-xs"><span className="font-medium">{active ? (active.run?.cancel_requested ? "Stopping…" : active.state === "queued" ? "Queued" : "Running") : last ? `Last run: ${last.status}` : "Idle"}</span>{pct !== null && <span className="tabular-nums text-muted-foreground">{Math.round(pct)}%</span>}</div>
          <div className="h-2 overflow-hidden rounded-full bg-muted"><div className="h-full bg-primary transition-all" style={{ width: `${active ? pct ?? 4 : last?.status === "ok" ? 100 : 0}%` }} /></div>
          <p className="min-h-4 text-xs text-muted-foreground">{active?.progress ?? active?.run?.progress ?? (last ? (last.error ?? last.progress ?? `${last.rows_in} granules found`) : "")}</p>
        </div>
      </Card>

      <Card className="space-y-2 p-4">
        <Tabs<Table_> label="Download tables" value={table} onChange={setTable} tabs={TABS} />
        {hub.loading && !d && <Spinner />}
        {d && table === "nights" && (() => {
          const nights = (d.nights ?? []).filter((nr) => !nightFilter.trim() || nr.night.includes(nightFilter.trim()) || nr.passes.some((p) => p.folder.toLowerCase().includes(nightFilter.trim().toLowerCase())));
          return (
            <div className="space-y-3">
              <div className="flex flex-wrap items-center justify-between gap-2">
                <p className="text-xs text-muted-foreground">Showing <code>nights/&lt;YYYY&gt;/&lt;date&gt;/passes/</code> folders and merged satellite GeoTIFFs on disk.</p>
                <Input value={nightFilter} onChange={(e) => setNightFilter(e.target.value)} placeholder="Filter by date or pass (e.g. 2026-11-10 or noaa21)…" aria-label="Filter nights and passes" className="h-8 max-w-xs text-xs" />
              </div>
              {nights.length === 0 ? <p className="py-6 text-center text-sm text-muted-foreground">No night folders found under the unified night-light directory.</p> : (
                <div className="max-h-[34rem] space-y-2.5 overflow-y-auto pr-1">
                  {nights.map((nr) => (
                    <div key={nr.night} className="rounded-lg border border-border bg-background/60 p-3 text-xs">
                      <div className="flex flex-wrap items-center justify-between gap-2">
                        <div className="flex flex-wrap items-center gap-2">
                          <span className="font-mono text-sm font-semibold">{nr.night}</span>
                          <Badge tone={nr.pass_count > 0 ? "ok" : "neutral"}>{nr.pass_count} {nr.pass_count === 1 ? "pass" : "passes"}</Badge>
                          <span className="text-muted-foreground">{nr.file_count} .nc files · {sizeText(nr.total_bytes)}</span>
                        </div>
                        <div className="flex flex-wrap items-center gap-1.5">
                          {nr.products.map((prod) => (
                            <Badge key={prod.tif} tone={prod.qa_present ? "ok" : "warn"}>
                              {prod.satellite} TIF ({sizeText(prod.bytes)})
                            </Badge>
                          ))}
                        </div>
                      </div>
                      {nr.passes.length === 0 ? (
                        <p className="mt-2 text-[11px] text-muted-foreground">No <code>passes/</code> raw NetCDF subfolders stored for this night.</p>
                      ) : (
                        <div className="mt-2 grid gap-1.5 md:grid-cols-2">
                          {nr.passes.map((p) => (
                            <div key={p.folder} className="rounded-md border border-border/70 bg-card px-2.5 py-2">
                              <div className="flex items-center justify-between gap-2">
                                <span className="truncate font-mono text-[11px] font-medium" title={p.folder}>{p.folder}</span>
                                <span className="shrink-0 text-[11px] text-muted-foreground">{p.ist_time || p.satellite} · {sizeText(p.total_bytes)}</span>
                              </div>
                              <div className="mt-1.5 flex flex-wrap gap-1">
                                {p.files.map((f) => (
                                  <span key={f.name} title={`${f.name} (${sizeText(f.bytes)})`} className="inline-flex items-center gap-1 rounded border border-border/80 bg-muted/40 px-1.5 py-0.5 font-mono text-[10px]">
                                    <span className="font-semibold uppercase text-primary">{f.kind}</span>
                                    <span className="text-muted-foreground">{sizeText(f.bytes)}</span>
                                  </span>
                                ))}
                              </div>
                            </div>
                          ))}
                        </div>
                      )}
                    </div>
                  ))}
                </div>
              )}
            </div>
          );
        })()}
        {d && table === "candidates" && (
          d.candidates.length === 0 ? <p className="py-6 text-center text-sm text-muted-foreground">Nothing yet. A dry run or a download fills this list.</p> : (
            <div className="max-h-96 overflow-auto"><TableScroll><Table>
              <TableHeader><TableRow><TableHead>Satellite</TableHead><TableHead>Night</TableHead><TableHead>Key</TableHead><TableHead className="text-right">Overlap</TableHead><TableHead className="text-right">Clear</TableHead><TableHead className="text-right">Score</TableHead><TableHead>Status</TableHead></TableRow></TableHeader>
              <TableBody>{[...d.candidates].reverse().map((c, i) => (
                <TableRow key={`${c.key}-${c.night}-${i}`}>
                  <TableCell>{c.sat}</TableCell><TableCell className="tabular-nums">{c.night}</TableCell><TableCell className="font-mono text-xs">{c.key}</TableCell>
                  <TableCell className="text-right tabular-nums">{c.aoi_overlap}</TableCell><TableCell className="text-right tabular-nums">{c.clear_frac || "-"}</TableCell><TableCell className="text-right tabular-nums">{c.score || "-"}</TableCell>
                  <TableCell><Badge tone={c.status === "SELECTED" || c.status.includes("INGESTED") ? "ok" : c.status.startsWith("reject") || c.status.includes("FAILED") ? "bad" : "neutral"}>{c.status}</Badge></TableCell>
                </TableRow>))}</TableBody>
            </Table></TableScroll></div>))}
        {d && table === "manifest" && (
          d.manifest.length === 0 ? <p className="py-6 text-center text-sm text-muted-foreground">No granule has been downloaded yet.</p> : (
            <div className="max-h-96 overflow-auto"><TableScroll><Table>
              <TableHeader><TableRow><TableHead>Night</TableHead><TableHead>Satellite</TableHead><TableHead>Key</TableHead><TableHead>Acquired (UTC)</TableHead><TableHead className="text-right">Overlap</TableHead><TableHead className="text-right">Clear</TableHead><TableHead>File</TableHead></TableRow></TableHeader>
              <TableBody>{[...d.manifest].reverse().map((m, i) => (
                <TableRow key={`${m.key}-${m.night}-${i}`}>
                  <TableCell className="tabular-nums">{m.night}</TableCell><TableCell>{m.sat}</TableCell><TableCell className="font-mono text-xs">{m.key}</TableCell>
                  <TableCell className="whitespace-nowrap text-xs tabular-nums">{m.t_utc.slice(0, 16).replace("T", " ")}</TableCell><TableCell className="text-right tabular-nums">{m.overlap}</TableCell><TableCell className="text-right tabular-nums">{m.clear}</TableCell>
                  <TableCell className="max-w-[18rem] truncate font-mono text-xs" title={m.dnb || m.geo || m.cld}>{(m.dnb || m.geo || m.cld).split("/").slice(-1)[0]}</TableCell>
                </TableRow>))}</TableBody>
            </Table></TableScroll></div>))}
        {table === "retention" && <NightRetentionTab />}
      </Card>

      {confirm && (
        <Dialog open onOpenChange={(o) => !o && setConfirm(false)}>
          <DialogContent>
            <DialogHeader><DialogTitle>Download from NASA?</DialogTitle><DialogDescription>This logs in to NASA Earthdata and downloads granules to the data folder. DNB granules are large (hundreds of MB per night in total). A dry run first shows how many there would be.</DialogDescription></DialogHeader>
            <ul className="space-y-0.5 text-sm"><li>Mode: <b>{form.mode === "all_data" ? "Raw AOI (all data)" : "Screened (ranked)"}</b></li><li>Nights: <b>{form.preset === "custom" ? `${form.start} to ${form.end || form.start}` : dates}</b></li><li>Satellites: <b>{form.satellites.join(", ")}</b></li>{form.mode === "all_data" && <li>Products: <b>{form.products.join(", ")}</b></li>}<li>Area: <b>{form.polygon.trim() ? "your outline" : `${aoi.join(", ")} (about ${Math.round(areaKm2(aoi)).toLocaleString("en-US")} km²)`}</b></li></ul>
            <div className="flex justify-end gap-2"><Button variant="outline" onClick={() => setConfirm(false)}>Cancel</Button><Button onClick={() => { setConfirm(false); void run(false); }}><Play className="me-2 h-4 w-4" aria-hidden="true" />Download</Button></div>
          </DialogContent>
        </Dialog>)}
    </div>
  );
}
