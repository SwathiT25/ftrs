import type maplibregl from "maplibre-gl";
import { useEffect, useMemo, useRef, useState, type ReactNode } from "react";
import { createPortal } from "react-dom";
import { useOptionalSession } from "../../access/SessionContext";
import { Badge, ErrorNote, Field, useAction } from "../../admin/ui";
import { Button, Input } from "@geoint/ui";
import { ArrowLeft, Check, Eraser, FileUp, GitCompare, Hexagon, Undo2, X } from "lucide-react";
import { areaText, bboxOf, canFinish, createPolygonPlace, draftCollection, drawnPolygon, factsText, limitsText, nameProblem, type PolygonGeometry } from "./areas";
import { DRAWING_CARD_CLASS, drawAdd, drawFinish, drawHint, drawMove, drawStart, drawUndo, isCloseClick, isDoubleClickPart, needsPassword, validBox, type ClickRec } from "./maptools";
import { focusOn } from "./mapFocus";
import { useAreaCheck } from "./useAreaCheck";
import { AreaCompare } from "./AreaCompare";
import { defaultChangeName } from "./changescan";

const SRC = "monitoring-area-draw";
const HOVER = `${SRC}-hover`;
const LAYERS = [`${SRC}-fill`, `${SRC}-line`, `${SRC}-corner`, `${HOVER}-line`];
const CORNER = LAYERS[2];
const BLUE = "#2563eb";

/** One numbered step of the change-detection flow. */
function Step({ n, label, state }: { n: number; label: string; state: "done" | "now" | "next" }) {
  return (
    <li className={`flex items-center gap-1.5 text-xs ${state === "now" ? "font-semibold text-foreground" : "text-muted-foreground"}`} aria-current={state === "now" ? "step" : undefined}>
      <span className={`flex h-5 w-5 items-center justify-center rounded-full border text-[11px] ${state === "done" ? "border-emerald-600 bg-emerald-600 text-white" : state === "now" ? "border-primary bg-primary text-primary-foreground" : "border-border"}`}>
        {state === "done" ? <Check className="h-3 w-3" aria-hidden="true" /> : n}
      </span>
      {label}
    </li>
  );
}

/** Draw an area ON THE MAIN MAP. Click to place corners (a dashed line follows the pointer), click the first corner / double-click / press Enter to close the outline, then drag any corner
 *  to adjust it. Undo with Backspace or Ctrl+Z, Esc closes. The outline, corners and fill are a temporary source and layers that are always removed again (on close, on Esc, and when the
 *  map is rebuilt); map double-click zoom and dragging are switched off only while needed and put back.
 *  Step 1 is only the drawing; once the outline is closed step 2 shows what was drawn, the name and (in change-detection mode) the past and present dates with quick choices. */
