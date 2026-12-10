import { useMemo, useState } from "react";
import { formatDate } from "@app/lib/date-format";
import { Button, Dialog, DialogContent, DialogDescription, DialogHeader, DialogTitle, Input, Table, TableBody, TableCell, TableHead, TableHeader, TableRow, Textarea } from "@geoint/ui";
import { ExternalLink, Trash2 } from "lucide-react";
import { ErrorNote, Field, MultiPicker, Spinner, TableScroll, Time, useAction, useLoad } from "@app/admin/ui";
import { call } from "../../../lib/api";
import { parseCoordinateLines } from "../../../lib/coordinates";
import { SchedulePicker, scheduleOf, type ScheduleValue } from "../../../components/SchedulePicker";
import { choiceLabel, expandStates, fmt, getBorderStates, getOperationResults, operationTargets, runOperation, setOperationAuto, updateOperation, type BorderPlan, type BorderSegment, type Operation, type OperationTarget, type RegionPlan, type RunPreview } from "../../../lib/borders";
import { emptyRegion, RegionForm, regionShape } from "./RegionForm";
import { BorderForm } from "./NewOperationDialog";

export function describe(op: Operation): string {
  const p = op.params as { codes?: string[]; states?: string[]; segment?: BorderSegment; india_n?: number; foreign_n?: number; block_tiles?: number; all?: boolean };
  const part = p.segment ? " (between two points)" : p.states?.length ? ` (${p.states.map((s) => choiceLabel(s)).join("; ")})` : "";
  if (op.kind === "border") return `${(p.codes ?? []).join(", ")}${part} · ${p.india_n ?? 0} India-side + ${p.foreign_n ?? 0} other-side tiles · ${p.block_tiles ?? 6}-tile targets`;
  if (op.kind === "region") return `Region · ${((op.params as { shape?: { shape?: string } }).shape?.shape ?? "area")} · ${p.block_tiles ?? 6}-tile targets`;
  if (op.kind === "predefined") return p.all ? "All monitored locations" : "Chosen monitored locations";
  return "Places added from coordinates";
}

export function runTone(status: string | null): "ok" | "warn" | "bad" | "info" | "neutral" {
  if (!status) return "neutral";
  if (status === "completed") return "ok";
  if (status === "completed_with_errors") return "warn";
  if (status === "failed") return "bad";
  return "info";
}

