import { askConfirm } from "@app/lib/confirm-ask";
import type { GeoJSONSource, Map as MapLibreMap, MapMouseEvent } from "maplibre-gl";
import type { Feature, FeatureCollection, Point } from "geojson";
import { bounds, containsPoint, insertVertex, midpoints, moveVertex, polygonFromPoints, polygonsOf, rectangle, removeVertex, translateGeometry, vertexAt, vertexRefs, type Pt, type VertexRef } from "./geometry";
import { dispatch, getEditor, getShowDeleted, subscribeEditor } from "./store";
import { addDraftPoint, addPolygon, deleteSelected, redo, refuse, select, setGeometries, setGeometry, setTool, undo, type EditorState } from "./state";
import type { AreaGeometry } from "../types";

const SRC = { sel: "rv-sel", verts: "rv-verts", draft: "rv-draft", removed: "rv-removed", box: "rv-box" } as const;
const LAYERS = ["rv-removed-fill", "rv-removed-casing", "rv-removed-line", "rv-sel-fill", "rv-sel-line", "rv-mid", "rv-vert", "rv-draft-fill", "rv-draft-line", "rv-draft-pt", "rv-box-fill", "rv-box-line"] as const;
const hitRadiusAtZoom = (map: MapLibreMap) => Math.min(10, Math.max(5.5, 5.5 + Math.max(0, map.getZoom() - 8) * 0.28));

const empty = (): FeatureCollection => ({ type: "FeatureCollection", features: [] });

function ensureLayers(map: MapLibreMap): void {
  for (const id of Object.values(SRC)) if (!map.getSource(id)) map.addSource(id, { type: "geojson", data: empty() });
  const add = (spec: Parameters<MapLibreMap["addLayer"]>[0]) => { if (!map.getLayer(spec.id)) map.addLayer(spec); };
  add({ id: "rv-sel-fill", type: "fill", source: SRC.sel, paint: { "fill-color": "#ffffff", "fill-opacity": 0 } });
  add({ id: "rv-sel-line", type: "line", source: SRC.sel, paint: { "line-color": "#ffffff", "line-width": 1.6, "line-opacity": 1 } });
  // Removed shapes use dark red, distinct from the Infrastructure class red,
  // with a white casing so they remain legible on bright imagery.
  add({ id: "rv-removed-fill", type: "fill", source: SRC.removed, paint: { "fill-color": "#7f1d1d", "fill-opacity": 0.15 } });
  add({ id: "rv-removed-casing", type: "line", source: SRC.removed, paint: { "line-color": "#ffffff", "line-width": 2.4, "line-opacity": 0.88 } });
  add({ id: "rv-removed-line", type: "line", source: SRC.removed, paint: { "line-color": "#7f1d1d", "line-width": 1.35, "line-opacity": 1 } });
  add({ id: "rv-draft-fill", type: "fill", source: SRC.draft, filter: ["==", ["geometry-type"], "Polygon"], paint: { "fill-color": "#b91c1c", "fill-opacity": 0.2 } });
  add({ id: "rv-draft-line", type: "line", source: SRC.draft, filter: ["!=", ["geometry-type"], "Point"], paint: { "line-color": "#b91c1c", "line-width": 1.05 } });
  add({ id: "rv-draft-pt", type: "circle", source: SRC.draft, filter: ["==", ["geometry-type"], "Point"], paint: { "circle-radius": 2.5, "circle-color": "#b91c1c", "circle-stroke-color": "#ffffff", "circle-stroke-width": 0.8 } });
  add({ id: "rv-mid", type: "circle", source: SRC.verts, filter: ["any", ["==", ["get", "kind"], "mid"], ["==", ["get", "kind"], "hover-mid"]], paint: { "circle-radius": ["case", ["==", ["get", "kind"], "hover-mid"], 4.2, 2.3], "circle-color": "#facc15", "circle-opacity": 0.95, "circle-stroke-color": "#0f172a", "circle-stroke-width": 0.8 } });
  add({ id: "rv-vert", type: "circle", source: SRC.verts, filter: ["any", ["==", ["get", "kind"], "vertex"], ["==", ["get", "kind"], "hover-vertex"]], paint: { "circle-radius": ["interpolate", ["linear"], ["zoom"], 3, 1.7, 10, 2.35, 16, 3.1, 21, 3.7], "circle-color": ["case", ["==", ["get", "kind"], "hover-vertex"], "#38bdf8", "#ffffff"], "circle-stroke-color": "#0f172a", "circle-stroke-width": 1 } });
  add({ id: "rv-box-fill", type: "fill", source: SRC.box, paint: { "fill-color": "#60a5fa", "fill-opacity": 0.12 } });
  add({ id: "rv-box-line", type: "line", source: SRC.box, paint: { "line-color": "#60a5fa", "line-width": 2, "line-dasharray": [2, 1] } });
  for (const id of LAYERS) if (map.getLayer(id)) map.moveLayer(id);            // above everything the Layers panel adds later
}

