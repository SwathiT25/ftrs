import { useEffect, useMemo, useRef, useState } from "react";
import type maplibregl from "maplibre-gl";
import { Button, Input } from "@geoint/ui";
import { ArrowLeft, Eraser, Hash, Hexagon, Save, Undo2, Upload } from "lucide-react";
import { Badge, ErrorNote, Field, useAction } from "@app/admin/ui";
import { useOptionalSession } from "@app/access/SessionContext";
import { PasswordConfirmDialog } from "@app/features/monitoring/PasswordConfirmDialog";
import { AREA_ACCEPT, areaText, bboxOf, bboxOfMany, canFinish, debouncer, draftCollection, drawnPolygon, shapesCollection, type Pt } from "@app/features/monitoring/areas";
import { isCloseClick, needsPassword } from "@app/features/monitoring/maptools";
import { addArea, checkShape, nameProblem, previewFiles, relationProblem, type OsmArea, type OsmBorder, type OsmLimits, type OsmPreview, type ShapeCheck } from "../osm";
import { safeFit } from "./mapfit";

type Tab = "draw" | "upload" | "relation";
const DRAFT = "osm-mon-draft", UPLOAD = "osm-mon-upload", LIVE = "osm-mon-draft-live";

/** What to do next, in plain words (the same few keys every time). */
function hint(n: number, finished: boolean): string {
  if (finished) return "The outline is closed. Drag any corner to adjust it. Esc cancels.";
  if (n === 0) return "Click on the map to place the first corner.";
  if (n < 3) return `${n} corner${n === 1 ? "" : "s"}. Keep clicking: three at least.`;
  return `${n} corners. Press Enter, double-click or click the first corner to finish. Backspace undoes a corner. Esc cancels.`;
}
const EMPTY: GeoJSON.FeatureCollection = { type: "FeatureCollection", features: [] };
const msg = (e: unknown): string => (e instanceof Error ? e.message : String(e));
const LOADING = " Its last 30 days of history are loading in the background (quietly, no alerts); the Health tab shows the progress.";

