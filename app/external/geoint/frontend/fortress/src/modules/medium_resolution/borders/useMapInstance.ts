import { useEffect, useState, type RefObject } from "react";
import type maplibregl from "maplibre-gl";
import type { MapController } from "@geoint/map";

/** The shell's MapLibre map once it exists (and again if the shell rebuilds it). */
export function useMapInstance(ref: RefObject<MapController | null>): maplibregl.Map | null {
  const [map, setMap] = useState<maplibregl.Map | null>(null);
  useEffect(() => {
    let timer = 0;
    const poll = () => {
      const current = ref.current?.getMap() ?? null;
      setMap((previous) => (previous === current ? previous : current));
      timer = window.setTimeout(poll, current ? 2000 : 250);
    };
    poll();
    return () => window.clearTimeout(timer);
  }, [ref]);
  return map;
}

export function targetsBounds(targets: GeoJSON.FeatureCollection<GeoJSON.Polygon>): [[number, number], [number, number]] | null {
  let w = 180, s = 90, e = -180, n = -90;
  for (const f of targets.features) for (const [x, y] of f.geometry.coordinates[0]) { w = Math.min(w, x); e = Math.max(e, x); s = Math.min(s, y); n = Math.max(n, y); }
  return w > e ? null : [[w, s], [e, n]];
}