export function RunDialog({ op, onClose, onQueued }: { op: Operation; onClose: () => void; onQueued: (message: string) => void }) {
  const [batch, setBatch] = useState(String(Math.min(100, op.targets_total)));
  const [preview, setPreview] = useState<RunPreview | null>(null);
  const { busy, error, run } = useAction();
  const size = Math.floor(Number(batch));
  // Dates: by default today's pictures are compared with yesterday's; "Choose the dates" compares any two days.
  const today = new Date(Date.now() - new Date().getTimezoneOffset() * 60_000).toISOString().slice(0, 10);
  const [manual, setManual] = useState(false);
  const [beforeDate, setBeforeDate] = useState("");
  const [afterDate, setAfterDate] = useState("");
  const [emailAlerts, setEmailAlerts] = useState(true);
  const datesOk = !manual || (!!beforeDate && !!afterDate && beforeDate < afterDate && afterDate <= today);
  const dateHint = !manual ? null : !beforeDate || !afterDate ? "Choose both days." : beforeDate >= afterDate ? "The before day must be earlier than the after day." : afterDate > today ? "A picture day cannot be in the future." : null;
  const valid = Number.isInteger(size) && size >= 1 && size <= 500 && datesOk;
  const remaining = op.targets_total - op.targets_scanned;

  const go = async (planOnly: boolean) => {
    if (!valid) return;
    const r = await run(() => runOperation(op.operation_id, { max_targets: size, plan_only: planOnly, email_alerts: emailAlerts, ...(manual ? { before_date: beforeDate, after_date: afterDate } : {}) }));
    if (!r.ok) return;
    if (planOnly) setPreview(r.value);
    else onQueued(`Queued ${r.value.batch} target${r.value.batch === 1 ? "" : "s"} of “${op.name}”. Follow it under Settings → Scan.`);
  };

  return (
    <Dialog open onOpenChange={(o) => !o && !busy && onClose()}>
      <DialogContent>
        <DialogHeader>
          <DialogTitle>Run “{op.name}”</DialogTitle>
          <DialogDescription>
            {fmt(op.targets_total)} targets{op.targets_scanned > 0 ? `, ${fmt(op.targets_scanned)} scanned before` : ""}. Each run takes the next batch, starting with the targets scanned longest ago
            {remaining > 0 && op.targets_scanned > 0 ? ` (${fmt(remaining)} not scanned yet)` : ""}.
          </DialogDescription>
        </DialogHeader>
        <form className="space-y-3" onSubmit={(e) => { e.preventDefault(); void go(false); }}>
          <Field label="Targets in this run" hint="1–500. Large batches take hours and use imagery credits.">{(id) => <Input id={id} type="number" min={1} max={500} inputMode="numeric" value={batch} onChange={(e) => { setBatch(e.target.value); setPreview(null); }} />}</Field>
          <div className="space-y-2 rounded-md border p-3">
            <label className="flex cursor-pointer items-center gap-2 text-sm font-medium">
              <input type="checkbox" className="h-4 w-4 accent-[hsl(var(--primary))]" checked={manual} onChange={(e) => { setManual(e.target.checked); setPreview(null); }} />
              Choose the two dates to compare
            </label>
            {manual ? (
              <div className="grid grid-cols-2 gap-3">
                <Field label="Before (earlier day)">{(id) => <Input id={id} type="date" max={today} value={beforeDate} onChange={(e) => { setBeforeDate(e.target.value); setPreview(null); }} />}</Field>
                <Field label="After (later day)">{(id) => <Input id={id} type="date" max={today} value={afterDate} onChange={(e) => { setAfterDate(e.target.value); setPreview(null); }} />}</Field>
                {dateHint && <p className="col-span-2 text-xs text-destructive" role="alert">{dateHint}</p>}
              </div>
            ) : <p className="text-xs text-muted-foreground">Without this, today's pictures are compared with yesterday's. Pictures that are not stored yet are downloaded for the chosen days.</p>}
          </div>
          <label className="flex cursor-pointer items-start gap-2 rounded-md border p-3 text-sm">
            <input type="checkbox" className="mt-0.5 h-4 w-4 accent-[hsl(var(--primary))]" checked={emailAlerts} onChange={(e) => setEmailAlerts(e.target.checked)} />
            <span><span className="font-medium">E-mail the alerts of this run</span><span className="block text-xs text-muted-foreground">Alerts always appear in the app. Untick this to keep them in the app only (nothing is e-mailed), for example while testing.</span></span>
          </label>
          {preview && (
            <div className="rounded-md border bg-muted/30 p-3 text-sm" role="status">
              <p><strong>Dry run:</strong> this would scan <strong>{fmt(preview.batch)}</strong> target{preview.batch === 1 ? "" : "s"}; nothing was queued.</p>
              {preview.preview.length > 0 && <p className="mt-1 text-xs text-muted-foreground">First: {preview.preview.join(" · ")}{preview.batch > preview.preview.length ? " …" : ""}</p>}
            </div>
          )}
          <ErrorNote error={error} />
          <div className="flex flex-wrap justify-end gap-2">
            <Button type="button" variant="outline" onClick={onClose} disabled={busy}>Cancel</Button>
            <Button type="button" variant="outline" disabled={!valid || busy} onClick={() => void go(true)}>Dry run</Button>
            <Button type="submit" disabled={!valid || busy}>{busy ? "Working…" : "Queue scan"}</Button>
          </div>
        </form>
      </DialogContent>
    </Dialog>
  );
}