const px = (map: MapLibreMap, p: Pt) => map.project(p);
/** Douglas-Peucker on screen points: the indexes worth keeping (always the ends) for a wobble of at most ``tol`` pixels. */
function simplifyPx(pts: { x: number; y: number }[], tol: number): number[] {
  if (pts.length <= 3) return pts.map((_, i) => i);
  const keep = new Set<number>([0, pts.length - 1]);
  const stack: [number, number][] = [[0, pts.length - 1]];
  while (stack.length) {
    const [a, b] = stack.pop()!;
    let far = -1, worst = tol;
    const dx = pts[b].x - pts[a].x, dy = pts[b].y - pts[a].y, len = Math.hypot(dx, dy) || 1;
    for (let i = a + 1; i < b; i++) {
      const d = Math.abs(dy * pts[i].x - dx * pts[i].y + pts[b].x * pts[a].y - pts[b].y * pts[a].x) / len;
      if (d > worst) { worst = d; far = i; }
    }
    if (far >= 0) { keep.add(far); stack.push([a, far], [far, b]); }
  }
  return [...keep].sort((p, q) => p - q);
}

const dist = (a: { x: number; y: number }, b: { x: number; y: number }) => Math.hypot(a.x - b.x, a.y - b.y);
const pt = (e: MapMouseEvent): Pt => [e.lngLat.lng, e.lngLat.lat];
const liveFeatures = (s: EditorState) => s.features.filter((f) => f.status !== "deleted");

/** The one selected polygon whose corners can be dragged. */
function singleSelected(s: EditorState) {
  return s.selection.length === 1 ? liveFeatures(s).find((f) => f.id === s.selection[0]) ?? null : null;
}

/**
 * Wire the editing tools onto the map: click to select, drag a corner, click a yellow middle dot to add a corner, double-click a corner to
 * remove it, draw a polygon or a rectangle, Delete / Esc / Enter / Ctrl+Z. Returns a function that removes everything again.
 */
