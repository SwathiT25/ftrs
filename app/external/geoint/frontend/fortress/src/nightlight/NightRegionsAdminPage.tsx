/** Administration > Places & regions in the night-light workspace. Same page as the satellite Places page: summary cards, search by name or number, a table with where each region is, who added it and
 *  whether it is watched, an Add form by coordinates, Excel export and import (previewed first), edit (move / resize), history, watch switch and remove. Areas are also drawn on the map (Regions panel). */
import { useMemo, useState } from "react";
import { Button, Dialog, DialogContent, DialogDescription, DialogHeader, DialogTitle, Input, Table, TableBody, TableCell, TableHead, TableHeader, TableRow } from "@geoint/ui";
import { Download, Eye, EyeOff, FileSpreadsheet, History, MapPin, Pencil, Plus, Trash2 } from "lucide-react";
import { parseCoordinatesFull } from "../lib/coordinates";
import { formatDate } from "@app/lib/date-format";
import { Badge, Card, ConfirmDialog, EmptyState, ErrorNote, Field, PageHeader, Spinner, TableScroll, useAction, useLoad, useNotice } from "@app/admin/ui";
import { addBoxRegion, allRegionsDailyExportUrl, deleteRegion, downloadDailyExport, downloadRegionSheet, fetchRegions, fetchSeries, patchRegion, regionSeriesExportUrl, type RegionRow, type RegionShapeKind } from "./api";
import { NightRegionsImportDialog } from "./NightRegionsImportDialog";
import { addedBy, halfWidthKm, matchRegion, regionShape, whereText } from "./regions-logic";
import { changeText, dayText, radianceText } from "./logic";
import { useCan } from "@app/access/SessionContext";