/** The change-detection result of every target of an operation, with a link that opens the before / after review. */
export function ResultsDialog({ op, onClose }: { op: Operation; onClose: () => void }) {
  const data = useLoad(() => getOperationResults(op.operation_id), [op.operation_id], 15_000);
  const r = data.data;
  const sev = (s: string | null) => (s === "significant" ? "text-red-600 dark:text-red-400" : s === "notable" ? "text-amber-600 dark:text-amber-400" : "text-muted-foreground");
  return (
    <Dialog open onOpenChange={(o) => !o && onClose()}>
      <DialogContent className="max-h-[90vh] max-w-5xl overflow-y-auto">
        <DialogHeader>
          <DialogTitle>Results of “{op.name}”</DialogTitle>
          <DialogDescription>
            {r ? `${fmt(r.with_results)} of ${fmt(r.targets)} targets have a change-detection result · ${fmt(r.alerts)} raised an alert · ${fmt(r.changed_m2)} m² changed in total.` : "Loading…"}
          </DialogDescription>
        </DialogHeader>
        <ErrorNote error={data.error} onRetry={data.reload} />
        {data.loading && !r ? <Spinner /> : (
          <TableScroll>
            <Table>
              <TableHeader><TableRow>
                <TableHead>Target</TableHead><TableHead>Compared</TableHead><TableHead className="text-right">Changed</TableHead><TableHead className="text-right">Of valid area</TableHead>
                <TableHead className="text-right">Cloud before / after</TableHead><TableHead>Alert</TableHead><TableHead className="text-right">Review</TableHead>
              </TableRow></TableHeader>
              <TableBody>
                {(r?.items ?? []).map((t) => (
                  <TableRow key={t.location_id}>
                    <TableCell className="font-medium">{t.label.replace(/^Border\s+\w+\s+B\d+\s+/, "Block ")}</TableCell>
                    <TableCell className="whitespace-nowrap text-xs">{t.change_run_id ? `${formatDate(t.before_date, "-")} → ${formatDate(t.after_date, "-")}` : <span className="text-muted-foreground">{t.scan_status ? `${t.scan_status.replace(/_/g, " ")}${t.scan_note ? ` — ${t.scan_note}` : ""}` : "Not scanned yet"}</span>}</TableCell>
                    <TableCell className="whitespace-nowrap text-right tabular-nums">{t.change_run_id ? `${fmt(t.changed_m2)} m² · ${t.features} shape${t.features === 1 ? "" : "s"}` : "-"}</TableCell>
                    <TableCell className="whitespace-nowrap text-right tabular-nums">{t.change_run_id ? `${t.changed_percent.toFixed(2)}% of ${t.valid_km2.toFixed(1)} km²` : "-"}</TableCell>
                    <TableCell className="whitespace-nowrap text-right tabular-nums">{t.change_run_id ? `${(t.cloud_before_percent ?? 0).toFixed(0)}% / ${(t.cloud_after_percent ?? 0).toFixed(0)}%` : "-"}</TableCell>
                    <TableCell className={`whitespace-nowrap capitalize ${sev(t.alert)}`}>{t.alert ?? (t.change_run_id ? "none" : "-")}</TableCell>
                    <TableCell className="text-right">{t.review_link ? <Button asChild size="sm" variant="outline"><a href={t.review_link} target="_blank" rel="noreferrer"><ExternalLink className="mr-1 h-3.5 w-3.5" aria-hidden="true" />Open</a></Button> : null}</TableCell>
                  </TableRow>
                ))}
              </TableBody>
            </Table>
          </TableScroll>
        )}
      </DialogContent>
    </Dialog>
  );
}

