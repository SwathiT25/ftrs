import { useEffect, useRef } from "react";
import maplibregl from "maplibre-gl";
import "maplibre-gl/dist/maplibre-gl.css";
import { draftCollection, shapesCollection, type DrawnShape, type Pt } from "./areas";

const ESRI: maplibregl.StyleSpecification = {
  version: 8,
  sources: { base: { type: "raster", tiles: ["https://server.arcgisonline.com/ArcGIS/rest/services/World_Imagery/MapServer/tile/{z}/{y}/{x}"], tileSize: 256, maxzoom: 19, attribution: "Imagery © Esri" } },
  layers: [{ id: "base", type: "raster", source: "base" }],
};
const TONES = ["match", ["get", "tone"], "good", "#16a34a", "bad", "#dc2626", "chosen", "#2563eb", "#f59e0b"] as maplibregl.ExpressionSpecification;
const EMPTY: GeoJSON.FeatureCollection = { type: "FeatureCollection", features: [] };

export interface MapMarker { id: string; at: Pt; label: string; tone?: "normal" | "waiting" | "bad" }
const MARKER_COLOURS: Record<string, string> = { normal: "#2563eb", waiting: "#f59e0b", bad: "#dc2626" };

/** A small satellite map for drawing an area and for showing outlines (uploaded shapes, places). The map is the cockpit's usual MapLibre with the Esri imagery:
 *  no extra map library. Clicking calls `onPick` only while `drawing`. */
export function AreaMap({ shapes, draft, drawing = false, onPick, fit, markers, className = "h-72 sm:h-96" }: {
  shapes: DrawnShape[];
  /** Numbered dots (the Georeferencer's matched points). */
  markers?: MapMarker[];
  draft?: { points: Pt[]; finished: boolean } | null;
  drawing?: boolean;
  onPick?: (point: Pt) => void;
  /** Fly to this box whenever `key` changes. */
  fit?: { box: [number, number, number, number] | null; key: number };
  className?: string;
}) {
  const container = useRef<HTMLDivElement>(null);
  const mapRef = useRef<maplibregl.Map | null>(null);
  const ready = useRef(false);
  const pick = useRef(onPick);
  const latest = useRef({ shapes, draft, drawing });
  const drawn = useRef<Map<string, maplibregl.Marker>>(new Map());
  pick.current = onPick;
  latest.current = { shapes, draft, drawing };

  const paint = () => {
    const map = mapRef.current;
    if (!map || !ready.current) return;
    (map.getSource("shapes") as maplibregl.GeoJSONSource | undefined)?.setData(shapesCollection(latest.current.shapes));
    const d = latest.current.draft;
    (map.getSource("draft") as maplibregl.GeoJSONSource | undefined)?.setData(d ? draftCollection(d.points, d.finished) : EMPTY);
    map.getCanvas().style.cursor = latest.current.drawing ? "crosshair" : "";
    if (latest.current.drawing) map.doubleClickZoom.disable(); else map.doubleClickZoom.enable();
  };

  useEffect(() => {
    if (!container.current) return;
    const map = new maplibregl.Map({ container: container.current, style: ESRI, center: [80, 25], zoom: 3.5, minZoom: 1.5, attributionControl: { compact: true } });
    mapRef.current = map;
    map.addControl(new maplibregl.NavigationControl({ showCompass: false }), "top-right");
    map.addControl(new maplibregl.ScaleControl({ unit: "metric" }), "bottom-right");
    map.on("load", () => {
      map.addSource("shapes", { type: "geojson", data: EMPTY });
      map.addSource("draft", { type: "geojson", data: EMPTY });
      map.addLayer({ id: "shapes-fill", type: "fill", source: "shapes", paint: { "fill-color": TONES, "fill-opacity": 0.2 } });
      map.addLayer({ id: "shapes-line", type: "line", source: "shapes", paint: { "line-color": TONES, "line-width": 2.5 } });
      map.addLayer({ id: "draft-fill", type: "fill", source: "draft", filter: ["==", ["get", "kind"], "fill"], paint: { "fill-color": "#2563eb", "fill-opacity": 0.25 } });
      map.addLayer({ id: "draft-line", type: "line", source: "draft", filter: ["==", ["get", "kind"], "line"], paint: { "line-color": "#2563eb", "line-width": 2.5 } });
      map.addLayer({ id: "draft-corner", type: "circle", source: "draft", filter: ["==", ["get", "kind"], "corner"], paint: { "circle-radius": 5, "circle-color": "#ffffff", "circle-stroke-color": "#2563eb", "circle-stroke-width": 2 } });
      ready.current = true;
      paint();
    });
    map.on("click", (e) => { if (latest.current.drawing) pick.current?.([e.lngLat.lng, e.lngLat.lat]); });
    const observer = typeof ResizeObserver !== "undefined" ? new ResizeObserver(() => map.resize()) : null;
    observer?.observe(container.current);
    const later = window.setTimeout(() => map.resize(), 250);          // the dialog animates open: measure again once it has settled
    return () => { window.clearTimeout(later); observer?.disconnect(); ready.current = false; drawn.current.clear(); map.remove(); mapRef.current = null; };
  }, []);

  useEffect(paint, [shapes, draft, drawing]);                           // eslint-disable-line react-hooks/exhaustive-deps

  // numbered dots are DOM markers (they need no map fonts); they are rebuilt whenever the list changes
  useEffect(() => {
    const map = mapRef.current;
    if (!map) return;
    for (const m of drawn.current.values()) m.remove();
    drawn.current.clear();
    for (const m of markers ?? []) {
      const el = document.createElement("div");
      el.textContent = m.label;
      el.setAttribute("aria-label", `Point ${m.label}`);
      el.style.cssText = `width:22px;height:22px;border-radius:9999px;background:${MARKER_COLOURS[m.tone ?? "normal"]};color:#fff;font:600 12px/22px system-ui,sans-serif;text-align:center;border:2px solid #fff;box-shadow:0 1px 3px rgba(0,0,0,.5);pointer-events:none`;
      drawn.current.set(m.id, new maplibregl.Marker({ element: el }).setLngLat(m.at).addTo(map));
    }
  }, [markers]);

  useEffect(() => {
    const map = mapRef.current;
    if (!map || !fit?.box) return;
    const [w, s, e, n] = fit.box;
    map.fitBounds([[w, s], [e, n]], { padding: 40, maxZoom: 16, duration: 600 });
  }, [fit?.key]);                                                       // eslint-disable-line react-hooks/exhaustive-deps

  return <div ref={container} className={`${className} w-full overflow-hidden rounded-md border bg-muted`} role="application" aria-label={drawing ? "Map: click to add the corners of the area" : "Map of the areas"} data-testid="area-map" />;
}
