import { useMemo, useState } from "react";
import { formatDate } from "@app/lib/date-format";
import { Button, Dialog, DialogContent, DialogDescription, DialogHeader, DialogTitle, Input, Table, TableBody, TableCell, TableHead, TableHeader, TableRow } from "@geoint/ui";
import { Download, FileSpreadsheet, GitCompare, Hexagon, History, ImagePlus, MapPin, Pencil, Plus, Power, Trash2 } from "lucide-react";
import { call } from "../lib/api";
import { parseCoordinates, parseCoordinatesFull } from "../lib/coordinates";
import { Badge, Card, ConfirmDialog, EmptyState, ErrorNote, Field, PageHeader, Spinner, TableScroll, useAction, useLoad, useNotice } from "@app/admin/ui";
import { deleteOwnFortressLocation, downloadFortressPlaces } from "../lib/fortress";
import { LocationsImportDialog } from "./LocationsImportDialog";
import { UploadPictureDialog } from "@app/features/monitoring/UploadPictureDialog";
import { CompareNoPositionPanel } from "@app/features/monitoring/CompareNoPositionPanel";
import { AddAreaDialog } from "@app/features/monitoring/AddAreaDialog";
import { ScanHistoryDialog } from "@app/features/monitoring/ScanHistoryDialog";
import { placeWhereText } from "@app/features/monitoring/areas";
import { markerChip, markerNote, type Marker } from "@app/features/monitoring/marker";
import { PasswordConfirmDialog } from "@app/features/monitoring/PasswordConfirmDialog";
import { useCan, useSession } from "@app/access/SessionContext";

interface Loc {
  location_id: number;
  location_name: string;
  active: boolean;
  source: string | null;
  center_lat: number | null;
  center_lon: number | null;
  radius_m: number | null;
  geometry_type?: string | null;
  aoi_geojson?: unknown;
  marker?: Marker | null;
  square_mode?: string | null;
  last_imagery_date: string | null;
  created_by?: string | null;
  created_at?: string | null;
  updated_by?: string | null;
  updated_at?: string | null;
}