export function TargetsDialog({ op, onClose }: { op: Operation; onClose: () => void }) {
  const [page, setPage] = useState(0);
  const size = 25;
  const data = useLoad(() => operationTargets(op.operation_id, size, page * size), [op.operation_id, page]);
  const total = data.data?.total ?? op.targets_total;
  return (
    <Dialog open onOpenChange={(o) => !o && onClose()}>
      <DialogContent className="max-h-[90vh] max-w-3xl overflow-y-auto">
        <DialogHeader>
          <DialogTitle>Targets of “{op.name}”</DialogTitle>
          <DialogDescription>{fmt(total)} in total.</DialogDescription>
        </DialogHeader>
        <ErrorNote error={data.error} onRetry={data.reload} />
        {data.loading && !data.data ? <Spinner /> : (
          <TableScroll>
            <Table>
              <TableHeader><TableRow><TableHead>Target</TableHead><TableHead>Where</TableHead><TableHead className="text-right">Tiles</TableHead><TableHead>Last queued</TableHead><TableHead>Latest image</TableHead></TableRow></TableHeader>
              <TableBody>
                {(data.data?.items ?? []).map((t) => (
                  <TableRow key={t.location_id}>
                    <TableCell className="font-medium">{t.label}</TableCell>
                    <TableCell className="whitespace-nowrap text-muted-foreground">{t.center_lat != null ? `${t.center_lat.toFixed(4)}, ${t.center_lon?.toFixed(4)} · ${((t.radius_m ?? 0) / 1000).toFixed(1)} km` : "-"}</TableCell>
                    <TableCell className="text-right tabular-nums">{t.tile_count ?? "-"}</TableCell>
                    <TableCell className="whitespace-nowrap">{t.last_queued_at ? formatDate(t.last_queued_at) : "Never"}</TableCell>
                    <TableCell className="whitespace-nowrap text-muted-foreground">{formatDate(t.last_imagery_date, "-")}</TableCell>
                  </TableRow>
                ))}
              </TableBody>
            </Table>
          </TableScroll>
        )}
        <div className="flex items-center justify-between text-sm">
          <span className="text-muted-foreground">{fmt(Math.min(total, page * size + 1))}–{fmt(Math.min(total, (page + 1) * size))} of {fmt(total)}</span>
          <div className="flex gap-2">
            <Button size="sm" variant="outline" disabled={page === 0} onClick={() => setPage(page - 1)}>Previous</Button>
            <Button size="sm" variant="outline" disabled={(page + 1) * size >= total} onClick={() => setPage(page + 1)}>Next</Button>
          </div>
        </div>
      </DialogContent>
    </Dialog>
  );
}

interface Loc { location_id: number; location_name: string; active: boolean; source: string | null; center_lat: number | null; center_lon: number | null }