function RegionDialog({ existing, taken, onClose, onSaved }: { existing: RegionRow | null; taken: string[]; onClose: () => void; onSaved: (message: string) => void }) {
  const existingShape = existing ? regionShape(existing) : "circle";
  const editableGeo = existing ? existingShape !== "drawn" : true;             // a drawn outline keeps its shape: only its name changes
  const [name, setName] = useState(existing?.name ?? "");
  const [shape, setShape] = useState<RegionShapeKind>(existingShape === "drawn" ? "box" : existingShape);
  const [coords, setCoords] = useState(existing ? `${existing.lat.toFixed(6)}, ${existing.lon.toFixed(6)}` : "");
  const [km, setKm] = useState(existing && editableGeo ? String(Math.round(halfWidthKm(existing) * 10) / 10) : "20");
  const { busy, error, run } = useAction();
  const parsed = coords.trim() ? parseCoordinatesFull(coords) : null;
  const kmNum = shape === "point" ? 0.25 : Number(km);
  const kmOk = shape === "point" || (Number.isFinite(kmNum) && kmNum >= 0.5 && kmNum <= 500);
  const norm = (s: string) => s.toLowerCase().replace(/[^a-z0-9]/g, "");
  const duplicate = name.trim().length > 1 && taken.some((t) => norm(t) === norm(name) && norm(t) !== norm(existing?.name ?? ""));
  const pointOk = parsed !== null && !("error" in parsed);
  const valid = name.trim().length >= 2 && !duplicate && (!editableGeo || (pointOk && kmOk));

  const submit = async () => {
    if (!valid) return;
    const p = parsed && !("error" in parsed) ? parsed : null;
    const r = await run(async () => {
      if (!existing) { await addBoxRegion({ name: name.trim(), latitude: p!.lat, longitude: p!.lon, half_width_km: kmNum, shape }); return `Added "${name.trim()}". Switch Watched on to be alerted.`; }
      const moved = editableGeo && p && (shape !== existingShape || Math.abs(p.lat - existing.lat) > 1e-6 || Math.abs(p.lon - existing.lon) > 1e-6 || Math.abs(kmNum - halfWidthKm(existing)) > 0.05);
      await patchRegion(existing.region_id, { ...(name.trim() !== existing.name ? { name: name.trim() } : {}), ...(moved ? { latitude: p!.lat, longitude: p!.lon, half_width_km: kmNum, shape } : {}) });
      return `Saved "${name.trim()}".${moved ? " Its earlier measurements were of the old area; they are measured again from the next night." : ""}`;
    });
    if (r.ok) onSaved(r.value);
  };

  return (
    <Dialog open onOpenChange={(o) => !o && !busy && onClose()}>
      <DialogContent>
        <DialogHeader>
          <DialogTitle>{existing ? "Edit region" : "Add a region"}</DialogTitle>
          <DialogDescription>{existing ? "Change its name, geometry shape, coordinates, or size." : "Add a point (~0.5 km), circle, or square box by coordinates, or draw a custom polygon on the map."}</DialogDescription>
        </DialogHeader>
        <form className="space-y-3" onSubmit={(e) => { e.preventDefault(); void submit(); }}>
          <Field label="Name" hint={duplicate ? undefined : "How it appears for everyone, e.g. Korla power plant"}>
            {(id) => <Input id={id} value={name} onChange={(e) => setName(e.target.value)} autoComplete="off" autoFocus maxLength={80} aria-invalid={duplicate} />}
          </Field>
          {duplicate && <p role="alert" className="text-xs text-destructive">A region with this name already exists.</p>}
          <Field label="Coordinates (latitude, longitude)" hint={parsed && "error" in parsed ? <span className="text-destructive">{parsed.error}</span> : "Enter in any format: DD (34.65, 78.59), DMS (34° 38′ 46″ N, 78° 35′ 24″ E), or DDM (34° 38.767′ N, 78° 35.4′ E)"}>
            {(id) => <Input id={id} value={coords} onChange={(e) => setCoords(e.target.value)} placeholder="34.65, 78.59" autoComplete="off" inputMode="decimal" disabled={!editableGeo} />}
          </Field>
          {pointOk && <p className="text-xs text-emerald-600" aria-live="polite">✓ Parsed as: <span className="font-mono">{(parsed as { lat: number; lon: number }).lat.toFixed(6)}°, {(parsed as { lat: number; lon: number }).lon.toFixed(6)}°</span> (Decimal Degrees)</p>}
          {editableGeo && (
            <Field label="Geometry" hint={shape === "point" ? "Covers a ~0.5 km circular footprint around the coordinate." : shape === "circle" ? "True circular polygon around the coordinate." : "Axis-aligned square box around the coordinate."}>
              {() => (
                <div className="grid grid-cols-3 gap-2">
                  {([["circle", "Circle"], ["point", "Point (~0.5 km)"], ["box", "Square box"]] as const).map(([val, label]) => (
                    <button key={val} type="button" onClick={() => setShape(val)} className={`rounded-md border px-2.5 py-1.5 text-xs font-medium ${shape === val ? "border-primary bg-primary/10 text-primary" : "border-input hover:bg-muted"}`}>
                      {label}
                    </button>
                  ))}
                </div>
              )}
            </Field>
          )}
          {editableGeo && shape !== "point" && (
            <Field label={shape === "circle" ? "Radius (km)" : "Half-width (km)"} hint={kmOk ? `About ${(kmNum * 2).toFixed(1)} km across` : <span className="text-destructive">Between 0.5 and 500</span>}>
              {(id) => <Input id={id} type="number" min={0.5} max={500} step={0.5} value={km} onChange={(e) => setKm(e.target.value)} />}
            </Field>
          )}
          {!editableGeo && <p className="text-xs text-muted-foreground" role="note">This is a drawn outline: it is measured inside its real shape, so its position and size are not edited here. Only its name can change.</p>}
          <ErrorNote error={error} />
          <div className="flex justify-end gap-2">
            <Button type="button" variant="outline" onClick={onClose} disabled={busy}>Cancel</Button>
            <Button type="submit" disabled={!valid || busy}>{busy ? "Saving…" : existing ? "Save" : "Add region"}</Button>
          </div>
        </form>
      </DialogContent>
    </Dialog>
  );
}

