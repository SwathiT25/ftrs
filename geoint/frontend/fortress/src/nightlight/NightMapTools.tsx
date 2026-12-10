/**
 * What sits on the map itself in the night-light workspace: the switch for the sea zones and the offshore platforms (above the attribution, off by default), the pop-up when you click a dot
 * (a platform, a sea zone, a light at sea, a new or lost light, a region), and the outline of the region you clicked. Nothing here is a Layers-list layer except what the switch adds.
 */
import { useEffect, useMemo, useRef } from "react";
import { Loader2 } from "lucide-react";
import { useAppStore } from "@geoint/core";
import { createDateScrubberDock, type DateScrubber } from "@geoint/plugins";
import maplibregl from "maplibre-gl";
import type { MapController } from "@geoint/map";
import { useActiveWorkspace } from "@app/modules/workspace";
import { useMapInstance } from "../borders/useMapInstance";
import { bindMapController, setReference, useReferenceOn } from "./layers";
import { useHighlight } from "./highlight";
import { POPUP_CSS, popupHtml } from "./popups";
import { setNightDate, setPassFolder, useNightState } from "./night-state";
import { dayText, satLabel, timeline } from "./logic";

/** A night as a local-midnight date, so the dock never shows the day before in a time zone west of UTC. */
const asDate = (iso: string): Date => { const [y, m, d] = iso.split("-").map(Number); return new Date(y, m - 1, d); };

const HL = "nightlight-hl", HL_FILL = "nightlight-hl-fill", HL_LINE = "nightlight-hl-line";

function injectCss(): void {
  if (document.getElementById("nightlight-map-css")) return;
  const st = document.createElement("style");
  st.id = "nightlight-map-css"; st.textContent = POPUP_CSS;
  document.head.appendChild(st);
}

class SwitchControl implements maplibregl.IControl {
  private el: HTMLDivElement | null = null;
  private buttons: Record<string, HTMLButtonElement> = {};
  private state = new Set<string>();
  onToggle: (key: "boundary" | "eez" | "rigs", on: boolean) => void = () => undefined;
  onAdd(): HTMLElement {
    const el = document.createElement("div");
    el.className = "maplibregl-ctrl nl-switch";
    el.setAttribute("role", "group");
    el.setAttribute("aria-label", "Night-light map layers");
    for (const [key, label] of [["boundary", "Border shapefile"], ["eez", "Sea zones"], ["rigs", "Offshore platforms"]] as const) {
      const b = document.createElement("button");
      b.type = "button";
      b.setAttribute("aria-pressed", "false");
      b.append(document.createElement("i"), document.createTextNode(label));
      b.addEventListener("click", () => this.onToggle(key, !this.state.has(key)));
      this.buttons[key] = b;
      el.appendChild(b);
    }
    this.el = el;
    return el;
  }
  onRemove(): void { this.el?.remove(); this.el = null; }
  sync(on: Set<string>): void { this.state = new Set(on); for (const [k, b] of Object.entries(this.buttons)) b.setAttribute("aria-pressed", String(on.has(k))); }
}