function LocationDialog({ existing, taken, onClose, onSaved }: { existing: Loc | null; taken: string[]; onClose: () => void; onSaved: (message: string) => void }) {
  const [name, setName] = useState(existing?.location_name ?? "");
  const [coords, setCoords] = useState(existing && existing.center_lat != null ? `${existing.center_lat}, ${existing.center_lon}` : "");
  const [radius, setRadius] = useState(String(existing?.radius_m ?? 3000));
  const [confirmingAdd, setConfirmingAdd] = useState(false);
  const { busy, error, run } = useAction();
  const parsed = coords.trim() ? parseCoordinatesFull(coords) : null;
  const radiusNum = Number(radius);
  const radiusOk = Number.isFinite(radiusNum) && radiusNum >= 100 && radiusNum <= 100000;
  const norm = (s: string) => s.toLowerCase().replace(/[^a-z0-9]/g, "");
  const nameLocked = existing !== null && existing.source !== "ui";      // original sectors keep their source folder name
  const duplicate = name.trim().length > 1 && taken.some((t) => norm(t) === norm(name) && norm(t) !== norm(existing?.location_name ?? ""));
  const drawn = existing?.geometry_type === "polygon";                      // a drawn area keeps its outline: only its name can change here
  const valid = name.trim().length >= 2 && !duplicate && (drawn || (parsed !== null && !("error" in parsed) && radiusOk));

  const submit = async () => {
    if (!valid) return;
    if (!existing) {
      if (!parsed || "error" in parsed) return;
      setConfirmingAdd(true);
      return;
    }
    const r = await run(async () => {
      if (!nameLocked && name.trim() !== existing.location_name) await call(`/fortress/locations/${existing.location_id}`, { method: "PUT", body: JSON.stringify({ location_name: name.trim() }) });
      if (!drawn && parsed && !("error" in parsed) && (parsed.lat !== existing.center_lat || parsed.lon !== existing.center_lon || radiusNum !== existing.radius_m)) {
        await call(`/fortress/locations/${existing.location_id}/aoi`, { method: "POST", body: JSON.stringify({ center_lat: parsed.lat, center_lon: parsed.lon, radius_m: radiusNum, square_mode: existing.square_mode === "inscribed" ? "inscribed" : "bounding" }) });
      }
      return `Saved "${name.trim()}".`;
    });
    if (r.ok) onSaved(r.value);
  };

  const confirmCreate = async (password: string) => {
    if (!valid || !parsed || "error" in parsed) return;
    const made = await call<Loc>("/fortress/locations", {
      method: "POST",
      body: JSON.stringify({
        location_name: name.trim(),
        center_lat: parsed.lat,
        center_lon: parsed.lon,
        radius_m: radiusNum,
        password,
      }),
    });
    setConfirmingAdd(false);
    onSaved(`Added "${made.location_name}" (sector #${made.location_id}). It is yours to see now; give it to others under Regions.`);
  };

  return (
    <>
      <Dialog open onOpenChange={(o) => !o && !busy && onClose()}>
        <DialogContent>
          <DialogHeader>
            <DialogTitle>{existing ? "Edit place" : "Add a place"}</DialogTitle>
            <DialogDescription>{existing ? "Change where it is and how far it is watched (the scan area)." : "Add a place anywhere on the map, even outside your assigned places. It appears in your place list right away; imagery follows with the next scan or ingest."}</DialogDescription>
          </DialogHeader>
          <form className="space-y-3" onSubmit={(e) => { e.preventDefault(); void submit(); }}>
            <Field label="Name" hint={nameLocked ? "The name of an original sector follows its imagery folder and cannot be changed here. Where it is and how far it is watched can." : duplicate ? undefined : "How it appears for everyone, e.g. Galwan Valley"}>
              {(id) => <Input id={id} value={name} onChange={(e) => setName(e.target.value)} autoComplete="off" autoFocus={!nameLocked} maxLength={120} aria-invalid={duplicate} disabled={nameLocked} />}
            </Field>
            {duplicate && <p role="alert" className="text-xs text-destructive">A place with this name already exists.</p>}
            <Field label="Coordinates (latitude, longitude)" hint={parsed && "error" in parsed ? <span className="text-destructive">{parsed.error}</span> : "Enter in any format: DD (34.65, 78.59), DMS (34° 38′ 46″ N, 78° 35′ 24″ E), or DDM (34° 38.767′ N, 78° 35.4′ E)"}>
              {(id) => <Input id={id} value={coords} onChange={(e) => setCoords(e.target.value)} placeholder="34.65, 78.59" autoComplete="off" inputMode="decimal" disabled={drawn} />}
            </Field>
            {parsed && !("error" in parsed) && (
              <p className="text-xs text-emerald-600" aria-live="polite">
                ✓ Parsed as: <span className="font-mono">{parsed.lat.toFixed(6)}°, {parsed.lon.toFixed(6)}°</span> (Decimal Degrees)
              </p>
            )}
            <Field label="Watch radius (metres)" hint={radiusOk ? `About ${(radiusNum * 2 / 1000).toFixed(1)} km across` : <span className="text-destructive">Between 100 and 100000</span>}>
              {(id) => <Input id={id} type="number" min={100} max={100000} step={100} value={radius} onChange={(e) => setRadius(e.target.value)} disabled={drawn} />}
            </Field>
            {drawn && <p className="text-xs text-muted-foreground" role="note">This is a drawn area: it is watched inside its real outline, so its position and radius are not edited here. To change the outline, add it again with “Add an area”.</p>}
            {nameLocked && <p className="text-xs text-muted-foreground">Moving or resizing the scan area starts a new area for this sector: the next scan compares against imagery of the new area once it exists.</p>}
            <ErrorNote error={error} />
            <div className="flex justify-end gap-2">
              <Button type="button" variant="outline" onClick={onClose} disabled={busy}>Cancel</Button>
              <Button type="submit" disabled={!valid || busy}>{busy ? "Saving…" : existing ? "Save" : "Add place"}</Button>
            </div>
          </form>
        </DialogContent>
      </Dialog>
      {confirmingAdd && (
        <PasswordConfirmDialog
          open
          title="Confirm adding place"
          description={`1 location to be added: "${name.trim()}". Enter your password to confirm.`}
          confirmLabel="Add place"
          onCancel={() => setConfirmingAdd(false)}
          onConfirm={(password) => confirmCreate(password)}
        />
      )}
    </>
  );
}