/** Every night this region was measured: the light, and how it changed against its own normal. */
function RegionHistoryDialog({ region, onClose }: { region: RegionRow; onClose: () => void }) {
  const series = useLoad(() => fetchSeries(region.region_id), [region.region_id], 0);
  const { busy, run } = useAction();
  const pts = [...(series.data?.points ?? [])].reverse();
  return (
    <Dialog open onOpenChange={(o) => !o && onClose()}>
      <DialogContent className="max-w-4xl">
        <DialogHeader>
          <div className="flex flex-wrap items-center justify-between gap-2 pr-6">
            <div>
              <DialogTitle>Night history of {region.name}</DialogTitle>
              <DialogDescription>Each night this region was measured. A night where little of it was seen is not trusted and never raises an alert.</DialogDescription>
            </div>
            {pts.length > 0 && (
              <div className="flex items-center gap-1.5">
                <Button size="sm" variant="outline" disabled={busy} onClick={() => void run(() => downloadDailyExport(regionSeriesExportUrl(region.region_id, "csv"), `nightlight-${region.region_id}-daily.csv`))}><Download className="mr-1 h-3.5 w-3.5" aria-hidden="true" />CSV</Button>
                <Button size="sm" variant="outline" disabled={busy} onClick={() => void run(() => downloadDailyExport(regionSeriesExportUrl(region.region_id, "xlsx"), `nightlight-${region.region_id}-daily.xlsx`))}><FileSpreadsheet className="mr-1 h-3.5 w-3.5" aria-hidden="true" />Excel</Button>
              </div>
            )}
          </div>
        </DialogHeader>
        <ErrorNote error={series.error} />
        {series.loading && !series.data && <Spinner />}
        {series.data && pts.length === 0 && <p className="py-6 text-center text-sm text-muted-foreground">Not measured yet. The next night that is delivered measures it.</p>}
        {pts.length > 0 && (
          <div className="max-h-96 overflow-auto"><TableScroll>
            <Table>
              <TableHeader><TableRow><TableHead>Night</TableHead><TableHead>Satellite</TableHead><TableHead className="text-right">Mean</TableHead><TableHead className="text-right">Median</TableHead><TableHead className="text-right">P90</TableHead><TableHead className="text-right">Peak</TableHead><TableHead className="text-right">Sum</TableHead><TableHead className="text-right">Seen</TableHead><TableHead>Change</TableHead></TableRow></TableHeader>
              <TableBody>{pts.map((p) => (
                <TableRow key={`${p.date}-${p.satellite}`}>
                  <TableCell className="whitespace-nowrap tabular-nums">{dayText(p.date)}</TableCell>
                  <TableCell className="text-xs uppercase text-muted-foreground">{p.satellite}</TableCell>
                  <TableCell className="text-right tabular-nums">{radianceText(p.mean)}</TableCell>
                  <TableCell className="text-right tabular-nums">{radianceText(p.median)}</TableCell>
                  <TableCell className="text-right tabular-nums">{radianceText(p.p90)}</TableCell>
                  <TableCell className="text-right tabular-nums">{radianceText(p.max)}</TableCell>
                  <TableCell className="text-right tabular-nums">{radianceText(p.sum)}</TableCell>
                  <TableCell className="text-right tabular-nums">{p.observed_percent.toFixed(0)}%</TableCell>
                  <TableCell className="text-xs text-muted-foreground">{changeText(p.change_percent)}</TableCell>
                </TableRow>))}</TableBody>
            </Table>
          </TableScroll></div>)}
      </DialogContent>
    </Dialog>
  );
}

