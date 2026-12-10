import { useMemo, useState } from "react";
import { formatDate } from "../../lib/date-format";
import { askConfirm } from "../../lib/confirm-ask";
import { Button, Dialog, DialogContent, DialogDescription, DialogHeader, DialogTitle, Input, Select, Table, TableBody, TableCell, TableHead, TableHeader, TableRow } from "@geoint/ui";
import { Crosshair, ImagePlus, Trash2, Upload } from "lucide-react";
import { Badge, ErrorNote, Field, TableScroll, useAction, useLoad } from "../../admin/ui";
import { PasswordConfirmDialog } from "./PasswordConfirmDialog";
import { GeoreferenceDialog } from "./GeoreferenceDialog";
import { positionFromPointsText, type GeorefReport } from "./georef";
import {
  PICTURE_ACCEPT, boundsText, dateProblem, deleteUpload, formatBytes, inspectPictures, listUploads, nextStep, problemText, quotaText, resolutionText, sourceText, splitFiles,
  uploadPicture, uploadPictureNewPlace, type InspectResult, type UploadRecord,
} from "./uploads";

export interface UploadPlace {
  location_id: number; location_name: string; active: boolean; source: string | null;
  /** Where the place is, so the Georeferencer's map can start on it. */
  center_lat?: number | null; center_lon?: number | null; radius_m?: number | null; geometry_type?: string | null; aoi_geojson?: unknown;
}

/** Upload a picture. One with a position (a GeoTIFF, or a PNG / JPG with a world file) becomes the imagery of a place on a date; one without is sent on to
 *  "Georeference it" (instructions) or "Run without position" (the comparison panel). */
