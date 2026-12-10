import { useEffect, useMemo, useRef, useState } from "react";
import { Button, Dialog, DialogContent, DialogDescription, DialogHeader, DialogTitle, Input } from "@geoint/ui";
import { ToolWindow } from "./ToolWindow";
import { Eraser, GitCompare, Hexagon, Save, Undo2, Upload } from "lucide-react";
import { Badge, ErrorNote, Field, useAction } from "../../admin/ui";
import { PasswordConfirmDialog } from "./PasswordConfirmDialog";
import { ApiError } from "./api";
import {
  AREA_ACCEPT, areaText, bboxOf, bboxOfMany, canFinish, checkPolygon, commitAreas, commitBody, commitSummary, checkOverlap, createPolygonPlace, debouncer, defaultNames, drawnPolygon, factsText,
  initialSelection, limitsText, nameProblem, needsCrs, outlineOfPlace, previewAreas, selectionProblem, shapeProblem, toggleSelection, allSelected, usableIndexes,
  overlapped, type AreaCommitResult, type AreaFacts, type OverlapReport, type AreaLimits, type AreaPlace, type AreaPreview, type DrawnShape, type Pt,
} from "./areas";
import { AreaMap } from "./AreaMap";
import { AreaCompare, MAX_AREA_SHAPES, type AreaShape } from "./AreaCompare";

type Tab = "draw" | "upload";
interface Check { loading: boolean; facts?: AreaFacts; error?: string }