/** Change an operation: its name, its corridor (border), its places (predefined) or add / take out places (new coordinates). */
export function EditOperationDialog({ op, onClose, onSaved, getMapBounds }: { op: Operation; onClose: () => void; onSaved: (message: string) => void; getMapBounds?: () => [number, number, number, number] | null }) {
  const { busy, error, run } = useAction();
  const [name, setName] = useState(op.name);
  const params = op.params as { codes?: string[]; states?: string[]; segment?: BorderSegment; india_n?: number; foreign_n?: number; block_tiles?: number; location_ids?: number[]; shape?: import("../../../lib/borders").RegionShape };
  // border
  const [codes, setCodes] = useState<Set<string>>(new Set(params.codes ?? []));
  const [indiaN, setIndiaN] = useState(String(params.india_n ?? 0));
  const [foreignN, setForeignN] = useState(String(params.foreign_n ?? 0));
  const [block, setBlock] = useState(String(params.block_tiles ?? 6));
  const stateList = useLoad(() => (op.kind === "border" ? getBorderStates() : Promise.resolve([])), []);
  const [states, setStates] = useState<Set<string>>(new Set(params.states ?? []));
  const savedStates = useMemo(() => expandStates(params.states ?? [], stateList.data ?? []), [stateList.data]);   // eslint-disable-line react-hooks/exhaustive-deps
  const [segment, setSegment] = useState<BorderSegment | null>(params.segment ?? null);
  const [plan, setPlan] = useState<BorderPlan | null>(null);
  // region
  const [region, setRegion] = useState(() => emptyRegion(params.shape, params.block_tiles ?? 6));
  const [regionPlan, setRegionPlan] = useState<RegionPlan | null>(null);
  // predefined
  const locations = useLoad(() => (op.kind === "predefined" ? call<Loc[]>("/fortress/locations") : Promise.resolve([] as Loc[])), []);
  const [picked, setPicked] = useState<Set<string>>(new Set((params.location_ids ?? []).map(String)));
  // coordinates
  const current = useLoad(() => (op.kind === "coordinates" ? operationTargets(op.operation_id, 500, 0) : Promise.resolve({ total: 0, items: [] as OperationTarget[] })), []);
  const [removed, setRemoved] = useState<Set<number>>(new Set());
  const [text, setText] = useState("");
  const parsed = useMemo(() => parseCoordinateLines(text), [text]);

  const nameOk = name.trim().length >= 2;
  const corridorChanged = op.kind === "border" && (JSON.stringify([...codes].sort()) !== JSON.stringify([...(params.codes ?? [])].sort()) || Number(indiaN) !== (params.india_n ?? 0) || Number(foreignN) !== (params.foreign_n ?? 0) || Number(block) !== (params.block_tiles ?? 6)
    || JSON.stringify([...expandStates(states, stateList.data ?? [])].sort()) !== JSON.stringify([...savedStates].sort()) || JSON.stringify(segment) !== JSON.stringify(params.segment ?? null));
  const regionChanged = op.kind === "region" && JSON.stringify([regionShape(region), Number(region.block)]) !== JSON.stringify([params.shape, params.block_tiles ?? 6]);
  const keptCoords = (current.data?.items ?? []).filter((t) => !removed.has(t.location_id)).length + parsed.rows.length;
  const placesOk = op.kind === "region" ? !regionChanged || (!!regionPlan && !regionPlan.too_many && regionPlan.targets > 0)
    : op.kind === "border" ? !corridorChanged || (!!plan && !plan.too_many && plan.targets > 0)
    : op.kind === "predefined" ? picked.size > 0
      : keptCoords > 0 && parsed.errors.length === 0;
  const changed = name.trim() !== op.name || corridorChanged || regionChanged
    || (op.kind === "predefined" && JSON.stringify([...picked].map(Number).sort((a, b) => a - b)) !== JSON.stringify([...(params.location_ids ?? [])].sort((a, b) => a - b)))
    || (op.kind === "coordinates" && (removed.size > 0 || parsed.rows.length > 0));

  const save = async () => {
    const body: Record<string, unknown> = {};
    if (name.trim() !== op.name) body.name = name.trim();
    if (regionChanged) body.region = { region: regionShape(region), block_tiles: Number(region.block) };
    if (corridorChanged) body.border = { codes: [...codes], india_n: Number(indiaN), foreign_n: Number(foreignN), block_tiles: Number(block), ...(segment ? { segment } : states.size ? { states: [...states] } : {}) };
    if (op.kind === "predefined") body.location_ids = [...picked].map(Number);
    if (op.kind === "coordinates") {
      if (removed.size) body.remove_location_ids = [...removed];
      if (parsed.rows.length) body.add_points = parsed.rows.map((r) => ({ name: r.name, lat: r.lat, lon: r.lon, radius_m: r.radius_m }));
    }
    const r = await run(() => updateOperation(op.operation_id, body));
    if (r.ok) onSaved(`Saved “${r.value.name}” (${fmt(r.value.targets_total)} targets).`);
  };

  return (
    <Dialog open onOpenChange={(o) => !o && !busy && onClose()}>
      <DialogContent className="max-h-[90vh] max-w-2xl overflow-y-auto">
        <DialogHeader>
          <DialogTitle>Edit “{op.name}”</DialogTitle>
          <DialogDescription>
            {op.kind === "border" ? "Change the name or the corridor. Blocks that stay keep their scan history." : op.kind === "region" ? "Change the name or the region. Targets that stay keep their scan history." : op.kind === "predefined" ? "Change the name or which monitored locations it scans." : "Change the name, take places out or add new coordinates."}
          </DialogDescription>
        </DialogHeader>
        <form className="space-y-4" onSubmit={(e) => { e.preventDefault(); if (changed && nameOk && placesOk) void save(); }}>
          <Field label="Operation name">{(id) => <Input id={id} value={name} onChange={(e) => setName(e.target.value)} maxLength={120} autoComplete="off" />}</Field>

          {op.kind === "region" && <RegionForm draft={region} setDraft={setRegion} onPlan={setRegionPlan} getMapBounds={getMapBounds} />}
          {op.kind === "border" && <BorderForm codes={codes} setCodes={setCodes} indiaN={indiaN} setIndiaN={setIndiaN} foreignN={foreignN} setForeignN={setForeignN} block={block} setBlock={setBlock} onPlan={setPlan} scope={{ states, setStates, segment, setSegment }} />}

          {op.kind === "predefined" && (locations.loading && !locations.data ? <Spinner /> : (
            <div className="space-y-2">
              <ErrorNote error={locations.error} onRetry={locations.reload} />
              <MultiPicker label="Monitored locations" selected={picked} onChange={setPicked} maxHeightClass="max-h-64"
                items={(locations.data ?? []).filter((l) => l.active && l.source !== "border").map((l) => ({ id: String(l.location_id), label: l.location_name, hint: l.center_lat != null ? `${l.center_lat.toFixed(3)}, ${l.center_lon?.toFixed(3)}` : undefined }))} />
              <p className="text-xs text-muted-foreground">{picked.size} selected</p>
            </div>
          ))}

          {op.kind === "coordinates" && (
            <div className="space-y-3">
              {current.loading && !current.data ? <Spinner /> : (
                <ul className="divide-y rounded-md border text-sm" aria-label="Places in this operation">
                  {(current.data?.items ?? []).map((t) => (
                    <li key={t.location_id} className={`flex items-center gap-2 px-3 py-1.5 ${removed.has(t.location_id) ? "opacity-40 line-through" : ""}`}>
                      <span className="min-w-0 flex-1 truncate">{t.label}</span>
                      <span className="text-xs text-muted-foreground">{t.center_lat?.toFixed(4)}, {t.center_lon?.toFixed(4)}</span>
                      <Button type="button" size="icon" variant="ghost" className="h-7 w-7" aria-label={removed.has(t.location_id) ? `Keep ${t.label}` : `Take ${t.label} out`} title={removed.has(t.location_id) ? "Keep" : "Take out of this operation (the location stays monitored)"}
                        onClick={() => setRemoved((r) => { const n = new Set(r); if (n.has(t.location_id)) n.delete(t.location_id); else n.add(t.location_id); return n; })}><Trash2 className="h-3.5 w-3.5" /></Button>
                    </li>
                  ))}
                </ul>
              )}
              <Field label="Add places, one per line" hint="name, latitude, longitude — optional radius in metres as a fourth value">
                {(id) => <Textarea id={id} rows={4} value={text} onChange={(e) => setText(e.target.value)} placeholder={"Galwan Valley, 34.75, 78.19"} spellCheck={false} />}
              </Field>
              {text.trim() && <p className="text-xs" aria-live="polite">{parsed.rows.length} new place{parsed.rows.length === 1 ? "" : "s"} understood{parsed.errors.length ? `; line ${parsed.errors[0].line}: ${parsed.errors[0].error}` : ""}.</p>}
            </div>
          )}

          <ErrorNote error={error} />
          <div className="flex justify-end gap-2">
            <Button type="button" variant="outline" onClick={onClose} disabled={busy}>Cancel</Button>
            <Button type="submit" disabled={!changed || !nameOk || !placesOk || busy}>{busy ? "Saving…" : "Save changes"}</Button>
          </div>
        </form>
      </DialogContent>
    </Dialog>
  );
}