export function NightMapTools({ mapControllerRef }: { mapControllerRef: React.RefObject<MapController | null> }) {
  const ws = useActiveWorkspace();
  const active = ws.id === "nightlight";
  const map = useMapInstance(mapControllerRef);
  const on = useReferenceOn();
  const boundaryOn = useAppStore((s) => s.indiaBoundaryVisible);
  const setBoundaryOn = useAppStore((s) => s.setIndiaBoundaryVisible);
  const hl = useHighlight();
  const control = useRef<SwitchControl | null>(null);
  useEffect(() => { if (map && active) bindMapController(mapControllerRef); return () => bindMapController(null); }, [map, active, mapControllerRef]);
  const n = useNightState();
  const nights = useMemo(() => timeline(n.days), [n.days]);
  const nightsRef = useRef(nights);
  nightsRef.current = nights;
  const dock = useRef<DateScrubber | null>(null);

  // the time slider under the map: the same control the satellite Mosaic Timeline uses. It belongs to the workspace, not to a panel, so it stays when Layers or any other panel is opened.
  useEffect(() => {
    if (!map || !active) return;                                                             // not before the map exists: a control added to no map would never show
    dock.current = createDateScrubberDock(
      { addMapControl: (c, p) => mapControllerRef.current?.addControl(c as never, p as never) ?? false, removeMapControl: (c) => mapControllerRef.current?.removeControl(c as never) },
      { dateFormat: "DD-MM-YY", onChange: (i) => { const d = nightsRef.current[i]; if (d) setNightDate(d.date); } });
    return () => { dock.current?.dispose(); dock.current = null; };
  }, [mapControllerRef, map, active]);
  useEffect(() => {
    if (!map || !active || !dock.current || !nights.length) return;
    dock.current.setDates(nights.map((d) => asDate(d.date)), { index: Math.max(0, nights.findIndex((d) => d.date === n.date)) });
  }, [nights, active, map]);                                                                      // eslint-disable-line react-hooks/exhaustive-deps
  useEffect(() => {                                                                          // a night picked from a list, an alert link or another panel moves the dock too
    const i = nights.findIndex((d) => d.date === n.date);
    if (active && i >= 0) dock.current?.goToIndex(i);
  }, [n.date, nights, active]);

  // the switch above the attribution
  useEffect(() => {
    if (!map || !active) return;
    injectCss();
    const c = new SwitchControl();
    c.onToggle = (key, v) => {
      if (key === "boundary") { setBoundaryOn(v); return; }
      void setReference(key, v);
    };
    control.current = c;
    map.addControl(c, "bottom-left");
    return () => { try { map.removeControl(c); } catch { /* the map was rebuilt */ } control.current = null; };
  }, [map, active, setBoundaryOn]);
  useEffect(() => {
    const merged = new Set<string>(on);
    if (boundaryOn) merged.add("boundary");
    control.current?.sync(merged);
  }, [on, boundaryOn, map, active]);

  // a click on a dot says what it is
  useEffect(() => {
    if (!map || !active) return;
    let popup: maplibregl.Popup | null = null;
    const click = (e: maplibregl.MapMouseEvent): void => {
      const pad = 6;
      const hits = map.queryRenderedFeatures([[e.point.x - pad, e.point.y - pad], [e.point.x + pad, e.point.y + pad]]);
      for (const f of hits) {
        const html = popupHtml(f.properties as Record<string, unknown>);
        if (!html) continue;
        popup?.remove();
        popup = new maplibregl.Popup({ closeButton: true, className: "nl-popup", maxWidth: "320px" }).setLngLat(e.lngLat).setHTML(html).addTo(map);
        return;
      }
    };
    const move = (e: maplibregl.MapMouseEvent): void => {
      const hits = map.queryRenderedFeatures([[e.point.x - 4, e.point.y - 4], [e.point.x + 4, e.point.y + 4]]);
      map.getCanvas().style.cursor = hits.some((f) => popupHtml(f.properties as Record<string, unknown>)) ? "pointer" : "";
    };
    map.on("click", click); map.on("mousemove", move);
    return () => { map.off("click", click); map.off("mousemove", move); popup?.remove(); };
  }, [map, active]);

  // the outline of the clicked region
  useEffect(() => {
    if (!map) return;
    const clear = () => { try { for (const id of [HL_LINE, HL_FILL]) if (map.getLayer(id)) map.removeLayer(id); if (map.getSource(HL)) map.removeSource(HL); } catch { /* rebuilt */ } };
    if (!active || !hl) { clear(); return; }
    const data: GeoJSON.Feature = { type: "Feature", properties: {}, geometry: hl };
    const src = map.getSource(HL) as maplibregl.GeoJSONSource | undefined;
    if (src) { src.setData(data); return; }
    map.addSource(HL, { type: "geojson", data });
    map.addLayer({ id: HL_FILL, type: "fill", source: HL, paint: { "fill-color": "#38bdf8", "fill-opacity": 0.12 } });
    map.addLayer({ id: HL_LINE, type: "line", source: HL, paint: { "line-color": "#38bdf8", "line-width": 2 } });
    return clear;
  }, [map, active, hl]);
  useEffect(() => () => { const m = map; if (m) { try { for (const id of [HL_LINE, HL_FILL]) if (m.getLayer(id)) m.removeLayer(id); if (m.getSource(HL)) m.removeSource(HL); } catch { /* rebuilt */ } } }, [map]);
  if (!active) return null;
  const curDay = n.days.find((d) => d.date === n.date);
  const satPass = n.satellite ? curDay?.passes?.find((p) => p.satellite === n.satellite) : undefined;
  const noLight = Boolean(curDay && (curDay.state === "no_light" || (n.satellite && (!satPass || satPass.valid_cells <= 0))));
  const orbitalPasses = curDay?.orbital_passes ?? [];
  if (!n.loadingLayer && !noLight && orbitalPasses.length === 0) return null;
  return (
    <>
      {(n.loadingLayer || noLight) && (
        <div className="pointer-events-none fixed left-1/2 top-14 z-20 flex -translate-x-1/2 flex-col items-center gap-1.5">
          {n.loadingLayer && (
            <div className="flex items-center gap-2 rounded-full border border-border/80 bg-background/90 px-3 py-1 text-xs font-medium text-foreground shadow-lg backdrop-blur-sm">
              <Loader2 className="h-3.5 w-3.5 animate-spin text-amber-400" aria-hidden="true" />
              <span>{n.loadingLayer}</span>
            </div>
          )}
          {noLight && curDay && (
            <div className="rounded-full border border-amber-500/40 bg-background/90 px-3.5 py-1 text-xs font-medium text-amber-200 shadow-lg backdrop-blur-sm">
              No accepted light for {dayText(curDay.date)}{n.satellite ? ` (${n.satellite.toUpperCase()})` : ""} — cloud, moon, or viewing angle removed all cells
            </div>
          )}
        </div>
      )}
      {orbitalPasses.length > 0 && curDay && (
        <div className="fixed bottom-16 left-1/2 z-20 flex max-w-[90vw] -translate-x-1/2 flex-wrap items-center justify-center gap-1 rounded-full border border-border/80 bg-background/90 px-2.5 py-1 text-[11px] shadow-lg backdrop-blur-sm" role="group" aria-label="Orbital passes for selected night">
          <button
            type="button"
            onClick={() => setPassFolder("")}
            className={`rounded-full px-2 py-0.5 font-medium transition-colors ${!n.passFolder ? "bg-sky-500 text-white" : "text-muted-foreground hover:bg-accent hover:text-foreground"}`}
          >
            All passes ({orbitalPasses.length})
          </button>
          {orbitalPasses.map((op) => (
            <button
              key={op.folder}
              type="button"
              onClick={() => setPassFolder(op.folder)}
              title={`${satLabel(op.satellite)} · ${op.ist_time}`}
              className={`rounded-full px-2 py-0.5 tabular-nums transition-colors ${n.passFolder === op.folder ? "bg-amber-500 text-slate-950 font-semibold" : "text-muted-foreground hover:bg-accent hover:text-foreground"}`}
            >
              {satLabel(op.satellite).replace("NOAA-", "N")} · {op.ist_time}
            </button>
          ))}
        </div>
      )}
    </>
  );
}