export function UploadPictureDialog({ places, canCreate, onClose, onDone, onUploaded, onRunWithoutPosition }: {
  /** Called with the saved upload (its `bounds` are the picture's footprint), so a map can fly there. */
  onUploaded?: (record: UploadRecord) => void;
  places: UploadPlace[];
  canCreate: boolean;
  onClose: () => void;
  onDone: (message: string) => void;
  onRunWithoutPosition: (files: File[]) => void;
}) {
  const usable = useMemo(() => places.filter((p) => p.active && p.source !== "border"), [places]);
  const [files, setFiles] = useState<File[]>([]);
  const [result, setResult] = useState<InspectResult | null>(null);
  const [crs, setCrs] = useState("");
  const [mode, setMode] = useState<"existing" | "new">("existing");
  const [locationId, setLocationId] = useState<string>("");
  const [newName, setNewName] = useState("");
  const [radius, setRadius] = useState("");
  const [date, setDate] = useState("");
  const [confirming, setConfirming] = useState(false);
  const [done, setDone] = useState<UploadRecord | null>(null);
  const [georeferencing, setGeoreferencing] = useState(false);
  const [gcps, setGcps] = useState<{ json: string; report: GeorefReport } | null>(null);       // a position made from matched points
  const { busy, error, run, clearError } = useAction();
  const uploads = useLoad(() => listUploads(), []);
  const base = nextStep(result);
  const step = base === "georeference" && gcps ? "upload" : base;               // points the person matched stand in for the position the file lacks
  const pictureFile = files.find((f) => /\.(tiff?|png|jpe?g)$/i.test(f.name)) ?? null;
  const chosenPlace = usable.find((p) => String(p.location_id) === locationId) ?? null;
  const picture = result?.pictures[0] ?? null;
  const dateIssue = dateProblem(date);
  const radiusNum = radius.trim() ? Number(radius) : undefined;
  const radiusBad = radius.trim() !== "" && !(radiusNum !== undefined && radiusNum >= 100 && radiusNum <= 100000);
  const placeChosen = mode === "existing" ? locationId !== "" : newName.trim().length >= 2 && !radiusBad;
  const canUpload = step === "upload" && !dateIssue && placeChosen && !busy;

  const inspect = async (list: File[], withCrs?: string) => {
    setResult(null); setDone(null); clearError();
    const parts = splitFiles(list);
    if (parts.unknown.length) { setResult({ pictures: [], all_located: false, any_located: false, needs_crs: false, next: "georeference_or_run_without_position" }); }
    const r = await run(() => inspectPictures(list, withCrs));
    if (r.ok) {
      setResult(r.value);
      const first = r.value.pictures[0];
      if (first?.date_guess && !date) setDate(first.date_guess);
      if (!first?.date_guess && r.value.pictures.length === 1 && !r.value.pictures[0].error) setDate((d) => d);
    }
  };
  const choose = (list: FileList | null) => {
    const picked = list ? Array.from(list) : [];
    setFiles(picked); setDate(""); setCrs(""); setGcps(null);
    if (picked.length) void inspect(picked);
    else setResult(null);
  };
  const doUpload = async (password: string) => {
    const common = { acquisition_date: date, crs: crs.trim() || undefined, gcps: gcps?.json, password };
    const rec = mode === "existing"
      ? await uploadPicture(files, { location_id: Number(locationId), ...common })
      : await uploadPictureNewPlace(files, { new_place_name: newName.trim(), new_place_radius_m: radiusNum, ...common });
    setConfirming(false);
    setDone(rec);
    onUploaded?.(rec);
    uploads.reload();
    onDone(`Picture saved for ${rec.location_name ?? places.find((p) => p.location_id === rec.location_id)?.location_name ?? `place ${rec.location_id}`} on ${formatDate(rec.acquisition_date)}.`);
  };
  const removeUpload = async (id: string, label: string) => {
    if (!(await askConfirm({ title: "Delete this upload?", message: `${label}\n\nThe picture and its place record are removed. This cannot be undone.`, confirmLabel: "Delete" }))) return;
    const r = await run(() => deleteUpload(id));
    if (r.ok) uploads.reload();
  };

  return (
    <Dialog open onOpenChange={(o) => !o && !busy && onClose()}>
      <DialogContent className="max-h-[90vh] max-w-3xl overflow-y-auto">
        <DialogHeader>
          <DialogTitle><ImagePlus className="mr-2 inline h-4 w-4" aria-hidden="true" />Upload a picture</DialogTitle>
          <DialogDescription>A picture that carries its position (a GeoTIFF, or a PNG or JPG with its world file) is stored as the imagery of one place on one date. Scans then use it for that date and do not ask Planet for it.</DialogDescription>
        </DialogHeader>

        <Field label="Picture and its world file" hint="Choose the picture, plus its world file (.pgw, .jgw, .tfw, .wld) and .prj if it has them. One picture at a time.">
          {(id) => <Input id={id} type="file" multiple accept={PICTURE_ACCEPT} onChange={(e) => { choose(e.target.files); }} disabled={busy} data-testid="upload-files" />}
        </Field>
        <ErrorNote error={error} />
        {files.length > 0 && splitFiles(files).unknown.length > 0 && <p role="alert" className="text-sm text-destructive">Not accepted: {splitFiles(files).unknown.join(", ")}. Only GeoTIFF, PNG and JPG pictures (with an optional world file and .prj) can be uploaded.</p>}

        {picture && !picture.error && (
          <div className="rounded-xl border border-border bg-card text-card-foreground shadow-sm space-y-2 p-3" data-testid="inspect-report">
            <div className="flex flex-wrap items-center gap-2">
              <strong className="break-all text-sm">{picture.name}</strong>
              {picture.located ? <Badge tone="ok">Has a position</Badge> : picture.needs_crs ? <Badge tone="warn">Coordinate system needed</Badge> : <Badge tone="warn">No position</Badge>}
            </div>
            <dl className="grid gap-x-4 gap-y-1 text-sm sm:grid-cols-2">
              <div><dt className="text-xs text-muted-foreground">Position from</dt><dd>{sourceText(picture.source)}</dd></div>
              <div><dt className="text-xs text-muted-foreground">Size</dt><dd>{picture.width} × {picture.height} pixels</dd></div>
              {picture.located && <>
                <div><dt className="text-xs text-muted-foreground">Ground resolution</dt><dd>{resolutionText(picture.gsd_m)}</dd></div>
                <div><dt className="text-xs text-muted-foreground">Coordinate system</dt><dd>{picture.crs ?? "-"}</dd></div>
                <div className="sm:col-span-2"><dt className="text-xs text-muted-foreground">Covers (south, west to north, east)</dt><dd className="tabular-nums">{boundsText(picture.bounds)}</dd></div>
              </>}
              <div><dt className="text-xs text-muted-foreground">Date found in the file</dt><dd>{picture.date_guess ? formatDate(picture.date_guess) : "none"}</dd></div>
            </dl>
            {picture.message && !picture.located && <p className="text-sm text-muted-foreground">{picture.message}</p>}
            {picture.warnings.map((w) => <p key={w} className="text-xs text-amber-700 dark:text-amber-400">{w}</p>)}
          </div>
        )}
        {step === "problem" && problemText(result) && <p role="alert" className="text-sm text-destructive">{problemText(result)}</p>}

        {step === "choose_crs" && (
          <div className="rounded-xl border border-border bg-card text-card-foreground shadow-sm space-y-2 p-3" data-testid="crs-step">
            <p className="text-sm">The world file is in metres but nothing says which coordinate system. Type its code, for example <code>EPSG:32643</code> (UTM zone 43 north) or <code>EPSG:3857</code>.</p>
            <div className="flex flex-wrap items-end gap-2">
              <Field label="Coordinate system (EPSG code)" className="min-w-[14rem] flex-1">{(id) => <Input id={id} value={crs} onChange={(e) => setCrs(e.target.value)} placeholder="EPSG:32643" disabled={busy} />}</Field>
              <Button type="button" onClick={() => void inspect(files, crs.trim())} disabled={busy || !crs.trim()}>Check again</Button>
            </div>
          </div>
        )}

        {step === "georeference" && (
          <div className="space-y-3 rounded-xl border border-amber-300 bg-card p-3 text-card-foreground shadow-sm" data-testid="georeference-step">
            <p className="text-sm font-medium">This picture has no position, so it cannot become imagery of a place yet.</p>
            <p className="text-sm text-muted-foreground">
              Give it a position by matching a few spots on the picture to the map (it takes a minute), or, if you only want to see what changed between two pictures, run them without a position.
              Without a position the result stays on the picture: no alert, no map marker and no place history.
            </p>
            {usable.length > 0 && (
              <Field label="Which place does it show? (optional)" hint="The map then starts on that place.">
                {(id) => <Select id={id} value={locationId} onChange={(e) => { setLocationId(e.target.value); setMode("existing"); }}><option value="">I do not know / not one of my places</option>{usable.map((p) => <option key={p.location_id} value={p.location_id}>{p.location_name}</option>)}</Select>}
              </Field>
            )}
            <div className="flex flex-wrap gap-2">
              <Button type="button" onClick={() => setGeoreferencing(true)} disabled={!pictureFile} data-testid="georeference-it"><Crosshair className="mr-1 h-4 w-4" aria-hidden="true" />Georeference it</Button>
              <Button type="button" variant="outline" onClick={() => onRunWithoutPosition(files)} data-testid="run-without-position">Run without position</Button>
            </div>
          </div>
        )}

        {step === "upload" && (
          <div className="rounded-xl border border-border bg-card text-card-foreground shadow-sm space-y-3 p-3" data-testid="upload-step">
            {gcps && (
              <p className="flex flex-wrap items-center gap-2 text-sm" data-testid="gcps-note">
                <Badge tone="info">Position from points</Badge>
                <span>{positionFromPointsText(gcps.report.points, gcps.report.rmse_px)}</span>
                <Button type="button" size="sm" variant="ghost" onClick={() => setGeoreferencing(true)} disabled={busy}>Change the points</Button>
              </p>
            )}
            <div role="radiogroup" aria-label="Which place" className="flex flex-wrap gap-4 text-sm">
              <label className="flex items-center gap-2"><input type="radio" name="place-mode" checked={mode === "existing"} onChange={() => setMode("existing")} />An existing place</label>
              {canCreate && <label className="flex items-center gap-2"><input type="radio" name="place-mode" checked={mode === "new"} onChange={() => setMode("new")} />A new place from this picture</label>}
            </div>
            {mode === "existing" ? (
              <Field label="Place" hint={usable.length ? "The picture must cover most of the place's watch circle." : "You have no place to attach it to yet."}>
                {(id) => <Select id={id} value={locationId} onChange={(e) => setLocationId(e.target.value)} disabled={busy}><option value="">Choose a place…</option>{usable.map((p) => <option key={p.location_id} value={p.location_id}>{p.location_name}</option>)}</Select>}
              </Field>
            ) : (
              <div className="grid gap-3 sm:grid-cols-2">
                <Field label="New place name">{(id) => <Input id={id} value={newName} onChange={(e) => setNewName(e.target.value)} disabled={busy} maxLength={120} />}</Field>
                <Field label="Watch radius (metres)" hint="Leave empty to fit the circle inside the picture." error={radiusBad ? "Between 100 and 100,000." : undefined}>{(id) => <Input id={id} inputMode="numeric" value={radius} onChange={(e) => setRadius(e.target.value)} disabled={busy} />}</Field>
              </div>
            )}
            <Field label="Date the picture was taken" hint={picture?.date_guess ? "Found in the file; change it if it is wrong." : "The file does not say, so give it."} error={date && dateIssue ? dateIssue : undefined}>
              {(id) => <Input id={id} type="date" value={date} max={new Date().toISOString().slice(0, 10)} onChange={(e) => setDate(e.target.value)} disabled={busy} />}
            </Field>
          </div>
        )}

        {done && (
          <div role="status" className="rounded-md border border-emerald-300 bg-emerald-50 p-3 text-sm text-emerald-900 dark:bg-emerald-950 dark:text-emerald-100" data-testid="upload-done">
            Saved for <strong>{formatDate(done.acquisition_date)}</strong> ({done.cover_percent}% of the place covered, {resolutionText(done.gsd_m)}). Scans now use this picture for that date, so no Planet request is made for it.
          </div>
        )}

        <div className="flex justify-end gap-2">
          <Button type="button" variant="outline" onClick={onClose} disabled={busy}>{done ? "Close" : "Cancel"}</Button>
          <Button type="button" onClick={() => setConfirming(true)} disabled={!canUpload || Boolean(done)} data-testid="upload-submit"><Upload className="mr-1 h-4 w-4" aria-hidden="true" />{busy ? "Working…" : "Upload"}</Button>
        </div>

        <section aria-labelledby="my-uploads" className="space-y-2 border-t pt-3">
          <div className="flex flex-wrap items-baseline justify-between gap-2">
            <h3 id="my-uploads" className="text-sm font-semibold">My uploads</h3>
            {uploads.data && <p className="text-xs text-muted-foreground">{quotaText(uploads.data.used_bytes, uploads.data.quota_bytes)}</p>}
          </div>
          {uploads.data && uploads.data.uploads.length === 0 ? <p className="text-sm text-muted-foreground">Nothing uploaded yet.</p> : uploads.data && (
            <TableScroll>
              <Table>
                <TableHeader><TableRow><TableHead>Place</TableHead><TableHead>Date</TableHead><TableHead>File</TableHead><TableHead className="text-right">Size</TableHead><TableHead className="text-right"><span className="sr-only">Delete</span></TableHead></TableRow></TableHeader>
                <TableBody>
                  {uploads.data.uploads.map((u) => (
                    <TableRow key={u.upload_id}>
                      <TableCell className="min-w-[8rem] font-medium">{u.location_name || `Place ${u.location_id}`}</TableCell>
                      <TableCell className="whitespace-nowrap">{formatDate(u.acquisition_date)}</TableCell>
                      <TableCell className="min-w-[8rem] break-all text-xs text-muted-foreground">{u.filename}</TableCell>
                      <TableCell className="whitespace-nowrap text-right tabular-nums">{formatBytes(u.size_bytes)}</TableCell>
                      <TableCell className="text-right"><Button size="sm" variant="ghost" disabled={busy} onClick={() => void removeUpload(u.upload_id, `${u.location_name} · ${formatDate(u.acquisition_date)} · ${u.filename}`)} aria-label={`Delete the upload ${u.filename} for ${u.location_name}`}><Trash2 className="h-4 w-4" /></Button></TableCell>
                    </TableRow>
                  ))}
                </TableBody>
              </Table>
            </TableScroll>
          )}
        </section>
      </DialogContent>
      {georeferencing && pictureFile && (
        <GeoreferenceDialog file={pictureFile} place={chosenPlace} onClose={() => setGeoreferencing(false)}
          onUse={(json, report) => { setGcps({ json, report }); setGeoreferencing(false); }} />
      )}
      {confirming && (
        <PasswordConfirmDialog
          open
          title="Confirm the upload"
          description={mode === "existing" ? "The picture becomes the imagery of this place for the chosen date. Enter your password to confirm." : `A new place "${newName.trim()}" is created from the picture. Enter your password to confirm.`}
          confirmLabel="Upload"
          onCancel={() => setConfirming(false)}
          onConfirm={doUpload}
        />
      )}
    </Dialog>
  );
}