/** Switch one operation to / from the automatic scan and say how often it runs. Turning it on asks for the administrator's password. */
export function AutoOperationDialog({ op, onClose, onChanged }: { op: Operation; onClose: () => void; onChanged: (message: string) => void }) {
  const [password, setPassword] = useState("");
  const [batch, setBatch] = useState(String(op.auto_batch || 100));
  const [sched, setSched] = useState<ScheduleValue>(() => scheduleOf({ frequency: op.auto_frequency, weekdays: op.auto_weekdays, monthday: op.auto_monthday }));
  const { busy, error, run } = useAction();
  const size = Math.floor(Number(batch));
  const valid = Number.isInteger(size) && size >= 1 && size <= 500;
  const scheduleOk = sched.frequency !== "weekly" || sched.weekdays.length > 0;
  const schedule = sched;
  const turnOn = async () => {
    if (!valid || !password || !scheduleOk) return;
    const r = await run(() => setOperationAuto(op.operation_id, true, password, size, schedule));
    if (r.ok) onChanged(`“${op.name}” now scans ${size} targets ${r.value.schedule_text}.`);
  };
  const saveSchedule = async () => {
    if (!valid || !scheduleOk) return;
    const r = await run(() => setOperationAuto(op.operation_id, null, "", size, schedule));
    if (r.ok) onChanged(`“${op.name}” now scans ${size} targets ${r.value.schedule_text}.`);
  };
  const turnOff = async () => {
    const r = await run(() => setOperationAuto(op.operation_id, false));
    if (r.ok) onChanged(`“${op.name}” no longer scans by itself.`);
  };
  const picker = <SchedulePicker value={sched} onChange={setSched} />;
  const batchField = <Field label="Targets per scan" hint="1–500. The batch moves on each time until everything has been scanned, then starts again.">{(id) => <Input id={id} type="number" min={1} max={500} inputMode="numeric" value={batch} onChange={(e) => setBatch(e.target.value)} />}</Field>;
  return (
    <Dialog open onOpenChange={(o) => !o && !busy && onClose()}>
      <DialogContent>
        <DialogHeader>
          <DialogTitle>{op.auto_enabled ? "Automatic scan is ON" : "Scan this automatically"}</DialogTitle>
          <DialogDescription>
            {op.auto_enabled
              ? `“${op.name}” scans ${op.auto_batch} of its targets ${op.schedule_text}, at the time set under Scan settings, starting with the ones scanned longest ago.`
              : "Choose a daily, weekly or monthly schedule for this operation's targets. Scans start at the time set under Scan settings. Enter your password to confirm."}
          </DialogDescription>
        </DialogHeader>
        {op.auto_enabled ? (
          <div className="space-y-3">
            {picker}
            {batchField}
            <ErrorNote error={error} />
            <div className="flex flex-wrap justify-end gap-2">
              <Button variant="outline" onClick={onClose} disabled={busy}>Close</Button>
              <Button variant="outline" onClick={() => void turnOff()} disabled={busy}>Turn off</Button>
              <Button onClick={() => void saveSchedule()} disabled={busy || !valid || !scheduleOk}>{busy ? "Working…" : "Save schedule"}</Button>
            </div>
          </div>
        ) : (
          <form className="space-y-3" onSubmit={(e) => { e.preventDefault(); void turnOn(); }}>
            {picker}
            {batchField}
            <Field label="Your password">{(id) => <Input id={id} type="password" autoComplete="current-password" autoFocus value={password} onChange={(e) => setPassword(e.target.value)} />}</Field>
            <ErrorNote error={error} />
            <div className="flex justify-end gap-2">
              <Button type="button" variant="outline" onClick={onClose} disabled={busy}>Cancel</Button>
              <Button type="submit" disabled={busy || !password || !valid || !scheduleOk}>{busy ? "Checking…" : "Turn on"}</Button>
            </div>
          </form>
        )}
      </DialogContent>
    </Dialog>
  );
}
