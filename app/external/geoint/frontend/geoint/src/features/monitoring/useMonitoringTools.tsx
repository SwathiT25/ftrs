import type { MapController } from "@geoint/map";
import { lazy, Suspense, useCallback, useEffect, useState, type ReactNode, type RefObject } from "react";
import { fetchPlaces, type MonitoredPlace } from "./api";
import { focusOn } from "./mapFocus";
import { unionBox } from "./maptools";

// Loaded only when a tool is used, so the shell's own bundle stays small.
const MapAreaDrawing = lazy(() => import("./MapAreaDrawing"));
const AddAreaDialog = lazy(() => import("./AddAreaDialog").then((m) => ({ default: m.AddAreaDialog })));
const ProcessingHistoryWindow = lazy(() => import("./ProcessingHistoryWindow"));
const CompareNoPositionPanel = lazy(() => import("./CompareNoPositionPanel").then((m) => ({ default: m.CompareNoPositionPanel })));

/** The change-detection tools the Processing menu opens (measuring has its own panel and is not here). */
export type DialogTool = "cd-polygon" | "cd-geojson" | "cd-pictures" | "cd-history";

/** The state and the dialogs of the change-detection tools: draw a polygon on the main map, upload GeoJSON/KML/Shapefile, upload past and present pictures. One set of dialogs, opened by name
 *  from the shell's Processing menu. */
export function useMonitoringTools(mapControllerRef: RefObject<MapController | null>, mapReadyGeneration: number): { openTool: (tool: DialogTool) => void; dialogs: ReactNode; ready: boolean } {
  const [open, setOpen] = useState<DialogTool | null>(null);
  const [places, setPlaces] = useState<MonitoredPlace[]>([]);
  const map = () => mapControllerRef.current?.getMap() ?? null;
  const loadPlaces = useCallback(() => { void fetchPlaces().then(setPlaces).catch(() => undefined); }, []);
  // a rebuilt map has none of the temporary drawing layers: the drawing ends (and cleans up) when the map is rebuilt
  useEffect(() => { setOpen((o) => (o === "cd-polygon" ? null : o)); }, [mapReadyGeneration]);

  const openTool = useCallback((tool: DialogTool) => {
    // opened after a menu has closed, so the menu's focus handling does not fight a dialog's
    window.setTimeout(() => {
      if (tool !== "cd-polygon") loadPlaces();
      setOpen(tool);
    }, 0);
  }, [loadPlaces]);

  const dialogs = (
    <Suspense fallback={null}>
      {open === "cd-polygon" && map() && (
        <MapAreaDrawing key={mapReadyGeneration} map={map()!} mode="change" onClose={() => setOpen(null)} onSaved={loadPlaces} onOpenFile={() => { loadPlaces(); setOpen("cd-geojson"); }} />
      )}
      {open === "cd-geojson" && (
        <AddAreaDialog places={places} mode="change" onClose={() => setOpen(null)} onSaved={loadPlaces} onCreated={(boxes) => focusOn(map(), unionBox(boxes))} />
      )}
      {open === "cd-history" && <ProcessingHistoryWindow onClose={() => setOpen(null)} onLocated={(box) => focusOn(map(), box)} />}
      {open === "cd-pictures" && <CompareNoPositionPanel onClose={() => setOpen(null)} onLocated={(box) => focusOn(map(), box)} />}
    </Suspense>
  );
  return { openTool, dialogs, ready: mapReadyGeneration > 0 && Boolean(mapControllerRef.current?.getMap()) };
}