/** Add an area to monitor: draw it on the map, or upload a GeoJSON / KML / Shapefile and choose which shapes to keep. The server checks every shape again. */
export function AddAreaDialog({ places = [], initialTab = "draw", mode = "watch", onClose, onSaved, onCreated }: {
  places?: (AreaPlace & { location_id: number })[];
  /** The tab to open on (the main map's "Add from a file instead" opens it on the upload tab). */
  initialTab?: Tab;
  /** "change" is Processing -> Change detection -> Upload GeoJSON: only the file tab; the chosen shapes are compared between a past and a present date TEMPORARILY (nothing is saved as a place). */
  mode?: "watch" | "change";
  onClose: () => void;
  onSaved: (message: string) => void;
  /** Called with the boxes (west, south, east, north) of what was just saved, so a map can fly there. */
  onCreated?: (boxes: [number, number, number, number][]) => void;
}) {
  const change = mode === "change";
  const [tab, setTab] = useState<Tab>(change ? "upload" : initialTab);
  const [fit, setFit] = useState<{ box: [number, number, number, number] | null; key: number }>({ box: null, key: 0 });
  const [limits, setLimits] = useState<AreaLimits | null>(null);
  const flyTo = (box: [number, number, number, number] | null) => setFit((f) => ({ box, key: f.key + 1 }));

  // ---- draw
  const [points, setPoints] = useState<Pt[]>([]);
  const [finished, setFinished] = useState(false);
  const [name, setName] = useState("");
  const [check, setCheck] = useState<Check>({ loading: false });
  const [confirmDraw, setConfirmDraw] = useState(false);
  const [overlap, setOverlap] = useState<OverlapReport | null>(null);
  const [overlapOk, setOverlapOk] = useState(false);          // the person has read that the shape overlaps places already monitored and still wants it
  const [savedDraw, setSavedDraw] = useState<{ name: string; facts: AreaFacts } | null>(null);
  const polygon = useMemo(() => drawnPolygon(points), [points]);
  const sequence = useRef(0);

  useEffect(() => {
    setOverlap(null); setOverlapOk(false);
    if (!polygon) { sequence.current += 1; setCheck({ loading: false }); return; }
    const mine = ++sequence.current;
    setCheck((c) => ({ ...c, loading: true, error: undefined }));
    const wait = debouncer(() => {
      checkPolygon(polygon).then(
        (r) => {
          if (sequence.current !== mine) return;
          setCheck({ loading: false, facts: r.facts }); setLimits(r.limits);
          checkOverlap(polygon).then((o) => { if (sequence.current === mine) setOverlap(o); }, () => undefined);   // a notice only: the server asks again when saving
        },
        (e) => { if (sequence.current === mine) setCheck({ loading: false, error: shapeProblem(e) }); },
      );
    }, 400);
    wait.call();
    return () => wait.cancel();
  }, [polygon]);

  const addCorner = (p: Pt) => { if (!finished) setPoints((list) => [...list, p]); };
  const undo = () => { setFinished(false); setPoints((list) => list.slice(0, -1)); setSavedDraw(null); };
  const clear = () => { setFinished(false); setPoints([]); setSavedDraw(null); };
  const drawProblem = nameProblem(name);
  const canSave = Boolean(polygon) && !check.loading && !check.error && Boolean(check.facts) && !drawProblem && !savedDraw && (!overlap?.overlaps || overlapOk);

  const saveDrawn = async (password: string) => {
    if (!polygon) return;
    const made = await createPolygonPlace(name, polygon, password, overlapOk);
    setConfirmDraw(false);
    setSavedDraw({ name: made.location_name, facts: made.facts });
    flyTo(bboxOf(polygon));
    onCreated?.([made.facts.bounds]);
    onSaved(`Area "${made.location_name}" saved: ${areaText(made.facts.area_km2)}.`);
  };

  // ---- upload
  const [files, setFiles] = useState<File[]>([]);
  const [preview, setPreview] = useState<AreaPreview | null>(null);
  const [selected, setSelected] = useState<Set<number>>(new Set());
  const [names, setNames] = useState<Record<number, string>>({});
  const [crs, setCrs] = useState("");
  const [crsAsked, setCrsAsked] = useState("");
  const [confirmUpload, setConfirmUpload] = useState(false);
  const [committed, setCommitted] = useState<AreaCommitResult | null>(null);
  const [retryNames, setRetryNames] = useState<Set<string> | null>(null);   // the second round: only the areas that overlapped, now confirmed
  const { busy, error, run, clearError } = useAction();
  const shapes = preview?.shapes ?? [];
  const chosenProblem = preview ? selectionProblem(shapes, selected, names) : "";
  const chosenShapes: AreaShape[] = shapes.filter((s) => selected.has(s.index) && !s.error && s.geometry)
    .map((s) => ({ key: `${s.index}:${JSON.stringify((s.geometry as { coordinates?: unknown }).coordinates).length}`, name: (names[s.index] ?? s.name).trim(), geometry: s.geometry as unknown as { type: string }, source: "file" as const }));

  const read = async (list: File[], withCrs?: string) => {
    setPreview(null); setCommitted(null); setCrsAsked(""); clearError();
    const r = await run(async () => {
      try { return await previewAreas(list, withCrs); }
      catch (e) { if (e instanceof ApiError && e.code === "needs_crs") setCrsAsked(e.message); throw e; }
    });
    if (r.ok) {
      setPreview(r.value); setLimits(r.value.limits);
      setSelected(initialSelection(r.value.shapes)); setNames(defaultNames(r.value.shapes));
      flyTo(bboxOfMany(r.value.shapes.map((s) => bboxOf(s.geometry))));
    }
  };
  const choose = (list: FileList | null) => { const picked = list ? Array.from(list) : []; setFiles(picked); setCrs(""); if (picked.length) void read(picked); else setPreview(null); };
  const commit = async (password: string) => {
    if (!preview) return;
    const round = await commitAreas(commitBody(shapes, selected, names, password, retryNames ?? undefined));
    // a second round adds to the first: what was saved before stays counted, and the overlaps that were just confirmed are no longer failures
    const result = retryNames && committed
      ? { created: [...committed.created, ...round.created], failed: [...committed.failed.filter((f) => f.code !== "overlap"), ...round.failed] }
      : round;
    setRetryNames(null);
    setConfirmUpload(false);
    setCommitted(result);
    onCreated?.(result.created.flatMap((c) => (c.facts?.bounds ? [c.facts.bounds] : [])));
    if (result.created.length) onSaved(`${result.created.length} area${result.created.length === 1 ? "" : "s"} saved.`);
    flyTo(bboxOfMany(shapes.filter((s) => selected.has(s.index)).map((s) => bboxOf(s.geometry))));
  };

  // the places that are already monitored are drawn too (their real outline for a drawn area, a circle otherwise), so a new area is placed with them in view
  const existing: DrawnShape[] = useMemo(() => places.slice(0, 400).map((p) => ({ id: `place-${p.location_id}`, geometry: outlineOfPlace(p), tone: "other" as const })), [places]);
  const mapShapes: DrawnShape[] = [
    ...existing,
    ...(tab === "upload"
      ? shapes.map((s): DrawnShape => ({ id: String(s.index), geometry: s.geometry, tone: selected.has(s.index) ? "chosen" : "good" }))
      : savedDraw && polygon ? [{ id: "saved", geometry: polygon, tone: "good" as const }] : []),
  ];
  const wantsCrs = Boolean(crsAsked) || needsCrs(shapes);

  const body = (
    <>

        {!change && <div role="tablist" aria-label="How to add the area" className="flex gap-2">
          <Button role="tab" aria-selected={tab === "draw"} type="button" size="sm" variant={tab === "draw" ? "default" : "outline"} onClick={() => setTab("draw")}><Hexagon className="mr-1 h-4 w-4" aria-hidden="true" />Draw</Button>
          <Button role="tab" aria-selected={tab === "upload"} type="button" size="sm" variant={tab === "upload" ? "default" : "outline"} onClick={() => setTab("upload")}><Upload className="mr-1 h-4 w-4" aria-hidden="true" />Upload file</Button>
        </div>}

        {/* The Draw tab is the map. The Upload tab shows its map only once a file has been read (before that there is nothing to show but the file chooser and its help). */}
        {(tab === "draw" || Boolean(preview)) && (
          <AreaMap shapes={mapShapes} draft={tab === "draw" ? { points, finished } : null} drawing={tab === "draw" && !finished && !savedDraw} onPick={addCorner} fit={fit} />
        )}

        {tab === "draw" && (
          <div className="space-y-3" role="tabpanel" aria-label="Draw an area">
            <p className="text-sm text-muted-foreground">Click the map to add corners. Choose <strong>Finish</strong> when the outline is complete (three corners at least).</p>
            <div className="flex flex-wrap gap-2">
              <Button type="button" size="sm" variant="outline" onClick={undo} disabled={points.length === 0 || Boolean(savedDraw)}><Undo2 className="mr-1 h-4 w-4" aria-hidden="true" />Undo last corner</Button>
              <Button type="button" size="sm" variant="outline" onClick={clear} disabled={points.length === 0}><Eraser className="mr-1 h-4 w-4" aria-hidden="true" />Clear</Button>
              <Button type="button" size="sm" onClick={() => setFinished(true)} disabled={!canFinish(points) || finished}>Finish</Button>
              <span className="self-center text-sm text-muted-foreground" aria-live="polite">{points.length} corner{points.length === 1 ? "" : "s"}{finished ? " · finished" : ""}</span>
            </div>
            <div className="min-h-[3rem] rounded-md border p-2 text-sm" aria-live="polite" data-testid="draw-check">
              {!polygon ? <span className="text-muted-foreground">Add at least three corners.</span>
                : check.loading ? <span className="text-muted-foreground">Checking the shape…</span>
                : check.error ? <span role="alert" className="text-destructive">{check.error}</span>
                : check.facts ? <span><Badge tone="ok">Allowed</Badge> <span className="ml-1">{factsText(check.facts, points.length)}</span></span> : null}
            </div>
            {overlap?.overlaps && !savedDraw && (
              <div role="alert" className="space-y-2 rounded-md border border-amber-300 bg-amber-50 p-3 text-sm text-amber-950 dark:border-amber-700 dark:bg-amber-950 dark:text-amber-100" data-testid="overlap-notice">
                <p>{overlap.message.replace(/ Add it anyway\?$/, "")}</p>
                <label className="flex items-start gap-2"><input type="checkbox" className="mt-0.5 h-4 w-4 accent-[hsl(var(--primary))]" checked={overlapOk} onChange={(e) => setOverlapOk(e.target.checked)} data-testid="overlap-confirm" />
                  <span>I know this overlaps and I want to add it anyway.</span></label>
              </div>
            )}
            {limits && <p className="text-xs text-muted-foreground">{limitsText(limits)}</p>}
            <Field label="Name of the area" error={name && drawProblem ? drawProblem : undefined}>{(id) => <Input id={id} value={name} onChange={(e) => setName(e.target.value)} maxLength={120} disabled={Boolean(savedDraw)} placeholder="North apron" />}</Field>
            {savedDraw && <div role="status" className="rounded-md border border-emerald-300 bg-emerald-50 p-3 text-sm text-emerald-900 dark:bg-emerald-950 dark:text-emerald-100">Saved <strong>{savedDraw.name}</strong> ({areaText(savedDraw.facts.area_km2)}, about {savedDraw.facts.tile_count} picture tiles). It is in your list of places now.</div>}
            <div className="flex justify-end gap-2">
              <Button type="button" variant="outline" onClick={onClose}>{savedDraw ? "Close" : "Cancel"}</Button>
              <Button type="button" onClick={() => setConfirmDraw(true)} disabled={!canSave} data-testid="area-save"><Save className="mr-1 h-4 w-4" aria-hidden="true" />Save area</Button>
            </div>
          </div>
        )}

        {tab === "upload" && (
          <div className="space-y-3" role="tabpanel" aria-label="Upload an area file">
            {!preview && (
              <p className="text-sm text-muted-foreground" data-testid="areas-help">
                Choose a GeoJSON, KML or Shapefile (a zipped Shapefile, or its .shp, .shx, .dbf and .prj files together). You will see its shapes on a map and can choose which ones to keep before anything is saved.
              </p>
            )}
            <Field label="GeoJSON, KML or Shapefile" hint="A zipped Shapefile, or its .shp, .shx, .dbf and .prj files chosen together.">
              {(id) => <Input id={id} type="file" multiple accept={AREA_ACCEPT} onChange={(e) => choose(e.target.files)} disabled={busy} data-testid="areas-file" />}
            </Field>
            <ErrorNote error={error} />
            {wantsCrs && (
              <div className="space-y-2 rounded-md border p-3" data-testid="area-crs-step">
                <p className="text-sm">{crsAsked || "Some shapes have no coordinate system. Type its EPSG code, for example EPSG:32643."}</p>
                <div className="flex flex-wrap items-end gap-2">
                  <Field label="Coordinate system (EPSG code)" className="min-w-[14rem] flex-1">{(id) => <Input id={id} value={crs} onChange={(e) => setCrs(e.target.value)} placeholder="EPSG:32643" disabled={busy} />}</Field>
                  <Button type="button" onClick={() => void read(files, crs.trim())} disabled={busy || !crs.trim() || files.length === 0}>Read again</Button>
                </div>
              </div>
            )}
            {preview && (
              <div className="space-y-2" data-testid="areas-preview">
                <div className="flex flex-wrap items-center justify-between gap-2">
                  <p className="text-sm"><strong>{usableIndexes(shapes).length}</strong> of {shapes.length} shape{shapes.length === 1 ? "" : "s"} can be used.</p>
                  <label className="flex items-center gap-2 text-sm"><input type="checkbox" className="h-4 w-4 accent-[hsl(var(--primary))]" checked={allSelected(selected, shapes)} disabled={usableIndexes(shapes).length === 0}
                    onChange={(e) => setSelected(e.target.checked ? initialSelection(shapes) : new Set())} />Select all</label>
                </div>
                <ul className="max-h-60 divide-y overflow-y-auto rounded-md border" aria-label="Shapes found in the files">
                  {shapes.map((s) => {
                    const usable = !s.error && s.geometry;
                    return (
                      <li key={s.index} className="flex flex-wrap items-center gap-2 p-2">
                        <input type="checkbox" className="h-4 w-4 accent-[hsl(var(--primary))]" aria-label={`Use ${names[s.index] || s.name}`} checked={selected.has(s.index)} disabled={!usable || busy} onChange={() => setSelected((cur) => toggleSelection(cur, s.index, shapes))} />
                        <div className="min-w-[10rem] flex-1">
                          <Input aria-label={`Name for shape ${s.index + 1}`} value={names[s.index] ?? ""} disabled={!usable || busy} onChange={(e) => setNames((cur) => ({ ...cur, [s.index]: e.target.value }))} maxLength={120} />
                          {s.error ? <p role="alert" className="mt-1 text-xs text-destructive">{s.error.message}</p> : s.facts ? <p className="mt-1 text-xs text-muted-foreground">{factsText(s.facts)}</p> : null}
                        </div>
                        {usable ? <Badge tone={selected.has(s.index) ? "info" : "neutral"}>{selected.has(s.index) ? "Chosen" : "Not chosen"}</Badge> : <Badge tone="bad">Cannot be used</Badge>}
                      </li>
                    );
                  })}
                </ul>
                {limits && <p className="text-xs text-muted-foreground">{limitsText(limits)}</p>}
                {chosenProblem && selected.size > 0 && <p role="alert" className="text-sm text-destructive">{chosenProblem}</p>}
              </div>
            )}
            {change && preview && (
              <div className="space-y-2 border-t pt-3" data-testid="areas-compare">
                {chosenProblem && selected.size > 0 ? null : selected.size === 0 ? <p className="text-sm text-muted-foreground">Keep at least one shape to compare.</p>
                  : chosenShapes.length > MAX_AREA_SHAPES ? <p role="alert" className="text-sm text-destructive">Keep at most {MAX_AREA_SHAPES} shapes for one comparison (each one downloads its own pictures). Untick the others.</p>
                  : <AreaCompare shapes={chosenShapes} onLocated={(box) => onCreated?.([box])} />}
              </div>
            )}
            {committed && (
              <div role="status" className="space-y-1 rounded-md border p-3 text-sm" data-testid="areas-committed">
                <p>{commitSummary(committed)}</p>
                {committed.failed.length > 0 && <ul className="list-disc space-y-0.5 ps-5 text-xs text-destructive">{committed.failed.map((f) => <li key={f.name}>{f.name}: {f.message}</li>)}</ul>}
                {overlapped(committed).length > 0 && (
                  <div className="space-y-2 rounded-md border border-amber-300 bg-amber-50 p-2 text-xs text-amber-950 dark:border-amber-700 dark:bg-amber-950 dark:text-amber-100" data-testid="areas-overlap">
                    <p>These overlap places that are already monitored, so they were not saved yet. Add them only if you want the shared ground watched twice (a change there is reported for both places).</p>
                    <Button type="button" size="sm" variant="outline" disabled={busy} onClick={() => { setRetryNames(new Set(overlapped(committed).map((f) => f.name))); setConfirmUpload(true); }}>
                      Add the {overlapped(committed).length} overlapping area{overlapped(committed).length === 1 ? "" : "s"} anyway</Button>
                  </div>
                )}
              </div>
            )}
            <div className="flex justify-end gap-2">
              <Button type="button" variant="outline" onClick={onClose} disabled={busy}>{committed || change ? "Close" : "Cancel"}</Button>
              {!change && <Button type="button" onClick={() => setConfirmUpload(true)} disabled={busy || !preview || Boolean(chosenProblem) || Boolean(committed)} data-testid="areas-commit">{busy ? "Working…" : `Save ${selected.size || ""} area${selected.size === 1 ? "" : "s"}`.replace("  ", " ")}</Button>}
            </div>
          </div>
        )}
    </>
  );
  if (change) {
    return <ToolWindow title="Change detection · upload GeoJSON" icon={<GitCompare className="me-1.5 inline h-4 w-4" aria-hidden="true" />} onClose={() => { if (!busy) onClose(); }} width="40rem" testId="geojson-window">{body}</ToolWindow>;
  }
  return (
    <Dialog open onOpenChange={(o) => !o && !busy && onClose()}>
      <DialogContent className="max-h-[92vh] max-w-4xl overflow-y-auto">
        <DialogHeader>
          <DialogTitle>{change ? <GitCompare className="mr-2 inline h-4 w-4" aria-hidden="true" /> : <Hexagon className="mr-2 inline h-4 w-4" aria-hidden="true" />}{change ? "Change detection · upload GeoJSON" : "Add an area"}</DialogTitle>
          <DialogDescription>{change ? "Upload a GeoJSON, KML or Shapefile, keep the shapes you want, choose a past and a present date, and the changes between them are found inside every shape. Nothing is saved: no place is created and the result is temporary." : "Monitor the real shape of a site, not just a circle. Draw it on the map, or upload a GeoJSON, KML or Shapefile. Scans download only the pictures that cover it and report changes inside it."}</DialogDescription>
        </DialogHeader>

      {body}
      </DialogContent>
      {confirmDraw && <PasswordConfirmDialog open title="Confirm adding the area" description={`The area "${name.trim()}" is added to your places. Enter your password to confirm.`} confirmLabel="Save area" onCancel={() => setConfirmDraw(false)} onConfirm={saveDrawn} />}
      {confirmUpload && <PasswordConfirmDialog open title="Confirm adding the areas" description={`${selected.size} area${selected.size === 1 ? "" : "s"} will be added to your places. Enter your password to confirm.`} confirmLabel="Save areas" onCancel={() => setConfirmUpload(false)} onConfirm={commit} />}
    </Dialog>
  );
}