export default function NightRegionsAdminPage() {
  const notice = useNotice();
  const { busy, error, run } = useAction();
  const canManage = useCan("fortress_sicd.nightlight.manage");
  const regions = useLoad(fetchRegions, [], 0);
  const [q, setQ] = useState("");
  const [dialog, setDialog] = useState<{ existing: RegionRow | null } | null>(null);
  const [importing, setImporting] = useState(false);
  const [history, setHistory] = useState<RegionRow | null>(null);
  const [confirm, setConfirm] = useState<{ kind: "remove" | "unwatch"; r: RegionRow } | null>(null);
  const all = regions.data ?? [];
  const rows = useMemo(() => all.filter((r) => matchRegion(r, q)), [all, q]);
  const watched = all.filter((r) => r.watched).length;
  const measured = all.filter((r) => r.latest).length;

  const toggle = async (r: RegionRow) => {
    const res = await run(() => patchRegion(r.region_id, { watched: !r.watched }));
    if (res.ok) { notice.show(`${r.name} is now ${r.watched ? "not watched" : "watched for alerts"}.`); regions.reload(); }
  };

  return (
    <div className="space-y-4">
      <PageHeader
        title="Regions"
        description={regions.data ? `${all.length} night-light regions · ${watched} watched for alerts` : "The regions night light measures. A watched region raises an alert when its light drops or surges against its own normal."}
        actions={<>
          <Button type="button" variant="outline" onClick={() => void run(() => downloadDailyExport(allRegionsDailyExportUrl("csv"), "nightlight-daily-values.csv"))} disabled={!all.length}><Download className="mr-1 h-4 w-4" aria-hidden="true" />Daily CSV</Button>
          <Button type="button" variant="outline" onClick={() => void run(() => downloadDailyExport(allRegionsDailyExportUrl("xlsx"), "nightlight-daily-values.xlsx"))} disabled={!all.length}><FileSpreadsheet className="mr-1 h-4 w-4" aria-hidden="true" />Daily Excel</Button>
          <Button type="button" variant="outline" onClick={() => void run(() => downloadRegionSheet(false))} disabled={!all.length}><Download className="mr-1 h-4 w-4" aria-hidden="true" />Regions</Button>
          {canManage && <Button type="button" variant="outline" onClick={() => setImporting(true)}><FileSpreadsheet className="mr-1 h-4 w-4" aria-hidden="true" />Import from Excel</Button>}
          <Button onClick={() => setDialog({ existing: null })}><Plus className="mr-1 h-4 w-4" aria-hidden="true" />Add region</Button>
        </>}
      />
      {notice.node}
      <ErrorNote error={error ?? regions.error} onRetry={regions.reload} />
      {regions.data && <div className="grid gap-3 sm:grid-cols-3">
        <Card><p className="text-xs font-medium uppercase tracking-wide text-muted-foreground">Total regions</p><p className="mt-1 text-2xl font-semibold tabular-nums">{all.length}</p><p className="text-xs text-muted-foreground">{all.filter((r) => r.kind === "drawn").length} added or drawn · {all.filter((r) => r.kind === "preset").length} JPSS presets</p></Card>
        <Card><p className="text-xs font-medium uppercase tracking-wide text-muted-foreground">Watched</p><p className="mt-1 text-2xl font-semibold tabular-nums">{watched}</p><p className="text-xs text-muted-foreground">Judged every night, raise alerts</p></Card>
        <Card><p className="text-xs font-medium uppercase tracking-wide text-muted-foreground">Measured</p><p className="mt-1 text-2xl font-semibold tabular-nums">{measured}</p><p className="text-xs text-muted-foreground">Have at least one measured night</p></Card>
      </div>}
      <Card className="p-3"><Input value={q} onChange={(e) => setQ(e.target.value)} placeholder="Search regions by name or number" aria-label="Search regions" /></Card>
      {regions.loading && !regions.data ? <Spinner /> : rows.length === 0 ? (
        <EmptyState title={q ? "No region matches your search" : "No regions yet"} hint={q ? undefined : "Add the first one to start measuring it."}>
          {!q && <Button onClick={() => setDialog({ existing: null })}>Add region</Button>}
        </EmptyState>
      ) : (
        <Card className="p-0">
          <TableScroll>
            <Table>
              <TableHeader><TableRow><TableHead>Name</TableHead><TableHead>Where</TableHead><TableHead className="text-right">Latest mean</TableHead><TableHead>Latest night</TableHead><TableHead>Added by</TableHead><TableHead>Status</TableHead><TableHead className="text-right">Actions</TableHead></TableRow></TableHeader>
              <TableBody>
                {rows.map((r) => (
                  <TableRow key={r.region_id}>
                    <TableCell className="min-w-[12rem] break-words font-medium"><MapPin className="mr-1 inline h-3.5 w-3.5 text-muted-foreground" aria-hidden="true" />{r.name}<span className="ml-2 text-xs text-muted-foreground">#{r.region_id}</span></TableCell>
                    <TableCell className="whitespace-nowrap text-muted-foreground">{whereText(r)}</TableCell>
                    <TableCell className="text-right tabular-nums">{r.latest ? `${radianceText(r.latest.mean)} nW` : "-"}</TableCell>
                    <TableCell className="whitespace-nowrap text-muted-foreground">{r.latest ? formatDate(r.latest.date, "-") : "not measured"}</TableCell>
                    <TableCell className="min-w-[8rem] text-xs text-muted-foreground">{addedBy(r)}{r.created_at ? <span className="block">{formatDate(r.created_at, "")}</span> : null}</TableCell>
                    <TableCell>{r.watched ? <Badge tone="ok">Watched</Badge> : <Badge tone="neutral">Not watched</Badge>}</TableCell>
                    <TableCell className="text-right">
                      <div className="flex justify-end gap-1">
                        <Button size="sm" variant="ghost" onClick={() => setHistory(r)} aria-label={`Night history of ${r.name}`} title="Every night this region was measured"><History className="h-4 w-4" /></Button>
                        {canManage && <>
                          <Button size="sm" variant="ghost" onClick={() => setDialog({ existing: r })} aria-label={`Edit ${r.name}`} title="Edit its name, where it is and how far it reaches"><Pencil className="h-4 w-4" /></Button>
                          <Button size="sm" variant="ghost" disabled={busy} onClick={() => (r.watched ? setConfirm({ kind: "unwatch", r }) : void toggle(r))} aria-label={`${r.watched ? "Stop watching" : "Watch"} ${r.name}`} title={r.watched ? "Stop watching (no more alerts)" : "Watch for alerts"}>{r.watched ? <EyeOff className="h-4 w-4" /> : <Eye className="h-4 w-4" />}</Button>
                        </>}
                        {canManage && r.kind === "drawn" && <Button size="sm" variant="ghost" onClick={() => setConfirm({ kind: "remove", r })} aria-label={`Remove ${r.name}`} title="Remove this region and its history"><Trash2 className="h-4 w-4" /></Button>}
                      </div>
                    </TableCell>
                  </TableRow>))}
              </TableBody>
            </Table>
          </TableScroll>
        </Card>)}
      {dialog && <RegionDialog existing={dialog.existing} taken={all.map((r) => r.name)} onClose={() => setDialog(null)} onSaved={(m) => { setDialog(null); notice.show(m); regions.reload(); }} />}
      {importing && canManage && <NightRegionsImportDialog onClose={() => setImporting(false)} onDone={(m) => { setImporting(false); notice.show(m); regions.reload(); }} />}
      {history && <RegionHistoryDialog region={history} onClose={() => setHistory(null)} />}
      {confirm && (
        <ConfirmDialog
          open
          onOpenChange={(o) => !o && setConfirm(null)}
          title={confirm.kind === "remove" ? `Remove ${confirm.r.name}?` : `Stop watching ${confirm.r.name}?`}
          description={confirm.kind === "remove" ? "It was added here, so it can be removed completely. Its night history is removed with it." : "It stays in the list and on the map but is no longer judged each night, so it raises no alerts."}
          confirmLabel={confirm.kind === "remove" ? "Remove" : "Stop watching"}
          destructive={confirm.kind === "remove"}
          onConfirm={async () => {
            if (confirm.kind === "remove") { await deleteRegion(confirm.r.region_id); notice.show(`Removed ${confirm.r.name}.`); regions.reload(); }
            else await toggle(confirm.r);
            setConfirm(null);
          }}
        />)}
    </div>
  );
}