export default function MapAreaDrawing({ map, onClose, onOpenFile, onSaved, mode = "watch" }: {
  map: maplibregl.Map;
  /** "watch" saves the area as a place; "change" (Processing -> Change detection -> Draw a polygon) saves NOTHING: it asks for a past and a present date, finds which days have a
   *  picture (offering nearby days when one has none) and compares them temporarily. */
  mode?: "watch" | "change";
  onClose: () => void;
  onOpenFile: () => void;
  onSaved?: () => void;
}) {
  const session = useOptionalSession();
  const askPassword = needsPassword(session?.session);
  const change = mode === "change";
  const [draw, setDraw] = useState(drawStart);
  const [name, setName] = useState("");
  const [password, setPassword] = useState("");
  const [saved, setSaved] = useState<{ name: string; areaKm2: number; tiles: number; id: number } | null>(null);
  const [started, setStarted] = useState(false);
  const { busy, error, run } = useAction();
  const latest = useRef({ draw, saved });
  latest.current = { draw, saved };
  const lastClick = useRef<ClickRec | null>(null);
  const dragging = useRef<number | null>(null);
  const droppedAt = useRef(0);
  const polygon: PolygonGeometry | null = useMemo(() => (draw.points.length >= 3 ? drawnPolygon(draw.points) : null), [draw.points]);
  const check = useAreaCheck(polygon);
  const step: 1 | 2 | 3 = change ? (started ? 3 : draw.finished ? 2 : 1) : saved ? 3 : draw.finished ? 2 : 1;
  const shapeKey = polygon ? polygon.coordinates[0].map((p) => p.join(",")).join(";") : "";

  // the temporary layers: added now, put back if the basemap changes, removed when this goes away
  useEffect(() => {
    const push = () => {
      try { (map.getSource(SRC) as maplibregl.GeoJSONSource | undefined)?.setData(draftCollection(latest.current.draw.points, latest.current.draw.finished)); } catch { /* style is loading */ }
    };
    const ensure = () => {
      try {
        if (map.getSource(SRC)) return;
        map.addSource(SRC, { type: "geojson", data: { type: "FeatureCollection", features: [] } });
        map.addSource(HOVER, { type: "geojson", data: { type: "FeatureCollection", features: [] } });
        map.addLayer({ id: LAYERS[0], type: "fill", source: SRC, filter: ["==", ["get", "kind"], "fill"], paint: { "fill-color": BLUE, "fill-opacity": 0.22 } });
        map.addLayer({ id: LAYERS[1], type: "line", source: SRC, filter: ["==", ["get", "kind"], "line"], paint: { "line-color": BLUE, "line-width": 3 } });
        map.addLayer({ id: LAYERS[3], type: "line", source: HOVER, paint: { "line-color": BLUE, "line-width": 2, "line-dasharray": [2, 2] } });
        map.addLayer({
          id: CORNER, type: "circle", source: SRC, filter: ["==", ["get", "kind"], "corner"],
          paint: {
            "circle-radius": ["case", ["==", ["get", "label"], "1"], 8, 6],
            "circle-color": ["case", ["==", ["get", "label"], "1"], "#16a34a", "#ffffff"],
            "circle-stroke-color": BLUE, "circle-stroke-width": 2,
          },
        });
        push();
      } catch { /* style is loading: the next styledata tries again */ }
    };
    ensure();
    map.on("styledata", ensure);
    return () => {
      map.off("styledata", ensure);
      try {
        for (const id of LAYERS) if (map.getLayer(id)) map.removeLayer(id);
        for (const id of [SRC, HOVER]) if (map.getSource(id)) map.removeSource(id);
      } catch { /* the map was removed */ }
    };
  }, [map]);
  useEffect(() => {
    try { (map.getSource(SRC) as maplibregl.GeoJSONSource | undefined)?.setData(draftCollection(draw.points, draw.finished)); } catch { /* style is loading */ }
    if (draw.finished || draw.points.length === 0) { try { (map.getSource(HOVER) as maplibregl.GeoJSONSource | undefined)?.setData({ type: "FeatureCollection", features: [] }); } catch { /* style is loading */ } }
  }, [map, draw]);

  // pointer: clicks add corners, the first corner closes, a dashed line follows the pointer, corners can be dragged
  useEffect(() => {
    const zoomWasOn = map.doubleClickZoom.isEnabled();
    map.doubleClickZoom.disable();
    const canvas = map.getCanvas();
    const cursor = canvas.style.cursor;
    const setHover = (to: [number, number] | null) => {
      const { draw: d } = latest.current;
      const last = d.points[d.points.length - 1];
      try {
        (map.getSource(HOVER) as maplibregl.GeoJSONSource | undefined)?.setData({
          type: "FeatureCollection",
          features: to && last && !d.finished ? [{ type: "Feature", properties: {}, geometry: { type: "LineString", coordinates: [last, to] } }] : [],
        });
      } catch { /* style is loading */ }
    };
    const overCorner = (point: maplibregl.PointLike) => { try { return map.getLayer(CORNER) ? map.queryRenderedFeatures(point, { layers: [CORNER] }) : []; } catch { return []; } };
    const onClick = (e: maplibregl.MapMouseEvent) => {
      if (latest.current.saved || dragging.current !== null || Date.now() - droppedAt.current < 250) return;
      const rec = { x: e.point.x, y: e.point.y, t: Date.now() };
      const second = isDoubleClickPart(lastClick.current, rec);
      lastClick.current = rec;
      if (second || latest.current.draw.finished) return;
      const pts = latest.current.draw.points;
      const first = pts[0] ? map.project(pts[0] as [number, number]) : null;
      if (isCloseClick(first, e.point, pts.length)) { setDraw((s) => drawFinish(s)); return; }
      setDraw((s) => drawAdd(s, [e.lngLat.lng, e.lngLat.lat]));
    };
    const onDouble = (e: maplibregl.MapMouseEvent) => { e.preventDefault(); if (!latest.current.saved) setDraw((s) => drawFinish(s)); };
    const onMove = (e: maplibregl.MapMouseEvent) => {
      if (dragging.current !== null) { const i = dragging.current; setDraw((s) => drawMove(s, i, [e.lngLat.lng, e.lngLat.lat])); return; }
      const { draw: d, saved: done } = latest.current;
      const onCorner = overCorner(e.point).length > 0;
      canvas.style.cursor = done ? "" : onCorner ? "grab" : d.finished ? "" : "crosshair";
      setHover(onCorner ? null : [e.lngLat.lng, e.lngLat.lat]);
    };
    const onDown = (e: maplibregl.MapMouseEvent) => {
      if (latest.current.saved) return;
      const hit = overCorner(e.point)[0];
      const label = Number(hit?.properties?.label);
      if (!hit || !Number.isFinite(label)) return;
      e.preventDefault();
      dragging.current = label - 1;
      map.dragPan.disable();
      canvas.style.cursor = "grabbing";
    };
    const onUp = () => {
      if (dragging.current === null) return;
      dragging.current = null;
      droppedAt.current = Date.now();
      map.dragPan.enable();
      canvas.style.cursor = latest.current.draw.finished ? "" : "crosshair";
    };
    const onLeave = () => setHover(null);
    canvas.style.cursor = "crosshair";
    map.on("click", onClick);
    map.on("dblclick", onDouble);
    map.on("mousemove", onMove);
    map.on("mousedown", onDown);
    map.on("mouseup", onUp);
    canvas.addEventListener("mouseleave", onLeave);
    return () => {
      map.off("click", onClick);
      map.off("dblclick", onDouble);
      map.off("mousemove", onMove);
      map.off("mousedown", onDown);
      map.off("mouseup", onUp);
      canvas.removeEventListener("mouseleave", onLeave);
      canvas.style.cursor = cursor;
      map.dragPan.enable();
      if (zoomWasOn) map.doubleClickZoom.enable();
    };
  }, [map]);

  // keyboard: Esc closes, Enter closes the outline, Backspace / Ctrl+Z undo (never while typing in a field)
  useEffect(() => {
    const keys = (e: KeyboardEvent) => {
      if (e.key === "Escape") { onClose(); return; }
      const target = e.target as HTMLElement | null;
      if (target && (target.tagName === "INPUT" || target.tagName === "TEXTAREA" || target.tagName === "SELECT" || target.isContentEditable)) return;
      if (latest.current.saved) return;
      if (e.key === "Enter") { e.preventDefault(); setDraw((s) => drawFinish(s)); }
      else if (e.key === "Backspace" || ((e.ctrlKey || e.metaKey) && e.key.toLowerCase() === "z")) { e.preventDefault(); setDraw((s) => drawUndo(s)); }
    };
    document.addEventListener("keydown", keys);
    return () => document.removeEventListener("keydown", keys);
  }, [onClose]);

  const given = name.trim();
  const problem = nameProblem(name);
  const canSave = Boolean(polygon) && draw.finished && !check.loading && !check.error && Boolean(check.facts) && !problem && !saved && (!askPassword || password.length > 0);
  const save = async () => {
    if (!polygon) return;
    const r = await run(() => createPolygonPlace(given, polygon, password));
    if (!r.ok) return;
    setSaved({ name: r.value.location_name, areaKm2: r.value.facts.area_km2, tiles: r.value.facts.tile_count, id: r.value.location_id });
    setPassword("");
    focusOn(map, validBox(r.value.facts.bounds) ?? bboxOf(polygon), polygon);
    onSaved?.();
  };
  const again = () => { setSaved(null); setStarted(false); setDraw(drawStart()); setName(""); setPassword(""); lastClick.current = null; };
  const reopen = () => setDraw((s) => ({ ...s, finished: false }));

  const verdict: ReactNode = !polygon ? null
    : check.loading ? <span className="text-muted-foreground">Checking the shape…</span>
    : check.error ? <span role="alert" className="text-destructive">{check.error}</span>
    : check.facts ? <span><Badge tone="ok">Allowed</Badge> <span className="ms-1">{factsText(check.facts, draw.points.length)}</span></span> : null;

  const title = change ? "Change detection · draw a polygon" : "Add an area";
  // A GeoInt-style floating card, inside the map's own box: top right, just under the toolbar, clear of the left panels and of the map's own controls.
  const card = (
    <section role="region" aria-label={change ? "Change detection on a drawn polygon" : "Add an area"} data-testid="map-area-drawing"
      onPointerDown={(e) => e.stopPropagation()} onWheel={(e) => e.stopPropagation()} onDoubleClick={(e) => e.stopPropagation()}
      className={DRAWING_CARD_CLASS}>
      <div className="flex items-center justify-between gap-2 border-b border-border bg-muted/50 px-3 py-1.5">
        <h2 className="text-sm font-semibold">{change ? <GitCompare className="me-1 inline h-4 w-4" aria-hidden="true" /> : <Hexagon className="me-1 inline h-4 w-4" aria-hidden="true" />}{title}</h2>
        <Button type="button" size="sm" variant="ghost" className="h-7 w-7 p-0" onClick={onClose} aria-label="Close (Esc)"><X className="h-4 w-4" /></Button>
      </div>
      {change && (
        <ol className="flex items-center justify-between gap-2 border-b border-border px-3 py-2" aria-label="Steps" data-testid="draw-steps">
          <Step n={1} label="Draw" state={step === 1 ? "now" : "done"} />
          <Step n={2} label="Dates & pictures" state={step === 2 ? "now" : step > 2 ? "done" : "next"} />
          <Step n={3} label="Result" state={step === 3 ? "now" : "next"} />
        </ol>
      )}
      <div className="space-y-3 overflow-y-auto p-3">
        {step === 1 && (
          <>
            <p className="rounded-md bg-muted/60 p-2 text-sm" aria-live="polite" data-testid="draw-hint">{drawHint(draw)}</p>
            <div className="flex flex-wrap gap-1.5">
              <Button type="button" size="sm" variant="outline" onClick={() => setDraw((s) => drawUndo(s))} disabled={draw.points.length === 0} title="Backspace or Ctrl+Z"><Undo2 className="me-1 h-3.5 w-3.5" aria-hidden="true" />Undo</Button>
              <Button type="button" size="sm" variant="outline" onClick={() => setDraw(drawStart())} disabled={draw.points.length === 0}><Eraser className="me-1 h-3.5 w-3.5" aria-hidden="true" />Clear</Button>
              <Button type="button" size="sm" onClick={() => setDraw((s) => drawFinish(s))} disabled={!canFinish(draw.points)} title="Enter" data-testid="draw-finish"><Check className="me-1 h-3.5 w-3.5" aria-hidden="true" />Close outline</Button>
            </div>
            {polygon && <div className="rounded-md border p-2 text-xs" aria-live="polite" data-testid="map-draw-check">{verdict}</div>}
            <p className="text-[11px] text-muted-foreground">Tip: after closing the outline you can drag any corner to adjust it.</p>
            <Button type="button" variant="link" size="sm" className="h-auto p-0" onClick={onOpenFile}><FileUp className="me-1 h-3.5 w-3.5" aria-hidden="true" />{change ? "Use a GeoJSON file instead" : "Add from a file instead"}</Button>
          </>
        )}

        {change && step >= 2 && polygon && (
          <>
            {step === 2 && (
              <div className="space-y-1 rounded-md border p-2 text-xs" aria-live="polite" data-testid="map-draw-check">
                <div>{verdict}</div>
                <Button type="button" variant="link" size="sm" className="h-auto p-0 text-xs" onClick={reopen}><ArrowLeft className="me-1 h-3 w-3" aria-hidden="true" />Back to the drawing</Button>
              </div>
            )}
            {step === 2 && (
              <Field label="Name (optional)" hint="Only to label the result. Nothing is saved as a place.">
                {(id) => <Input id={id} value={name} onChange={(e) => setName(e.target.value)} maxLength={120} placeholder={defaultChangeName()} autoComplete="off" />}
              </Field>
            )}
            <AreaCompare shapes={[{ key: shapeKey, name: name.trim(), geometry: polygon as unknown as { type: string }, source: "drawn" }]} onStarted={() => setStarted(true)} onLocated={(box) => focusOn(map, box)} />
            {step === 3 && <div className="flex gap-2"><Button type="button" size="sm" onClick={again}>Draw another</Button><Button type="button" size="sm" variant="outline" onClick={onClose}>Close</Button></div>}
          </>
        )}

        {!change && step === 2 && (
          <>
            <div className="space-y-1 rounded-md border p-2 text-xs" aria-live="polite" data-testid="map-draw-check">
              <div>{verdict}</div>
              {check.limits && <p className="text-[11px] text-muted-foreground">{limitsText(check.limits)}</p>}
              <Button type="button" variant="link" size="sm" className="h-auto p-0 text-xs" onClick={reopen} disabled={busy}><ArrowLeft className="me-1 h-3 w-3" aria-hidden="true" />Back to the drawing</Button>
            </div>
            <Field label="Name of the area" error={name && problem ? problem : undefined}>
              {(id) => <Input id={id} value={name} onChange={(e) => setName(e.target.value)} maxLength={120} placeholder="North apron" autoComplete="off" />}
            </Field>
            {askPassword && <Field label="Your password" hint="Needed to save, as for the other forms.">{(id) => <Input id={id} type="password" autoComplete="current-password" value={password} onChange={(e) => setPassword(e.target.value)} />}</Field>}
            <ErrorNote error={error} />
            <div className="flex justify-end gap-2">
              <Button type="button" size="sm" variant="outline" onClick={onClose} disabled={busy}>Cancel</Button>
              <Button type="button" size="sm" onClick={() => void save()} disabled={!canSave || busy} data-testid="map-area-save">{busy ? "Saving…" : "Save area"}</Button>
            </div>
          </>
        )}

        {!change && step === 3 && saved && (
          <div role="status" className="space-y-2 text-sm" data-testid="area-saved">
            <p>Saved <strong>{saved.name}</strong> ({areaText(saved.areaKm2)}, about {saved.tiles} picture tiles). The map is showing it now.</p>
            <div className="flex gap-2"><Button type="button" size="sm" onClick={again}>Draw another</Button><Button type="button" size="sm" variant="outline" onClick={onClose}>Close</Button></div>
          </div>
        )}
      </div>
    </section>
  );
  return createPortal(card, map.getContainer());
}