export function attachMapEditor(map: MapLibreMap): () => void {
  let drag: { kind: "vertex"; id: string; ref: VertexRef; geometry: AreaGeometry; start: { x: number; y: number }; moved: boolean }
    | { kind: "shapes"; starts: Map<string, AreaGeometry>; start: Pt; geometries: Map<string, AreaGeometry>; startPx: { x: number; y: number }; moved: boolean }
    | null = null;
  let box: { start: { x: number; y: number }; end: { x: number; y: number } } | null = null;
  let hovered: { id: string; kind: "vertex" | "mid"; ref: VertexRef; at: Pt } | null = null;
  let cursor: Pt | null = null;
  let suppressClick = false;                 // the click the browser sends right after a drag ends must not select anything
  const wasDoubleZoom = map.doubleClickZoom.isEnabled();
  const wasBoxZoom = map.boxZoom.isEnabled();
  map.boxZoom.disable();                       // Shift + drag selects shapes here instead of zooming to a box
  map.doubleClickZoom.disable();

  const draw = () => {
    const s = getEditor();
    if (!s) return;
    ensureLayers(map);
    const sel = liveFeatures(s).filter((f) => s.selection.includes(f.id)).map((f): Feature => ({ type: "Feature", properties: {}, geometry: drag?.kind === "vertex" && drag.id === f.id ? drag.geometry : drag?.kind === "shapes" ? drag.geometries.get(f.id) ?? f.geometry : f.geometry }));
    (map.getSource(SRC.sel) as GeoJSONSource).setData({ type: "FeatureCollection", features: sel });
    const shownDeleted = getShowDeleted();
    const removed = (shownDeleted === false ? [] : s.features).filter((f) => (shownDeleted === true || f.id === shownDeleted) && f.origin === "model" && f.status === "deleted" && f.original).map((f): Feature => ({
      type: "Feature", id: `${f.id}~removed-overlay`, properties: {}, geometry: f.original!,
    }));
    (map.getSource(SRC.removed) as GeoJSONSource).setData({ type: "FeatureCollection", features: removed });
    const one = singleSelected(s);
    const verts: Feature<Point>[] = [];
    if (one) {
      const g = drag?.kind === "vertex" && drag.id === one.id ? drag.geometry : one.geometry;
      vertexRefs(g).forEach((r) => verts.push({ type: "Feature", properties: { kind: hovered?.id === one.id && hovered.kind === "vertex" && sameRef(hovered.ref, r) ? "hover-vertex" : "vertex" }, geometry: { type: "Point", coordinates: vertexAt(g, r) } }));
      midpoints(g).forEach((m) => verts.push({ type: "Feature", properties: { kind: "mid" }, geometry: { type: "Point", coordinates: m.at } }));
      if (hovered?.id === one.id && hovered.kind === "mid") verts.push({ type: "Feature", properties: { kind: "hover-mid" }, geometry: { type: "Point", coordinates: hovered.at } });
    }
    (map.getSource(SRC.verts) as GeoJSONSource).setData({ type: "FeatureCollection", features: verts });
    const dr: Feature[] = s.draft.map((p) => ({ type: "Feature", properties: {}, geometry: { type: "Point", coordinates: p } }));
    const path = s.tool === "rect" && s.draft.length === 1 && cursor ? rectPoints(s.draft[0], cursor) : [...s.draft, ...(cursor && s.draft.length ? [cursor] : [])];
    if (path.length >= 2) dr.push({ type: "Feature", properties: {}, geometry: path.length >= 3 ? { type: "Polygon", coordinates: [[...path, path[0]]] } : { type: "LineString", coordinates: path } });
    (map.getSource(SRC.draft) as GeoJSONSource).setData({ type: "FeatureCollection", features: dr });
    const boxFeature: Feature[] = box ? [{ type: "Feature", properties: {}, geometry: { type: "Polygon", coordinates: [[
      map.unproject([box.start.x, box.start.y]).toArray(), map.unproject([box.end.x, box.start.y]).toArray(), map.unproject([box.end.x, box.end.y]).toArray(), map.unproject([box.start.x, box.end.y]).toArray(), map.unproject([box.start.x, box.start.y]).toArray(),
    ]] } }] : [];
    (map.getSource(SRC.box) as GeoJSONSource).setData({ type: "FeatureCollection", features: boxFeature });
    map.getCanvas().style.cursor = s.tool === "select" ? (drag?.kind === "shapes" ? "grabbing" : "") : "crosshair";
  };

  const rectPoints = (a: Pt, b: Pt): Pt[] => [[a[0], a[1]], [b[0], a[1]], [b[0], b[1]], [a[0], b[1]]];
  const sameRef = (a: VertexRef, b: VertexRef) => a.poly === b.poly && a.ring === b.ring && a.idx === b.idx;

  const segmentIntersectsRect = (a: { x: number; y: number }, b: { x: number; y: number }, left: number, top: number, right: number, bottom: number) => {
    const inside = (p: { x: number; y: number }) => p.x >= left && p.x <= right && p.y >= top && p.y <= bottom;
    if (inside(a) || inside(b)) return true;
    const orient = (p: typeof a, q: typeof a, r: typeof a) => (q.x - p.x) * (r.y - p.y) - (q.y - p.y) * (r.x - p.x);
    const crosses = (p: typeof a, q: typeof a, r: typeof a, t: typeof a) => orient(p, q, r) * orient(p, q, t) <= 0 && orient(r, t, p) * orient(r, t, q) <= 0;
    const corners = [{ x: left, y: top }, { x: right, y: top }, { x: right, y: bottom }, { x: left, y: bottom }];
    return corners.some((p, i) => crosses(a, b, p, corners[(i + 1) % corners.length]));
  };
  const intersectsBox = (geometry: AreaGeometry, selectionBox: NonNullable<typeof box>) => {
    const left = Math.min(selectionBox.start.x, selectionBox.end.x), right = Math.max(selectionBox.start.x, selectionBox.end.x);
    const top = Math.min(selectionBox.start.y, selectionBox.end.y), bottom = Math.max(selectionBox.start.y, selectionBox.end.y);
    const corners: Pt[] = [[left, top], [right, top], [right, bottom], [left, bottom]].map(([x, y]) => { const ll = map.unproject([x, y]); return [ll.lng, ll.lat]; });
    if (corners.some((p) => containsPoint(geometry, p))) return true;
    return polygonsOf(geometry).some((polygon) => polygon.some((ring) => {
      const screen = ring.map(([lng, lat]) => map.project([lng, lat]));
      if (screen.some((p) => p.x >= left && p.x <= right && p.y >= top && p.y <= bottom)) return true;
      return screen.some((p, i) => segmentIntersectsRect(p, screen[(i + 1) % screen.length], left, top, right, bottom));
    }));
  };

  const hitCorner = (s: EditorState, e: MapMouseEvent): { kind: "vertex" | "mid"; ref: VertexRef; at: Pt } | null => {
    const one = singleSelected(s);
    if (!one) return null;
    const hitPx = hitRadiusAtZoom(map);
    let best: { kind: "vertex" | "mid"; ref: VertexRef; at: Pt; d: number } | null = null;
    for (const r of vertexRefs(one.geometry)) { const at = vertexAt(one.geometry, r); const d = dist(px(map, at), e.point); if (d <= hitPx && (!best || d < best.d)) best = { kind: "vertex", ref: r, at, d }; }
    if (best) return best;
    const polygons = polygonsOf(one.geometry);
    for (let poly = 0; poly < polygons.length; poly++) {
      for (let ringIndex = 0; ringIndex < polygons[poly].length; ringIndex++) {
        const vertices = polygons[poly][ringIndex].slice(0, -1);
        for (let idx = 0; idx < vertices.length; idx++) {
        const coordinate = vertices[idx];
        const a = map.project(coordinate as Pt), b = map.project(vertices[(idx + 1) % vertices.length] as Pt);
        const vx = b.x - a.x, vy = b.y - a.y, lengthSq = vx * vx + vy * vy || 1;
        const t = Math.max(0, Math.min(1, ((e.point.x - a.x) * vx + (e.point.y - a.y) * vy) / lengthSq));
        const screen = { x: a.x + t * vx, y: a.y + t * vy }, d = dist(screen, e.point);
        if (d <= hitPx - 2 && (!best || d < best.d)) {
          const ll = map.unproject([screen.x, screen.y]);
          best = { kind: "mid", ref: { poly, ring: ringIndex, idx }, at: [ll.lng, ll.lat], d };
        }
        }
      }
    }
    return best;
  };

  /** The polygon under the pointer; a tiny one is still found if its middle is within a few pixels. */
  const hitPolygon = (s: EditorState, e: MapMouseEvent): string | null => {
    const p = pt(e);
    const inside = liveFeatures(s).filter((f) => containsPoint(f.geometry, p));
    if (inside.length) return inside[inside.length - 1].id;                       // the one drawn last is on top
    let best: { id: string; d: number } | null = null;
    for (const f of liveFeatures(s)) {
      const b = bounds(f.geometry);
      const d = dist(px(map, [(b[0] + b[2]) / 2, (b[1] + b[3]) / 2]), e.point);
      if (d <= 14 && (!best || d < best.d)) best = { id: f.id, d };
    }
    return best?.id ?? null;
  };

  let freehand = false;
  let lastPx: { x: number; y: number } | null = null;

  const finishDraft = () => {
    const s = getEditor();
    if (!s) return;
    if (s.tool === "rect") {
      if (s.draft.length < 2) return;
      const g = rectangle(s.draft[0], s.draft[1]);
      dispatch((x) => (g ? addPolygon(x, g, "draw_rectangle") : refuse(x, "Drag out a rectangle with two different corners.")));
      return;
    }
    const g = polygonFromPoints(s.draft);
    dispatch((x) => (g ? addPolygon(x, g, "draw_polygon") : refuse(x, "A shape needs at least three corners.")));
  };

  const onClick = (e: MapMouseEvent) => {
    const s = getEditor();
    if (!s || drag || suppressClick || s.tool === "free") return;
    const additive = (e.originalEvent as MouseEvent).shiftKey || (e.originalEvent as MouseEvent).ctrlKey || (e.originalEvent as MouseEvent).metaKey;
    if (s.tool === "draw") {
      if (s.draft.length >= 3 && dist(px(map, s.draft[0]), e.point) <= hitRadiusAtZoom(map)) { finishDraft(); return; }
      dispatch((x) => addDraftPoint(x, pt(e)));
    } else if (s.tool === "rect") {
      if (s.draft.length === 0) dispatch((x) => addDraftPoint(x, pt(e)));
      else { dispatch((x) => addDraftPoint(x, pt(e))); finishDraft(); }
    } else {
      const corner = hitCorner(s, e);
      if (corner?.kind === "mid") {
        const one = singleSelected(s)!;
        dispatch((x) => setGeometry(x, one.id, insertVertex(one.geometry, corner.ref, corner.at), "add_corner"));
        return;
      }
      if (corner) return;
      const id = hitPolygon(s, e);
      dispatch((x) => select(x, id ? [id] : [], additive));
    }
    draw();
  };

  const onDblClick = (e: MapMouseEvent) => {
    const s = getEditor();
    if (!s) return;
    if (s.tool === "draw") {
      dispatch((x) => ({ ...x, draft: x.draft.slice(0, -1) }));          // the double-click also fired two single clicks
      if ((getEditor()?.draft.length ?? 0) >= 3) finishDraft();
      return;
    }
    const corner = hitCorner(s, e);
    const one = singleSelected(s);
    if (corner?.kind === "vertex" && one) {
      const next = removeVertex(one.geometry, corner.ref);
      dispatch((x) => (next ? setGeometry(x, one.id, next, "remove_corner") : refuse(x, "A shape needs at least three corners.")));
    }
  };

  const onDown = (e: MapMouseEvent) => {
    const s = getEditor();
    if (s?.tool === "free") {                                            // freehand: press, drag around the area, let go
      e.preventDefault();
      map.dragPan.disable();
      freehand = true;
      dispatch((x) => ({ ...setTool(x, "free"), draft: [pt(e)] }));
      lastPx = e.point;
      return;
    }
    if (!s || s.tool !== "select") return;
    const additive = (e.originalEvent as MouseEvent).shiftKey || (e.originalEvent as MouseEvent).ctrlKey || (e.originalEvent as MouseEvent).metaKey;
    const corner = hitCorner(s, e);
    const one = singleSelected(s);
    if (corner?.kind === "vertex" && one) {
      e.preventDefault(); map.dragPan.disable();
      drag = { kind: "vertex", id: one.id, ref: corner.ref, geometry: one.geometry, start: e.point, moved: false };
      return;
    }
    const id = hitPolygon(s, e);
    if (id && !additive) {
      if (!s.selection.includes(id)) dispatch((x) => select(x, [id]));
      const current = getEditor();
      if (current) {
        const starts = new Map(liveFeatures(current).filter((f) => current.selection.includes(f.id)).map((f) => [f.id, f.geometry]));
        if (starts.size) { e.preventDefault(); map.dragPan.disable(); drag = { kind: "shapes", starts, start: pt(e), geometries: new Map(starts), startPx: e.point, moved: false }; return; }
      }
    }
    // Empty map: a plain drag moves the image as usual; Shift (or Ctrl/Cmd) + drag draws a selection box.
    if (!id && additive) { e.preventDefault(); map.dragPan.disable(); box = { start: e.point, end: e.point }; draw(); }
  };

  const onMove = (e: MapMouseEvent) => {
    const s = getEditor();
    if (!s) return;
    cursor = pt(e);
    if (freehand) {
      if (lastPx && dist(lastPx, e.point) >= 6) { lastPx = e.point; dispatch((x) => addDraftPoint(x, pt(e))); }
      return;
    }
    if (box) {
      box = { ...box, end: e.point };
      draw();
    } else if (drag?.kind === "vertex") {
      const vertexDrag = drag;
      drag = { ...vertexDrag, geometry: moveVertex(vertexDrag.geometry, vertexDrag.ref, pt(e)), moved: vertexDrag.moved || dist(vertexDrag.start, e.point) >= 2 };
      draw();
    } else if (drag?.kind === "shapes") {
      const dx = e.lngLat.lng - drag.start[0], dy = e.lngLat.lat - drag.start[1];
      const shapeDrag = drag;
      drag = { ...shapeDrag, geometries: new Map([...shapeDrag.starts].map(([id, geometry]) => [id, translateGeometry(geometry, dx, dy)])), moved: shapeDrag.moved || dist(shapeDrag.startPx, e.point) >= 3 };
      draw();
    } else if (s.tool !== "select" && s.draft.length) draw();
    else if (s.tool === "select") {
      const corner = hitCorner(s, e);
      const nextHover = corner && singleSelected(s) ? { id: singleSelected(s)!.id, kind: corner.kind, ref: corner.ref, at: corner.at } : null;
      const changed = (hovered?.id !== nextHover?.id) || (hovered?.kind !== nextHover?.kind) || (hovered && nextHover && (!sameRef(hovered.ref, nextHover.ref) || dist(px(map, hovered.at), px(map, nextHover.at)) > 1));
      if (changed) { hovered = nextHover; draw(); }
      map.getCanvas().style.cursor = corner ? "grab" : hitPolygon(s, e) ? "move" : "";
    }
  };

  const onUp = () => {
    if (freehand) {
      freehand = false; lastPx = null;
      suppressClick = true;
      setTimeout(() => { suppressClick = false; }, 80);
      map.dragPan.enable();
      const drawn = getEditor()?.draft ?? [];
      const keep = simplifyPx(drawn.map((p) => px(map, p)), 6);          // a hand-drawn line has a point every few pixels: keep the corners
      dispatch((x) => ({ ...x, draft: keep.map((i) => drawn[i]) }));
      finishDraft();
      draw();
      return;
    }
    if (box) {
      const finished = box; box = null;
      const width = Math.abs(finished.end.x - finished.start.x), height = Math.abs(finished.end.y - finished.start.y);
      map.dragPan.enable();
      if (Math.max(width, height) >= 4) {
        const s = getEditor();
        if (s) dispatch((x) => select(x, liveFeatures(s).filter((f) => intersectsBox(f.geometry, finished)).map((f) => f.id)));
        suppressClick = true; setTimeout(() => { suppressClick = false; }, 80);
      }
      draw();
      return;
    }
    if (!drag) return;
    const d = drag;
    drag = null;
    suppressClick = true;
    setTimeout(() => { suppressClick = false; }, 80);
    map.dragPan.enable();
    if (d.kind === "vertex" && d.moved) dispatch((x) => setGeometry(x, d.id, d.geometry, "move_corner"));
    else if (d.kind === "shapes" && d.moved) dispatch((x) => setGeometries(x, d.geometries, "move_shapes"));
    draw();
  };

  const onKey = (ev: KeyboardEvent) => {
    const tag = (ev.target as HTMLElement | null)?.tagName;
    if (tag === "INPUT" || tag === "TEXTAREA" || tag === "SELECT") return;
    const s = getEditor();
    if (!s) return;
    const mod = ev.ctrlKey || ev.metaKey;
    if ((ev.key === "Delete" || ev.key === "Backspace") && s.selection.length) {
      ev.preventDefault();
      if (hovered?.kind === "vertex" && s.selection.length === 1 && hovered.id === s.selection[0]) {
        const feature = singleSelected(s), next = feature ? removeVertex(feature.geometry, hovered.ref) : null;
        if (feature) dispatch((x) => next ? setGeometry(x, feature.id, next, "remove_corner") : refuse(x, "A polygon must keep at least three corners."));
        hovered = null;
      } else {
        if (s.selection.length > 1) {
          // window.confirm() is blocked in SNSF's frame (it answers "no"), so ask inside the app.
          void askConfirm({ title: "Delete the selected annotations?", message: `Delete ${s.selection.length} selected annotations?`, confirmLabel: "Delete" }).then((ok) => { if (ok) dispatch(deleteSelected); });
        } else dispatch(deleteSelected);
      }
    }
    else if (ev.key === "Escape") {
      if (box || drag) { box = null; drag = null; map.dragPan.enable(); draw(); }
      else dispatch((x) => (x.draft.length ? setTool(x, x.tool) : x.tool !== "select" ? setTool(x, "select") : select(x, [])));
    }
    else if (ev.key === "Enter" && (s.tool === "draw" || s.tool === "rect") && s.draft.length >= (s.tool === "rect" ? 2 : 3)) { ev.preventDefault(); finishDraft(); }
    else if (mod && ev.key.toLowerCase() === "z") { ev.preventDefault(); dispatch(ev.shiftKey ? redo : undo); }
    else if (mod && ev.key.toLowerCase() === "y") { ev.preventDefault(); dispatch(redo); }
  };

  const redrawSoon = () => requestAnimationFrame(draw);
  const unsubscribe = subscribeEditor(draw);
  map.on("click", onClick); map.on("dblclick", onDblClick); map.on("mousedown", onDown); map.on("mousemove", onMove); map.on("mouseup", onUp); map.on("styledata", redrawSoon);
  window.addEventListener("keydown", onKey);
  window.addEventListener("mouseup", onUp);
  draw();

  return () => {
    unsubscribe();
    map.off("click", onClick); map.off("dblclick", onDblClick); map.off("mousedown", onDown); map.off("mousemove", onMove); map.off("mouseup", onUp); map.off("styledata", redrawSoon);
    window.removeEventListener("keydown", onKey);
    window.removeEventListener("mouseup", onUp);
    map.dragPan.enable();
    if (wasDoubleZoom) map.doubleClickZoom.enable();
    if (wasBoxZoom) map.boxZoom.enable();
    map.getCanvas().style.cursor = "";
    for (const id of LAYERS) if (map.getLayer(id)) map.removeLayer(id);
    for (const id of Object.values(SRC)) if (map.getSource(id)) map.removeSource(id);
  };
}