/** Watch a new area, drawn on the MAIN map: click its corners on the GeoInt map itself (no pop-up map), or upload a file, or give an OSM relation id. The form lives in the panel. */
export default function AddAreaView({ map, existing, limits, borders = [], onBack, onSaved }: { map: maplibregl.Map | null; existing: OsmArea[]; limits: OsmLimits | null; borders?: OsmBorder[]; onBack: () => void; onSaved: (message: string) => void }) {
  const askPassword = needsPassword(useOptionalSession()?.session);
  const { busy, error, run, clearError } = useAction();
  const [tab, setTab] = useState<Tab>("draw");
  const [confirm, setConfirm] = useState<null | ((password: string) => Promise<void>)>(null);
  const [selectedBorders, setSelectedBorders] = useState<string[]>([]);
  const toggleBorder = (code: string) => setSelectedBorders((prev) => (prev.includes(code) ? prev.filter((c) => c !== code) : [...prev, code]));
  // draw
  const [points, setPoints] = useState<Pt[]>([]);
  const [finished, setFinished] = useState(false);
  const [name, setName] = useState("");
  const [check, setCheck] = useState<{ loading: boolean; r?: ShapeCheck; error?: string }>({ loading: false });
  const polygon = useMemo(() => drawnPolygon(points), [points]);
  const seq = useRef(0);
  const live = useRef({ points, finished, tab });
  live.current = { points, finished, tab };
  // upload
  const [preview, setPreview] = useState<OsmPreview | null>(null);
  const [picked, setPicked] = useState<Set<number>>(new Set());
  const [names, setNames] = useState<Record<number, string>>({});
  const [crs, setCrs] = useState("");
  const [files, setFiles] = useState<File[]>([]);
  // relation
  const [relation, setRelation] = useState("");
  const [relName, setRelName] = useState("");

  // the drawing is painted on the main map: a draft (corners, outline, fill) and the shapes of an uploaded file
  useEffect(() => {
    if (!map) return;
    const put = () => {
      try {
        for (const id of [DRAFT, UPLOAD, LIVE]) if (!map.getSource(id)) map.addSource(id, { type: "geojson", data: EMPTY });
        const add = (spec: maplibregl.LayerSpecification) => { if (!map.getLayer(spec.id)) map.addLayer(spec); };
        add({ id: `${DRAFT}-fill`, type: "fill", source: DRAFT, filter: ["==", ["get", "kind"], "fill"], paint: { "fill-color": "#38bdf8", "fill-opacity": 0.22 } });
        add({ id: `${DRAFT}-line`, type: "line", source: DRAFT, filter: ["==", ["get", "kind"], "line"], paint: { "line-color": "#38bdf8", "line-width": 3 } });
        add({ id: `${LIVE}-line`, type: "line", source: LIVE, paint: { "line-color": "#38bdf8", "line-width": 2, "line-dasharray": [2, 2], "line-opacity": 0.9 } });
        add({ id: `${DRAFT}-pts`, type: "circle", source: DRAFT, filter: ["==", ["get", "kind"], "corner"], paint: { "circle-radius": ["case", ["==", ["get", "label"], "1"], 9, 6], "circle-color": ["case", ["==", ["get", "label"], "1"], "#38bdf8", "#ffffff"], "circle-stroke-width": 3, "circle-stroke-color": "#0284c7" } });
        add({ id: `${UPLOAD}-fill`, type: "fill", source: UPLOAD, paint: { "fill-color": ["match", ["get", "tone"], "chosen", "#22c55e", "bad", "#ef4444", "#94a3b8"], "fill-opacity": 0.25 } });
        add({ id: `${UPLOAD}-line`, type: "line", source: UPLOAD, paint: { "line-color": ["match", ["get", "tone"], "chosen", "#22c55e", "bad", "#ef4444", "#94a3b8"], "line-width": 2.5 } });
      } catch { /* the style is still loading: styledata tries again */ }
    };
    put(); map.on("styledata", put);
    return () => {
      map.off("styledata", put);
      for (const id of [`${LIVE}-line`, `${DRAFT}-fill`, `${DRAFT}-line`, `${DRAFT}-pts`, `${UPLOAD}-fill`, `${UPLOAD}-line`]) if (map.getLayer(id)) map.removeLayer(id);
      for (const id of [DRAFT, UPLOAD, LIVE]) if (map.getSource(id)) map.removeSource(id);
    };
  }, [map]);
  useEffect(() => { (map?.getSource(DRAFT) as maplibregl.GeoJSONSource | undefined)?.setData(draftCollection(points, finished) as GeoJSON.FeatureCollection); }, [map, points, finished]);
  useEffect(() => {
    const shapes = (preview?.shapes ?? []).map((s) => ({ id: String(s.index), geometry: s.geometry as never, tone: picked.has(s.index) ? ("chosen" as const) : ("good" as const) }));
    (map?.getSource(UPLOAD) as maplibregl.GeoJSONSource | undefined)?.setData(shapesCollection(shapes) as GeoJSON.FeatureCollection);
  }, [map, preview, picked]);

  // drawing on the main map: a click places a corner (a dashed line follows the cursor), clicking the first corner, double-clicking or Enter ends the outline, Esc cancels, and once it is
  // closed any corner can be dragged
  const dragging = useRef<number | null>(null);
  useEffect(() => {
    if (!map) return;
    const canvas = map.getCanvas();
    const setLive = (data: GeoJSON.FeatureCollection) => (map.getSource(LIVE) as maplibregl.GeoJSONSource | undefined)?.setData(data);
    const setCursor = (c: string) => { canvas.style.cursor = c; };
    const drawing = tab === "draw" && !finished;
    setCursor(drawing ? "crosshair" : "");
    if (drawing) map.doubleClickZoom.disable();
    const nearFirst = (e: maplibregl.MapMouseEvent) => { const s = live.current; const first = s.points[0] ? map.project(s.points[0] as [number, number]) : null; return isCloseClick(first, e.point, s.points.length); };
    const click = (e: maplibregl.MapMouseEvent) => {
      const s = live.current;
      if (s.tab !== "draw" || s.finished) return;
      if (nearFirst(e)) { setFinished(true); setLive(EMPTY); return; }
      setPoints((l) => [...l, [e.lngLat.lng, e.lngLat.lat]]);
    };
    const dbl = () => {
      const s = live.current;
      if (s.tab !== "draw" || s.finished) return;
      setPoints((l) => { const trimmed = l.length > 3 ? l.slice(0, -1) : l; return trimmed; });          // the double-click placed one corner too many on the same spot
      setFinished(true); setLive(EMPTY);
    };
    let frame = 0;
    const move = (e: maplibregl.MapMouseEvent) => {
      const s = live.current;
      if (dragging.current !== null) { const i = dragging.current; setPoints((l) => l.map((p, k) => (k === i ? [e.lngLat.lng, e.lngLat.lat] : p))); return; }
      if (s.tab !== "draw") return;
      if (s.finished) { const hit = map.queryRenderedFeatures(e.point, { layers: map.getLayer(`${DRAFT}-pts`) ? [`${DRAFT}-pts`] : [] }); setCursor(hit.length ? "grab" : ""); return; }
      if (s.points.length === 0) return;
      cancelAnimationFrame(frame);
      frame = requestAnimationFrame(() => {
        const last = s.points[s.points.length - 1], close = nearFirst(e);
        const cursor: Pt = close ? s.points[0] : [e.lngLat.lng, e.lngLat.lat];
        const feats: GeoJSON.Feature[] = [{ type: "Feature", properties: {}, geometry: { type: "LineString", coordinates: [last, cursor] } }];
        if (s.points.length >= 2 && !close) feats.push({ type: "Feature", properties: {}, geometry: { type: "LineString", coordinates: [cursor, s.points[0]] } });
        setLive({ type: "FeatureCollection", features: feats });
        setCursor(close ? "pointer" : "crosshair");
      });
    };
    const down = (e: maplibregl.MapMouseEvent) => {
      const s = live.current;
      if (s.tab !== "draw" || !s.finished) return;
      const hit = map.queryRenderedFeatures(e.point, { layers: map.getLayer(`${DRAFT}-pts`) ? [`${DRAFT}-pts`] : [] })[0];
      const idx = hit ? Number(hit.properties?.label) - 1 : -1;
      if (idx >= 0) { dragging.current = idx; e.preventDefault(); map.dragPan.disable(); setCursor("grabbing"); }
    };
    const up = () => { if (dragging.current !== null) { dragging.current = null; map.dragPan.enable(); setCursor(""); } };
    map.on("click", click); map.on("dblclick", dbl); map.on("mousemove", move); map.on("mousedown", down); map.on("mouseup", up);
    return () => { cancelAnimationFrame(frame); map.off("click", click); map.off("dblclick", dbl); map.off("mousemove", move); map.off("mousedown", down); map.off("mouseup", up); setCursor(""); map.doubleClickZoom.enable(); map.dragPan.enable(); setLive(EMPTY); };
  }, [map, tab, finished]);
  useEffect(() => {
    const key = (e: KeyboardEvent) => {
      const el = e.target as HTMLElement | null;
      if (el && (el.tagName === "INPUT" || el.tagName === "TEXTAREA" || el.tagName === "SELECT")) return;
      const s = live.current;
      if (e.key === "Escape") { e.preventDefault(); if (s.points.length > 0 || s.finished) { setFinished(false); setPoints([]); } else onBack(); return; }
      if (s.tab !== "draw") return;
      if (e.key === "Enter" && !s.finished && canFinish(s.points)) { e.preventDefault(); setFinished(true); }
      if ((e.key === "Backspace" || (e.key === "z" && !e.ctrlKey && !e.metaKey)) && s.points.length > 0) { e.preventDefault(); setFinished(false); setPoints((l) => l.slice(0, -1)); }
    };
    window.addEventListener("keydown", key);
    return () => window.removeEventListener("keydown", key);
  }, [onBack]);
  useEffect(() => {                                                                   // is the drawn shape allowed (size, corners)? asked of the server, a moment after the last corner
    if (!polygon) { seq.current += 1; setCheck({ loading: false }); return; }
    const mine = ++seq.current;
    setCheck({ loading: true });
    const wait = debouncer(() => { checkShape(polygon as GeoJSON.Polygon).then((r) => { if (seq.current === mine) setCheck({ loading: false, r }); }, (e) => { if (seq.current === mine) setCheck({ loading: false, error: msg(e) }); }); }, 400);
    wait.call();
    return () => wait.cancel();
  }, [polygon]);

  const read = async (list: File[], withCrs?: string) => {
    setPreview(null); clearError();
    const r = await run(() => previewFiles(list, withCrs));
    if (r.ok) {
      setPreview(r.value);
      setPicked(new Set(r.value.shapes.filter((s) => !s.error && s.geometry).map((s) => s.index)));
      setNames(Object.fromEntries(r.value.shapes.map((s, i) => [s.index, s.name?.trim() || `Area ${i + 1}`])));
      const b = bboxOfMany(r.value.shapes.map((s) => bboxOf(s.geometry as never)));
      if (b) safeFit(map, [[b[0], b[1]], [b[2], b[3]]], { padding: 60, maxZoom: 14, duration: 600 });
    }
  };
  const chosen = (preview?.shapes ?? []).filter((s) => picked.has(s.index) && !s.error && s.geometry);
  const uploadProblem = !preview ? "" : chosen.length === 0 ? "Choose at least one area." : chosen.find((s) => nameProblem(names[s.index] ?? "")) ? "Give every chosen area a name (at least 2 letters)." : "";
  const borderCodes = selectedBorders.length ? selectedBorders : undefined;
  const finish = (text: string) => { setConfirm(null); onSaved(text); onBack(); };
  const saveDrawn = async (password: string) => { const a = await addArea({ name, geometry: polygon as GeoJSON.Polygon, border_codes: borderCodes, password }); finish(`Area "${a.name}" is now watched on OpenStreetMap.${a.history_loading ? LOADING : ""}`); };
  const saveUploaded = async (password: string) => {
    let saved = 0, loading = false; const failed: string[] = [];
    for (const s of chosen) {
      try { const a = await addArea({ name: (names[s.index] ?? s.name).trim(), geometry: s.geometry as GeoJSON.Polygon, border_codes: borderCodes, password }); saved += 1; loading = loading || Boolean(a.history_loading); } catch (e) { failed.push(`${names[s.index]}: ${msg(e)}`); if (/at most \d+ areas/.test(msg(e))) break; }
    }
    if (failed.length) { setConfirm(null); throw new Error(`${saved} saved, ${failed.length} not saved. ${failed[0]}`); }
    finish(`${saved} area${saved === 1 ? "" : "s"} are now watched on OpenStreetMap.${loading ? LOADING : ""}`);
  };
  const saveRelation = async (password: string) => { const a = await addArea({ name: relName, relation_id: Number(relation), border_codes: borderCodes, password }); finish(`Area "${a.name}" is now watched on OpenStreetMap.${a.history_loading ? LOADING : ""}`); };
  const borderPicker = borders.length > 0 ? (
    <div className="space-y-1">
      <span className="block text-xs font-medium">Tag with border (optional)</span>
      <div className="flex flex-wrap gap-1.5" role="group" aria-label="Tag with border">
        {borders.map((b) => {
          const active = selectedBorders.includes(b.code);
          return (
            <button
              key={b.code}
              type="button"
              aria-pressed={active}
              onClick={() => toggleBorder(b.code)}
              className={`rounded-md border px-2 py-0.5 text-xs transition-colors ${active ? "border-primary bg-primary/15 font-medium text-primary" : "text-muted-foreground hover:bg-accent hover:text-foreground"}`}
              title={b.country}
            >
              {b.code}
            </button>
          );
        })}
      </div>
    </div>
  ) : null;
  const ask = (fn: (password: string) => Promise<void>) => (askPassword ? setConfirm(() => fn) : void run(() => fn("")));
  const canSaveDrawn = Boolean(polygon) && finished && !check.loading && Boolean(check.r) && !nameProblem(name);
  const tabBtn = (id: Tab, icon: React.ReactNode, label: string) => <button role="tab" type="button" aria-selected={tab === id} onClick={() => { setTab(id); clearError(); }} className={`flex flex-1 items-center justify-center gap-1.5 rounded px-2 py-1.5 text-xs ${tab === id ? "bg-primary text-primary-foreground" : "text-muted-foreground hover:text-foreground"}`}>{icon}{label}</button>;

  return (
    <div className="space-y-3" data-testid="osm-add-area">
      <div className="flex items-start gap-2">
        <Button size="icon" variant="ghost" className="h-8 w-8 shrink-0" onClick={onBack} aria-label="Back without saving"><ArrowLeft className="h-4 w-4" /></Button>
        <div className="min-w-0 flex-1"><h3 className="text-sm font-semibold">Watch a new area</h3><p className="text-xs text-muted-foreground">Edits OpenStreetMap contributors make inside it are collected; sensitive ones raise an alert.</p></div>
      </div>
      <div role="tablist" aria-label="How to add the area" className="flex rounded-md border p-0.5">{tabBtn("draw", <Hexagon className="h-3.5 w-3.5" aria-hidden="true" />, "Draw on the map")}{tabBtn("upload", <Upload className="h-3.5 w-3.5" aria-hidden="true" />, "Upload file")}{tabBtn("relation", <Hash className="h-3.5 w-3.5" aria-hidden="true" />, "OSM relation")}</div>

      {tab === "draw" && (
        <div className="space-y-3" role="tabpanel" aria-label="Draw an area">
          <p className="rounded-md bg-primary/10 p-2 text-xs" aria-live="polite">{hint(points.length, finished)} <span className="text-muted-foreground">Other watched areas are outlined on the map.</span></p>
          <div className="flex flex-wrap gap-2">
            <Button size="sm" variant="outline" onClick={() => { setFinished(false); setPoints((l) => l.slice(0, -1)); }} disabled={points.length === 0}><Undo2 className="me-1 h-4 w-4" aria-hidden="true" />Undo last corner</Button>
            <Button size="sm" variant="outline" onClick={() => { setFinished(false); setPoints([]); }} disabled={points.length === 0}><Eraser className="me-1 h-4 w-4" aria-hidden="true" />Clear</Button>
            <Button size="sm" onClick={() => setFinished(true)} disabled={!canFinish(points) || finished}>Finish</Button>
            <span className="self-center text-xs text-muted-foreground">{points.length} corner{points.length === 1 ? "" : "s"}{finished ? " · closed" : ""}</span>
          </div>
          <div className="min-h-[2.5rem] rounded-md border p-2 text-xs" aria-live="polite">
            {!polygon ? <span className="text-muted-foreground">Add at least three corners.</span> : check.loading ? <span className="text-muted-foreground">Checking the shape…</span>
              : check.error ? <span role="alert" className="text-destructive">{check.error}</span> : check.r ? <span><Badge tone="ok">Allowed</Badge> <span className="ml-1">{areaText(check.r.facts.area_km2)}, {check.r.facts.vertices - 1} corners.</span></span> : null}
          </div>
          <Field label="Name of the area" error={name && nameProblem(name) ? nameProblem(name) : undefined}>{(id) => <Input id={id} value={name} onChange={(e) => setName(e.target.value)} maxLength={120} placeholder="Tawang sector" />}</Field>
          {borderPicker}
          <ErrorNote error={error} />
          <div className="flex justify-end gap-2"><Button variant="outline" onClick={onBack}>Cancel</Button><Button onClick={() => ask(saveDrawn)} disabled={!canSaveDrawn || busy}><Save className="me-1 h-4 w-4" aria-hidden="true" />Watch this area</Button></div>
        </div>
      )}

      {tab === "upload" && (
        <div className="space-y-3" role="tabpanel" aria-label="Upload an area file">
          {!preview && <p className="text-xs text-muted-foreground">Choose a GeoJSON, KML or Shapefile (zipped, or its .shp, .shx, .dbf and .prj together). Each shape you keep becomes one watched area, shown on the map before you save it.</p>}
          <Field label="GeoJSON, KML or Shapefile">{(id) => <Input id={id} type="file" multiple accept={AREA_ACCEPT} disabled={busy} onChange={(e) => { const l = e.target.files ? Array.from(e.target.files) : []; setFiles(l); setCrs(""); if (l.length) void read(l); }} />}</Field>
          <ErrorNote error={error} />
          {preview?.shapes.some((s) => s.error?.code === "needs_crs") && (
            <div className="flex flex-wrap items-end gap-2 rounded-md border p-2"><Field label="Coordinate system (EPSG code)" className="min-w-[10rem] flex-1">{(id) => <Input id={id} value={crs} onChange={(e) => setCrs(e.target.value)} placeholder="32643" />}</Field><Button size="sm" onClick={() => void read(files, crs)} disabled={busy || !crs.trim()}>Read again</Button></div>
          )}
          {preview && (
            <ul className="divide-y rounded-md border" aria-label="Shapes found in the files">
              {preview.shapes.map((s) => {
                const usable = !s.error && s.geometry;
                return (
                  <li key={s.index} className="flex flex-wrap items-center gap-2 p-2">
                    <input type="checkbox" className="h-4 w-4 accent-[hsl(var(--primary))]" aria-label={`Use ${names[s.index] || s.name}`} checked={picked.has(s.index)} disabled={!usable || busy}
                      onChange={() => setPicked((cur) => { const n = new Set(cur); if (n.has(s.index)) n.delete(s.index); else n.add(s.index); return n; })} />
                    <div className="min-w-[8rem] flex-1">
                      <Input aria-label={`Name for shape ${s.index + 1}`} className="h-8 text-xs" value={names[s.index] ?? ""} disabled={!usable || busy} onChange={(e) => setNames((c) => ({ ...c, [s.index]: e.target.value }))} maxLength={120} />
                      {s.error ? <p role="alert" className="mt-1 text-xs text-destructive">{s.error.message}</p> : s.facts ? <p className="mt-1 text-xs text-muted-foreground">{areaText(s.facts.area_km2)}, {s.facts.vertices - 1} corners</p> : null}
                    </div>
                    {usable ? <Badge tone={picked.has(s.index) ? "info" : "neutral"}>{picked.has(s.index) ? "Chosen" : "Not chosen"}</Badge> : <Badge tone="bad">Cannot be used</Badge>}
                  </li>
                );
              })}
            </ul>
          )}
          {uploadProblem && picked.size > 0 && <p role="alert" className="text-xs text-destructive">{uploadProblem}</p>}
          {borderPicker}
          <div className="flex justify-end gap-2"><Button variant="outline" onClick={onBack} disabled={busy}>Cancel</Button><Button onClick={() => ask(saveUploaded)} disabled={busy || !preview || Boolean(uploadProblem)}><Save className="me-1 h-4 w-4" aria-hidden="true" />Watch {chosen.length || ""} area{chosen.length === 1 ? "" : "s"}</Button></div>
        </div>
      )}

      {tab === "relation" && (
        <div className="space-y-3" role="tabpanel" aria-label="Watch an OSM relation">
          <p className="text-xs text-muted-foreground">Use this for a whole border, state or district that OpenStreetMap already has as a relation. Open the object on openstreetmap.org: the number in <code>/relation/2027346</code> is its id.</p>
          <Field label="OSM relation id" error={relation && relationProblem(relation) ? relationProblem(relation) : undefined}>{(id) => <Input id={id} inputMode="numeric" value={relation} onChange={(e) => setRelation(e.target.value)} placeholder="2027346" />}</Field>
          <Field label="Name of the area" error={relName && nameProblem(relName) ? nameProblem(relName) : undefined}>{(id) => <Input id={id} value={relName} onChange={(e) => setRelName(e.target.value)} maxLength={120} placeholder="Arunachal Pradesh" />}</Field>
          {borderPicker}
          <ErrorNote error={error} />
          <div className="flex justify-end gap-2"><Button variant="outline" onClick={onBack}>Cancel</Button><Button onClick={() => ask(saveRelation)} disabled={busy || Boolean(relationProblem(relation)) || Boolean(nameProblem(relName))}><Save className="me-1 h-4 w-4" aria-hidden="true" />Watch this area</Button></div>
        </div>
      )}
      {limits && <p className="text-xs text-muted-foreground">Largest area: {limits.max_area_km2.toLocaleString("en-US")} km². Each person can watch up to {limits.max_areas_per_person} areas. {existing.length} watched now.</p>}
      {confirm && <PasswordConfirmDialog open title="Confirm adding the area" description="Enter your password to confirm." confirmLabel="Watch" onCancel={() => setConfirm(null)} onConfirm={confirm} />}
    </div>
  );
}
