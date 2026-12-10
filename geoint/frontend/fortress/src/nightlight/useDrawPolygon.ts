/** Draw one polygon on the map: click the corners, double-click (or Enter) to finish, Esc to cancel. A live outline shows while drawing. */
import { useCallback, useEffect, useRef, useState } from "react";
import type maplibregl from "maplibre-gl";

const SRC = "nightlight-draw", FILL = "nightlight-draw-fill", LINE = "nightlight-draw-line", PTS = "nightlight-draw-pts";
type Pt = [number, number];

function clear(map: maplibregl.Map): void {
  try { for (const id of [PTS, LINE, FILL]) if (map.getLayer(id)) map.removeLayer(id); if (map.getSource(SRC)) map.removeSource(SRC); } catch { /* the map was rebuilt */ }
}

function draw(map: maplibregl.Map, pts: Pt[], cursor: Pt | null): void {
  const ring = cursor ? [...pts, cursor] : pts;
  const data: GeoJSON.FeatureCollection = { type: "FeatureCollection", features: [
    ...(ring.length >= 3 ? [{ type: "Feature" as const, properties: {}, geometry: { type: "Polygon" as const, coordinates: [[...ring, ring[0]]] } }] : []),
    ...(ring.length >= 2 ? [{ type: "Feature" as const, properties: {}, geometry: { type: "LineString" as const, coordinates: ring } }] : []),
    ...pts.map((p) => ({ type: "Feature" as const, properties: {}, geometry: { type: "Point" as const, coordinates: p } }))] };
  const src = map.getSource(SRC) as maplibregl.GeoJSONSource | undefined;
  if (src) { src.setData(data); return; }
  map.addSource(SRC, { type: "geojson", data });
  map.addLayer({ id: FILL, type: "fill", source: SRC, filter: ["==", ["geometry-type"], "Polygon"], paint: { "fill-color": "#f59e0b", "fill-opacity": 0.18 } });
  map.addLayer({ id: LINE, type: "line", source: SRC, filter: ["==", ["geometry-type"], "LineString"], paint: { "line-color": "#f59e0b", "line-width": 2, "line-dasharray": [2, 1] } });
  map.addLayer({ id: PTS, type: "circle", source: SRC, filter: ["==", ["geometry-type"], "Point"], paint: { "circle-radius": 4, "circle-color": "#f59e0b", "circle-stroke-color": "#000", "circle-stroke-width": 1 } });
}

export function useDrawPolygon(map: maplibregl.Map | null, onDone: (polygon: GeoJSON.Polygon) => void) {
  const [drawing, setDrawing] = useState(false);
  const pts = useRef<Pt[]>([]);
  const done = useRef(onDone);
  done.current = onDone;
  const stop = useCallback(() => { setDrawing(false); pts.current = []; if (map) { clear(map); map.getCanvas().style.cursor = ""; map.doubleClickZoom.enable(); } }, [map]);
  const start = useCallback(() => { pts.current = []; setDrawing(true); }, []);

  useEffect(() => {
    if (!map || !drawing) return;
    map.getCanvas().style.cursor = "crosshair";
    map.doubleClickZoom.disable();
    const click = (e: maplibregl.MapMouseEvent) => { pts.current = [...pts.current, [e.lngLat.lng, e.lngLat.lat]]; draw(map, pts.current, null); };
    const move = (e: maplibregl.MapMouseEvent) => { if (pts.current.length) draw(map, pts.current, [e.lngLat.lng, e.lngLat.lat]); };
    const finish = () => {
      // the two clicks of a double click each added a corner: drop the duplicate
      const p = pts.current.filter((q, i, a) => i === 0 || q[0] !== a[i - 1][0] || q[1] !== a[i - 1][1]);
      if (p.length >= 3) { const polygon: GeoJSON.Polygon = { type: "Polygon", coordinates: [[...p, p[0]]] }; stop(); done.current(polygon); }
    };
    const key = (e: KeyboardEvent) => { if (e.key === "Escape") stop(); if (e.key === "Enter") finish(); };
    map.on("click", click); map.on("mousemove", move); map.on("dblclick", finish);
    window.addEventListener("keydown", key);
    return () => { map.off("click", click); map.off("mousemove", move); map.off("dblclick", finish); window.removeEventListener("keydown", key); };
  }, [map, drawing, stop]);
  useEffect(() => () => { if (map) clear(map); }, [map]);
  return { drawing, start, cancel: stop };
}
