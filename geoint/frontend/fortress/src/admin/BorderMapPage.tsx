import { useEffect, useRef, useState } from "react";
import maplibregl from "maplibre-gl";
import "maplibre-gl/dist/maplibre-gl.css";
import { getOsmLiveServerTileUrl } from "@geoint/core";
import { ArrowLeft, PanelLeftClose, PanelLeftOpen } from "lucide-react";
import { Button } from "@geoint/ui";
import { goBack } from "@app/admin/plain";
import { BorderExplorer, type CorridorSettings } from "../borders/BorderExplorer";
import { NewOperationDialog } from "../borders/NewOperationDialog";

/** Only two map sources are used anywhere in Fortress: Esri imagery and the deployment's own OSM server. */
type Base = "satellite" | "osm";
const ESRI: maplibregl.StyleSpecification = {
  version: 8,
  sources: { base: { type: "raster", tiles: ["https://server.arcgisonline.com/ArcGIS/rest/services/World_Imagery/MapServer/tile/{z}/{y}/{x}"], tileSize: 256, maxzoom: 19, attribution: "Imagery © Esri" } },
  layers: [{ id: "base", type: "raster", source: "base" }],
};
/** The deployment's OSM server as PNG tiles (light or dark theme), or `undefined` when none is configured. */
const osmStyle = (): maplibregl.StyleSpecification | undefined => {
  const tiles = getOsmLiveServerTileUrl(document.documentElement.classList.contains("dark") ? "dark" : "light");
  return tiles ? { version: 8, sources: { base: { type: "raster", tiles: [tiles], tileSize: 256, maxzoom: 19, attribution: "© OpenStreetMap contributors" } }, layers: [{ id: "base", type: "raster", source: "base" }] } : undefined;
};

/** The border corridor explorer under Places; operation management stays in Scans & data. */
export default function BorderMapPage() {
  const container = useRef<HTMLDivElement>(null);
  const [map, setMap] = useState<maplibregl.Map | null>(null);
  // The operational map starts on the readable OSM map. Satellite remains an
  // explicit comparison layer so borders are visible before imagery is chosen.
  const [base, setBase] = useState<Base>("osm");
  const [creating, setCreating] = useState<CorridorSettings | null>(null);
  const [open, setOpen] = useState(true);
  const hasOsm = Boolean(osmStyle());

  useEffect(() => {
    if (!container.current) return;
    const m = new maplibregl.Map({ container: container.current, style: ESRI, center: [80, 27], zoom: 4, minZoom: 2, attributionControl: { compact: true } });
    m.addControl(new maplibregl.NavigationControl({ showCompass: false }), "top-right");
    m.addControl(new maplibregl.ScaleControl({ unit: "metric" }), "bottom-right");
    m.once("load", () => setMap(m));
    return () => { setMap(null); m.remove(); };
  }, []);
  useEffect(() => {      // our layers come back on the style.load the hook listens to
    if (!map) return;
    const style = base === "osm" ? osmStyle() ?? ESRI : ESRI;
    map.setStyle(style);
  }, [map, base]);
  useEffect(() => { map?.resize(); }, [map, open]);

  return (
    <div className="absolute inset-0">
      <div className="absolute inset-0"><div ref={container} className="h-full w-full" aria-label="Map of the border corridors" /></div>

      <div className="absolute left-3 top-3 z-10 flex gap-1 rounded-md border bg-card/95 p-1 shadow">
        <Button size="sm" variant="ghost" className="h-7 gap-1 px-2 text-xs" onClick={() => goBack("#/locations")} aria-label="Back to Places"><ArrowLeft className="h-4 w-4" aria-hidden="true" />Back</Button>
        <Button size="icon" variant="ghost" className="h-7 w-7" onClick={() => setOpen(!open)} aria-label={open ? "Hide the panel" : "Show the panel"} aria-expanded={open}>
          {open ? <PanelLeftClose className="h-4 w-4" /> : <PanelLeftOpen className="h-4 w-4" />}
        </Button>
        {(["osm", "satellite"] as Base[]).filter((b) => b === "satellite" || hasOsm).map((b) => (
          <button key={b} type="button" aria-pressed={base === b} onClick={() => setBase(b)} className={`rounded px-2 py-1 text-xs ${base === b ? "bg-primary text-primary-foreground" : "hover:bg-accent"}`}>{b === "satellite" ? "Satellite" : "OSM map"}</button>
        ))}
      </div>

      {open && (
        <aside className="absolute bottom-3 left-3 top-14 z-10 flex w-[min(24rem,calc(100%-1.5rem))] flex-col overflow-y-auto rounded-lg border bg-card/95 p-3 shadow-lg backdrop-blur" aria-label="Border corridor explorer">
          <BorderExplorer map={map} targets={null} onCreate={setCreating} />
        </aside>
      )}
      {creating && <NewOperationDialog
        initial={creating}
        getMapBounds={() => { const b = map?.getBounds(); return b ? [b.getWest(), b.getSouth(), b.getEast(), b.getNorth()] : null; }}
        onClose={() => setCreating(null)}
        onCreated={() => { setCreating(null); window.location.hash = "#/operations"; }}
      />}
    </div>
  );
}
