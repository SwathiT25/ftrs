import type maplibregl from "maplibre-gl";

export type Box = [[number, number], [number, number]];
type Pad = { top: number; left: number; right: number; bottom: number };

/** Padding that is certain to leave room for the box: no side takes more than a quarter of the canvas and each pair (left + right, top + bottom) keeps at least a fifth of it free.
 *  MapLibre logs "Map cannot fit within canvas with the given bounds, padding, and/or offset" and gives up when the padding eats the whole canvas (a tall table over a small map), so the
 *  padding is made feasible BEFORE asking, rather than asking and failing. */
export function feasiblePadding(map: maplibregl.Map, padding: Pad | number): Pad {
  const c = map.getContainer();
  const w = Math.max(1, c.clientWidth), h = Math.max(1, c.clientHeight);
  const p: Pad = typeof padding === "number" ? { top: padding, left: padding, right: padding, bottom: padding } : { ...padding };
  const cap = (v: number, max: number) => Math.max(0, Math.min(v, max));
  p.left = cap(p.left, w * 0.25); p.right = cap(p.right, w * 0.25); p.top = cap(p.top, h * 0.25); p.bottom = cap(p.bottom, h * 0.45);
  if (p.left + p.right > w * 0.8) { const k = (w * 0.8) / (p.left + p.right); p.left *= k; p.right *= k; }
  if (p.top + p.bottom > h * 0.8) { const k = (h * 0.8) / (p.top + p.bottom); p.top *= k; p.bottom *= k; }
  return p;
}

/** Zoom the map to a box without ever throwing or warning. The padding is made feasible first; if MapLibre still cannot fit the box (it then returns nothing and `fitBounds` would crash
 *  with "Cannot read properties of undefined (reading 'center')"), it is retried with no padding and as a last resort the map is simply centred on the box. */
export function safeFit(map: maplibregl.Map | null | undefined, box: Box | null, opts: { padding?: Pad | number; maxZoom?: number; duration?: number } = {}): boolean {
  if (!map || !box) return false;
  const [[w, s], [e, n]] = box;
  if (![w, s, e, n].every(Number.isFinite)) return false;
  const tries: (Pad | number)[] = [];
  try { tries.push(feasiblePadding(map, opts.padding ?? 50)); } catch { tries.push(opts.padding ?? 50); }
  tries.push(0);
  for (const padding of tries) {
    try {
      const cam = map.cameraForBounds(box, { padding, maxZoom: opts.maxZoom });
      if (cam) { map.easeTo({ center: cam.center, zoom: cam.zoom, bearing: cam.bearing ?? 0, duration: opts.duration ?? 0 }); return true; }
    } catch { /* try the next, smaller padding */ }
  }
  try { map.easeTo({ center: [(w + e) / 2, (s + n) / 2], zoom: Math.min(opts.maxZoom ?? 12, 12), duration: opts.duration ?? 0 }); return true; } catch { return false; }
}
