import type maplibregl from "maplibre-gl";
import type { PolygonGeometry } from "./areas";
import { boxPolygon, fitBounds, flashSchedule, validBox, type Box } from "./maptools";

let counter = 0;

/** Make the outline of a new area or picture blink on the map (a temporary source and layer, always removed). Returns a function that stops it at once. */
export function flashOutline(map: maplibregl.Map, geometry: PolygonGeometry): () => void {
  const id = `monitoring-flash-${++counter}`;
  const timers: number[] = [];
  const remove = () => {
    try {
      if (map.getLayer(`${id}-line`)) map.removeLayer(`${id}-line`);
      if (map.getSource(id)) map.removeSource(id);
    } catch { /* the map was rebuilt or removed: nothing left to clean */ }
  };
  try {
    map.addSource(id, { type: "geojson", data: { type: "Feature", properties: {}, geometry } });
    map.addLayer({ id: `${id}-line`, type: "line", source: id, paint: { "line-color": "#facc15", "line-width": 4, "line-opacity": 1 } });
  } catch { return () => undefined; }
  for (const step of flashSchedule()) {
    timers.push(window.setTimeout(() => {
      if (step.opacity === 0) { remove(); return; }
      try { if (map.getLayer(`${id}-line`)) map.setPaintProperty(`${id}-line`, "line-opacity", step.opacity); } catch { /* map gone */ }
    }, step.at));
  }
  return () => { timers.forEach((t) => window.clearTimeout(t)); remove(); };
}

/** Fly the main map to a saved area or an uploaded picture's footprint and blink its outline once the move has settled. */
export function focusOn(map: maplibregl.Map | null | undefined, box: Box | null, outline?: PolygonGeometry): boolean {
  const fit = fitBounds(box);
  const valid = validBox(box);
  if (!map || !fit || !valid) return false;
  map.fitBounds(fit, { padding: 60, maxZoom: 17, duration: 900 });
  window.setTimeout(() => flashOutline(map, outline ?? boxPolygon(valid)), 800);
  return true;
}