/** The "Last good scan" cell: the state chip, the date of the last scan that finished completely and, when the newest scan failed, why. */
function MarkerCell({ marker }: { marker?: Marker | null }) {
  const chip = markerChip(marker);
  const note = markerNote(marker, (v) => formatDate(v));
  return (
    <div className="space-y-0.5">
      <Badge tone={chip.tone}>{chip.label}</Badge>
      {note && <p className={`text-xs ${marker?.state === "failing" ? "text-destructive" : "text-muted-foreground"}`}>{note}</p>}
    </div>
  );
}

export default function LocationsPage() {
  const { session } = useSession();
  const canManage = useCan("geoint.locations.manage");
  const canAudit = useCan("geoint.admin.audit");              // scan activity is administration-only
  const canCreate = useCan("geoint.locations.create");
  const canExport = useCan("geoint.export");
  const canScan = useCan("geoint.scan.run");
  const data = useLoad(async () => {
    const ops = await call<Loc[]>("/fortress/locations?active_only=false");
    const mosaics = await call<{ locations: { location_id: number; mosaic_count: number }[] }>("/mosaics/locations").catch(() => ({ locations: [] }));   // the server only lists the places this person may see
    const counts = new Map(mosaics.locations.map((m) => [m.location_id, m.mosaic_count]));
    return ops.map((l) => ({ ...l, images: counts.get(l.location_id) ?? 0 }));
  }, []);
  const [q, setQ] = useState("");
  const [dialog, setDialog] = useState<{ existing: Loc | null } | null>(null);
  const [confirm, setConfirm] = useState<{ kind: "remove" | "toggle"; loc: Loc } | null>(null);
  const [importing, setImporting] = useState(false);
  const [uploading, setUploading] = useState(false);
  const [addingArea, setAddingArea] = useState(false);
  const [history, setHistory] = useState<Loc | null>(null);
  const [comparing, setComparing] = useState<{ preload: File[] } | null>(null);
  const notice = useNotice();
  const { busy, error, run } = useAction();

  const rows = useMemo(() => {
    const needle = q.trim().toLowerCase();
    return (data.data ?? []).filter((l) => !needle || l.location_name.toLowerCase().includes(needle) || String(l.location_id) === needle);
  }, [data.data, q]);
  const ownActors = new Set([`user:${session.user.email}`, `user:${session.user.id}`].map((value) => value.toLowerCase()));
  const isOwnPlace = (place: Loc) => Boolean(place.created_by && ownActors.has(place.created_by.toLowerCase()));
  const activeCount = (data.data ?? []).filter((l) => l.active).length;
  const imageryPlaces = (data.data ?? []).filter((l) => (l.images ?? 0) > 0).length;

  const exportRows = () => void run(() => downloadFortressPlaces(false));

  const toggle = async (l: Loc) => {
    const r = await run(() => call(`/fortress/locations/${l.location_id}`, { method: "PUT", body: JSON.stringify({ active: !l.active }) }));
    if (r.ok) { notice.show(`${l.location_name} is now ${l.active ? "disabled for scans" : "enabled for scans"}.`); data.reload(); }
  };

  return (
    <div className="space-y-4">
      <PageHeader
        title="Administration"
        description={data.data ? canManage ? `${data.data.length} monitored places · ${activeCount} included in scans` : `${data.data.length} assigned places · ${activeCount} active` : canManage ? "Manage the places used by maps, monitoring and alerts." : "Places you are allowed to work on."}
        actions={<>
          {canManage && canExport && <Button type="button" variant="outline" onClick={exportRows} disabled={!data.data?.length}><Download className="mr-1 h-4 w-4" aria-hidden="true" />Excel</Button>}
          {canCreate && <Button type="button" variant="outline" onClick={() => setImporting(true)}><FileSpreadsheet className="mr-1 h-4 w-4" aria-hidden="true" />Import from Excel</Button>}
          {canCreate && <Button type="button" variant="outline" onClick={() => setAddingArea(true)}><Hexagon className="mr-1 h-4 w-4" aria-hidden="true" />Add an area</Button>}
          {canScan && <Button type="button" variant="outline" onClick={() => setUploading(true)}><ImagePlus className="mr-1 h-4 w-4" aria-hidden="true" />Upload picture</Button>}
          {canScan && <Button type="button" variant="outline" onClick={() => setComparing({ preload: [] })}><GitCompare className="mr-1 h-4 w-4" aria-hidden="true" />Compare without position</Button>}
          {canCreate && <Button onClick={() => setDialog({ existing: null })}><Plus className="mr-1 h-4 w-4" aria-hidden="true" />Add place</Button>}
        </>}
      />
      {notice.node}
      <ErrorNote error={error ?? data.error} onRetry={data.reload} />
      {data.data && <div className="grid gap-3 sm:grid-cols-3">
        <Card><p className="text-xs font-medium uppercase tracking-wide text-muted-foreground">{canManage ? "Total places" : "Your places"}</p><p className="mt-1 text-2xl font-semibold tabular-nums">{data.data.length}</p><p className="text-xs text-muted-foreground">{canManage ? "Available in the admin catalogue" : "Assigned to you or added by you"}</p></Card>
        <Card><p className="text-xs font-medium uppercase tracking-wide text-muted-foreground">Scan coverage</p><p className="mt-1 text-2xl font-semibold tabular-nums">{activeCount}</p><p className="text-xs text-muted-foreground">Included in scheduled scans</p></Card>
        <Card><p className="text-xs font-medium uppercase tracking-wide text-muted-foreground">With imagery</p><p className="mt-1 text-2xl font-semibold tabular-nums">{imageryPlaces}</p><p className="text-xs text-muted-foreground">Have at least one picture</p></Card>
      </div>}
      <Card className="p-3"><Input value={q} onChange={(e) => setQ(e.target.value)} placeholder="Search places by name or number" aria-label="Search places" /></Card>
      {data.loading && !data.data ? <Spinner /> : rows.length === 0 ? (
        <EmptyState title={q ? "No place matches your search" : "No places yet"} hint={q ? undefined : "Add the first one to start monitoring it."}>
          {!q && canCreate && <Button onClick={() => setDialog({ existing: null })}>Add place</Button>}
        </EmptyState>
      ) : (
        <Card className="p-0">
          <TableScroll>
            <Table>
              <TableHeader><TableRow><TableHead>Name</TableHead><TableHead>Where</TableHead><><TableHead className="text-right">Images</TableHead><TableHead>Latest image</TableHead></><TableHead>Last good scan</TableHead><TableHead>Added by</TableHead>{canManage && <TableHead>Last changed by</TableHead>}<TableHead>Status</TableHead><TableHead className="text-right">Actions</TableHead></TableRow></TableHeader>
              <TableBody>
                {rows.map((l) => (
                  <TableRow key={l.location_id}>
                    <TableCell className="min-w-[12rem] break-words font-medium"><MapPin className="mr-1 inline h-3.5 w-3.5 text-muted-foreground" aria-hidden="true" />{l.location_name}<span className="ml-2 text-xs text-muted-foreground">#{l.location_id}</span>{l.source === "ui" && <Badge tone="info" className="ml-2">Added here</Badge>}</TableCell>
                    <TableCell className="whitespace-nowrap text-muted-foreground">{placeWhereText(l)}</TableCell>
                    <TableCell className="text-right tabular-nums">{l.images}</TableCell>
                    <TableCell className="whitespace-nowrap text-muted-foreground">{formatDate(l.last_imagery_date, "-")}</TableCell>
                    <TableCell className="min-w-[10rem]" data-testid="marker-cell"><MarkerCell marker={l.marker} /></TableCell>
                    <TableCell className="min-w-[8rem] text-xs text-muted-foreground">{l.created_by ? <>{l.created_by.replace(/^(user|service):/, "")}{l.created_at ? <span className="block">{formatDate(l.created_at, "")}</span> : null}</> : l.source === "ui" ? "—" : "Original list"}</TableCell>
                    {canManage && <TableCell className="min-w-[8rem] text-xs text-muted-foreground">{l.updated_by ? <>{l.updated_by.replace(/^(user|service):/, "")}{l.updated_at ? <span className="block">{formatDate(l.updated_at, "")}</span> : null}</> : "—"}</TableCell>}
                    <TableCell>{l.active ? <Badge tone="ok">Active for scans</Badge> : <Badge tone="neutral">Disabled</Badge>}</TableCell>
                    <TableCell className="text-right">
                      <div className="flex justify-end gap-1">
                        {canAudit && <Button size="sm" variant="ghost" onClick={() => setHistory(l)} aria-label={`Scan history of ${l.location_name}`} title="Every scan of this place"><History className="h-4 w-4" /></Button>}
                        {canManage && <>
                          <Button size="sm" variant="ghost" onClick={() => setDialog({ existing: l })} aria-label={`Edit ${l.location_name}`} title="Edit where it is and its watch radius"><Pencil className="h-4 w-4" /></Button>
                          <Button size="sm" variant="ghost" disabled={busy} onClick={() => (l.active ? setConfirm({ kind: "toggle", loc: l }) : void toggle(l))} aria-label={`${l.active ? "Disable" : "Enable"} ${l.location_name}`} title={l.active ? "Leave out of scans" : "Include in scans"}><Power className="h-4 w-4" /></Button>
                        </>}
                        {l.source === "ui" && ((canManage && l.images === 0) || (!canManage && canCreate && isOwnPlace(l))) && <Button size="sm" variant="ghost" onClick={() => setConfirm({ kind: "remove", loc: l })} aria-label={`Remove ${l.location_name}`} title="Remove your unused place"><Trash2 className="h-4 w-4" /></Button>}
                      </div>
                    </TableCell>
                  </TableRow>
                ))}
              </TableBody>
            </Table>
          </TableScroll>
        </Card>
      )}
      {addingArea && canCreate && <AddAreaDialog places={data.data ?? []} onClose={() => { setAddingArea(false); data.reload(); }} onSaved={(m) => { notice.show(m); data.reload(); }} />}
      {history && <ScanHistoryDialog place={history} onClose={() => setHistory(null)} />}
      {uploading && canScan && <UploadPictureDialog places={data.data ?? []} canCreate={canCreate} onClose={() => setUploading(false)} onDone={(m) => { notice.show(m); data.reload(); }} onRunWithoutPosition={(files) => { setUploading(false); setComparing({ preload: files }); }} />}
      {comparing && canScan && <CompareNoPositionPanel preload={comparing.preload} onClose={() => setComparing(null)} />}
      {importing && canCreate && <LocationsImportDialog createOnly={!canManage} onClose={() => setImporting(false)} onDone={(m) => { setImporting(false); notice.show(m); data.reload(); }} />}
      {dialog && <LocationDialog existing={dialog.existing} taken={(data.data ?? []).map((l) => l.location_name)} onClose={() => setDialog(null)} onSaved={(m) => { setDialog(null); notice.show(m); data.reload(); }} />}
      {confirm && (
        <ConfirmDialog
          open
          onOpenChange={(o) => !o && setConfirm(null)}
          title={confirm.kind === "remove" ? `Remove ${confirm.loc.location_name}?` : `Disable ${confirm.loc.location_name}?`}
          description={confirm.kind === "remove" ? canManage ? "It was added here and has no scan history, so it can be removed completely." : "Only a place you added can be removed, and only while it has no scan history. Otherwise it stays safely in the list." : "It stays visible with its imagery but is left out of scans until you enable it again."}
          confirmLabel={confirm.kind === "remove" ? "Remove" : "Disable"}
          destructive={confirm.kind === "remove"}
          onConfirm={async () => {
            if (confirm.kind === "remove") {
              if (canManage) await call(`/fortress/locations/${confirm.loc.location_id}`, { method: "DELETE" });
              else await deleteOwnFortressLocation(confirm.loc.location_id);
              notice.show(`Removed ${confirm.loc.location_name}.`); data.reload();
            }
            else await toggle(confirm.loc);
            setConfirm(null);
          }}
        />
      )}
    </div>
  );
}
