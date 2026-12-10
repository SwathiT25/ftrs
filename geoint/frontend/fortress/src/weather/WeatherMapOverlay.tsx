import { useEffect, useMemo, useRef, useState, type RefObject } from "react";
import type { MapController } from "@geoint/map";
import maplibregl from "maplibre-gl";
import { CloudRain, Pause, Play, RotateCcw, SkipBack, SkipForward, X } from "lucide-react";
import { useCan } from "@app/access/SessionContext";
import { useMapInstance } from "../borders/useMapInstance";
import {
  formatRoundHourLabel,
  legendGradientFromStops,
  setWeatherLayer,
  setWeatherTime,
  useWeatherOverlay,
  weatherLayerMeta,
  weatherTileUrl,
} from "./weatherState";
import { WindParticleOverlay } from "./WindParticles";

const WEATHER_POPUP_CSS = `.fortress-weather-pop .maplibregl-popup-content{background:#0b1220;color:#e5e7eb;border:1px solid #1e3a5f;border-radius:8px;padding:10px 12px;font:12px/1.4 system-ui,sans-serif;box-shadow:0 8px 24px rgba(0,0,0,.55)}
.fortress-weather-pop .maplibregl-popup-close-button{color:#94a3b8;font-size:16px;padding:2px 6px;right:2px;top:2px}.fortress-weather-pop .maplibregl-popup-close-button:hover{color:#f8fafc;background:transparent}
.fortress-weather-pop.maplibregl-popup-anchor-top .maplibregl-popup-tip{border-bottom-color:#0b1220}.fortress-weather-pop.maplibregl-popup-anchor-bottom .maplibregl-popup-tip{border-top-color:#0b1220}`;

const SRC_A = "fortress-weather-a";
const SRC_B = "fortress-weather-b";
const LYR_A = "fortress-weather-a";
const LYR_B = "fortress-weather-b";

interface LegendPayload { stops?: Array<[number, number[]]>; display_range?: [number, number]; unit?: string; name?: string }
interface SeriesEntry { time?: string; valid_time?: string; temperature_2m?: number | null; precipitation?: number | null; wind_speed_10m?: number | null }
interface SeriesModal { title: string; rows: SeriesEntry[] }

function esc(v: unknown): string {
  return String(v ?? "").replace(/&/g, "&amp;").replace(/</g, "&lt;").replace(/>/g, "&gt;").replace(/"/g, "&quot;");
}

function ensureWeatherCss(): void {
  if (typeof document === "undefined" || document.getElementById("fortress-weather-pop-css")) return;
  const s = document.createElement("style");
  s.id = "fortress-weather-pop-css";
  s.textContent = WEATHER_POPUP_CSS;
  document.head.appendChild(s);
}

export function WeatherMapOverlay({ mapControllerRef }: { mapControllerRef: RefObject<MapController | null> }) {
  const map = useMapInstance(mapControllerRef);
  const canView = useCan("fortress_sicd.weather.view");
  const { layer, opacity, time } = useWeatherOverlay();
  const [timeline, setTimeline] = useState<string[]>([]);
  const [currentHour, setCurrentHour] = useState("");
  const [playing, setPlaying] = useState(false);
  const [legend, setLegend] = useState<LegendPayload | null>(null);
  const [seriesModal, setSeriesModal] = useState<SeriesModal | null>(null);
  const timerRef = useRef<number | null>(null);
  const popupRef = useRef<maplibregl.Popup | null>(null);
  const windRef = useRef<WindParticleOverlay | null>(null);
  const activeTimeRef = useRef(time);

  // A/B crossfade state
  const activeSlot = useRef<"a" | "b">("a");
  const rafRef = useRef<number | null>(null);
  const lastVar = useRef<string | null>(null);
  const lastTime = useRef<string | null>(null);
  const lastTransitionAt = useRef(0);
  const mountedRef = useRef(false);

  useEffect(() => { activeTimeRef.current = time; }, [time]);
  useEffect(() => { ensureWeatherCss(); }, []);

  const meta = weatherLayerMeta(layer);

  useEffect(() => {
    if (!canView) return;
    void fetch("/fortress/weather/status", { credentials: "same-origin" })
      .then((r) => (r.ok ? r.json() : Promise.reject(new Error(String(r.status)))))
      .then((s: { current_hour_utc?: string }) => { if (s.current_hour_utc) setCurrentHour(s.current_hour_utc); })
      .catch(() => undefined);
  }, [canView]);

  useEffect(() => {
    if (!canView || !layer) { setTimeline([]); setPlaying(false); return; }
    void fetch("/fortress/weather/timeline", { credentials: "same-origin" })
      .then((r) => (r.ok ? r.json() : Promise.reject(new Error(String(r.status)))))
      .then((d: { timeline?: string[]; current_time?: string }) => {
        const tl = Array.isArray(d.timeline) ? d.timeline.map((t) => t.slice(0, 13)) : [];
        setTimeline(tl);
        if (d.current_time) setCurrentHour(d.current_time.slice(0, 13));
      })
      .catch(() => setTimeline([]));
  }, [canView, layer]);

  useEffect(() => {
    if (!canView || !layer) { setLegend(null); return; }
    let live = true;
    void fetch(`/fortress/weather/legend/${encodeURIComponent(layer)}`, { credentials: "same-origin" })
      .then((r) => (r.ok ? r.json() : Promise.reject(new Error(String(r.status)))))
      .then((d: LegendPayload) => { if (live) setLegend(d); })
      .catch(() => { if (live) setLegend(null); });
    return () => { live = false; };
  }, [canView, layer]);

  useEffect(() => {
    if (!playing || timeline.length === 0) {
      if (timerRef.current !== null) { window.clearInterval(timerRef.current); timerRef.current = null; }
      return;
    }
    timerRef.current = window.setInterval(() => {
      const cur = (activeTimeRef.current === "current" ? currentHour : activeTimeRef.current).slice(0, 13);
      const idx = timeline.findIndex((h) => h.slice(0, 13) === cur);
      const next = timeline[(idx >= 0 ? idx + 1 : 0) % timeline.length];
      setWeatherTime(next.slice(0, 13));
    }, 900);
    return () => { if (timerRef.current !== null) { window.clearInterval(timerRef.current); timerRef.current = null; } };
  }, [playing, timeline, currentHour]);

  const stopCrossfade = () => {
    if (rafRef.current !== null) { cancelAnimationFrame(rafRef.current); rafRef.current = null; }
  };

  // Init A/B raster layers
  useEffect(() => {
    if (!map) return;
    const ensure = () => {
      try {
        if (!map.getSource(SRC_A)) map.addSource(SRC_A, { type: "raster", tiles: [weatherTileUrl("temperature_2m", "current")], tileSize: 256, maxzoom: 8 });
        if (!map.getSource(SRC_B)) map.addSource(SRC_B, { type: "raster", tiles: [weatherTileUrl("temperature_2m", "current")], tileSize: 256, maxzoom: 8 });
        const before = map.getStyle().layers?.find((l) => l.id.startsWith("pmtiles-") || l.id.startsWith("geoint-"))?.id;
        if (!map.getLayer(LYR_A)) map.addLayer({ id: LYR_A, type: "raster", source: SRC_A, paint: { "raster-opacity": 0, "raster-fade-duration": 0 } }, before);
        if (!map.getLayer(LYR_B)) map.addLayer({ id: LYR_B, type: "raster", source: SRC_B, paint: { "raster-opacity": 0, "raster-fade-duration": 0 } }, before);
        mountedRef.current = true;
      } catch { /* style not ready */ }
    };
    ensure();
    map.on("style.load", ensure);
    return () => {
      map.off("style.load", ensure);
      stopCrossfade();
      try {
        if (map.getLayer(LYR_A)) map.removeLayer(LYR_A);
        if (map.getLayer(LYR_B)) map.removeLayer(LYR_B);
        if (map.getSource(SRC_A)) map.removeSource(SRC_A);
        if (map.getSource(SRC_B)) map.removeSource(SRC_B);
      } catch { /* ignore */ }
      mountedRef.current = false;
    };
  }, [map]);

  // A/B crossfade update
  useEffect(() => {
    if (!map || !canView) return;
    const activeLayer = activeSlot.current === "a" ? LYR_A : LYR_B;
    const activeSource = activeSlot.current === "a" ? SRC_A : SRC_B;
    const nextSlot = activeSlot.current === "a" ? "b" : "a";
    const nextLayer = nextSlot === "a" ? LYR_A : LYR_B;
    const nextSource = nextSlot === "a" ? SRC_A : SRC_B;

    const hideAll = () => {
      stopCrossfade();
      try {
        if (map.getLayer(LYR_A)) map.setPaintProperty(LYR_A, "raster-opacity", 0);
        if (map.getLayer(LYR_B)) map.setPaintProperty(LYR_B, "raster-opacity", 0);
      } catch { /* ignore */ }
    };

    if (!layer) {
      hideAll();
      lastVar.current = null;
      lastTime.current = null;
      return;
    }

    const effectiveTime = time === "current" ? currentHour : time;
    const tileUrl = weatherTileUrl(layer, time);

    if (layer === lastVar.current && effectiveTime === lastTime.current) {
      try { if (map.getLayer(activeLayer)) map.setPaintProperty(activeLayer, "raster-opacity", opacity); } catch { /* ignore */ }
      return;
    }

    const varChanged = layer !== lastVar.current;
    lastVar.current = layer;
    lastTime.current = effectiveTime;
    stopCrossfade();

    const ns = map.getSource(nextSource) as maplibregl.RasterTileSource | undefined;
    if (!ns) return;

    if (varChanged) {
      hideAll();
      try {
        ns.setTiles([tileUrl]);
        let done = false;
        const finish = () => {
          if (done) return;
          done = true;
          map.off("sourcedata", onData);
          try { map.setPaintProperty(nextLayer, "raster-opacity", opacity); activeSlot.current = nextSlot; } catch { /* ignore */ }
        };
        const onData = (e: any) => { if (e.sourceId === nextSource && map.isSourceLoaded(nextSource)) finish(); };
        map.on("sourcedata", onData);
        window.setTimeout(finish, 120);
      } catch { /* ignore */ }
      return;
    }

    // Time change: A/B crossfade
    const now = performance.now();
    const dt = now - lastTransitionAt.current;
    lastTransitionAt.current = now;
    const duration = dt < 250 ? 80 : 180;
    try {
      map.setPaintProperty(nextLayer, "raster-opacity", 0);
      ns.setTiles([tileUrl]);
    } catch { return; }

    let triggered = false;
    const crossfade = () => {
      if (triggered) return;
      triggered = true;
      const t0 = performance.now();
      const step = (t: number) => {
        const p = Math.max(0, Math.min((t - t0) / duration, 1));
        try {
          if (map.getLayer(nextLayer)) map.setPaintProperty(nextLayer, "raster-opacity", p * opacity);
          if (map.getLayer(activeLayer)) map.setPaintProperty(activeLayer, "raster-opacity", (1 - p) * opacity);
        } catch { /* ignore */ }
        if (p < 1) { rafRef.current = requestAnimationFrame(step); }
        else {
          try {
            if (map.getLayer(nextLayer)) map.setPaintProperty(nextLayer, "raster-opacity", opacity);
            if (map.getLayer(activeLayer)) map.setPaintProperty(activeLayer, "raster-opacity", 0);
          } catch { /* ignore */ }
          activeSlot.current = nextSlot;
          rafRef.current = null;
        }
      };
      rafRef.current = requestAnimationFrame(step);
    };
    const onData = (e: any) => { if (e.sourceId === nextSource && map.isSourceLoaded(nextSource)) { map.off("sourcedata", onData); crossfade(); } };
    map.on("sourcedata", onData);
    window.setTimeout(() => { map.off("sourcedata", onData); crossfade(); }, 70);
  }, [map, canView, layer, time, opacity, currentHour]);

  // Wind particles
  useEffect(() => {
    if (!map || !canView || layer !== "wind_speed_10m") {
      windRef.current?.destroy();
      windRef.current = null;
      return;
    }
    const overlay = new WindParticleOverlay(map, true);
    windRef.current = overlay;
    const eff = time === "current" ? currentHour : time;
    const [dPart, hPart] = eff && eff.includes("T") ? eff.slice(0, 13).split("T") : ["current", "current"];
    void overlay.loadFieldFromUrl(
      `/fortress/weather/wind/${encodeURIComponent(dPart)}/${encodeURIComponent(hPart)}.png`,
      `/fortress/weather/wind/${encodeURIComponent(dPart)}/${encodeURIComponent(hPart)}.json`,
    );
    return () => { overlay.destroy(); if (windRef.current === overlay) windRef.current = null; };
  }, [map, canView, layer, time, currentHour]);

  // Click point query + popup
  useEffect(() => {
    if (!map || !canView || !layer) return;
    const onClick = async (e: maplibregl.MapMouseEvent) => {
      const blockingLayers = ["osm-mon-tile-diff-pt", "osm-mon-tile-diff-line", "osm-mon-changes", "osm-mon-cluster"].filter((id) => map.getLayer(id));
      if (blockingLayers.length && map.queryRenderedFeatures(e.point, { layers: blockingLayers }).length > 0) return;
      const lat = Number(e.lngLat.lat.toFixed(4));
      const lon = Number(e.lngLat.lng.toFixed(4));
      const tParam = activeTimeRef.current || "current";
      try {
        const res = await fetch(`/fortress/weather/point?lat=${lat}&lon=${lon}&time=${encodeURIComponent(tParam)}`, { credentials: "same-origin" });
        if (!res.ok) return;
        const data = (await res.json()) as { location_name?: string; variables?: Record<string, { name?: string; value?: number | null; unit?: string }> };
        const vars = data.variables ?? {};
        const rowsHtml = ["temperature_2m", "precipitation", "wind_speed_10m", "relative_humidity_2m", "cloud_cover", "snow_depth", "pressure_msl"]
          .filter((k) => vars[k] && vars[k].value !== null && vars[k].value !== undefined)
          .map((k) => `<div style="display:flex;justify-content:space-between;gap:12px"><span style="opacity:.75">${esc(vars[k].name || k)}</span><b>${esc(vars[k].value)} ${esc(vars[k].unit || "")}</b></div>`)
          .join("");
        const title = data.location_name || `${lat.toFixed(2)}, ${lon.toFixed(2)}`;
        const html = `<div style="min-width:200px;padding-right:14px;color:#e5e7eb"><div style="font-weight:600;font-size:13px;color:#f8fafc;margin-bottom:2px">${esc(title)}</div><div style="font-size:11px;color:#94a3b8;margin-bottom:6px">${lat.toFixed(2)}, ${lon.toFixed(2)}</div>${rowsHtml || '<div style="color:#94a3b8">No forecast data at this coordinate.</div>'}<button type="button" data-weather-series="1" style="margin-top:8px;width:100%;padding:5px 8px;border-radius:6px;border:1px solid #334155;background:#1e293b;color:#f8fafc;font-size:11px;font-weight:500;cursor:pointer">5-day forecast</button></div>`;
        popupRef.current?.remove();
        const pop = new maplibregl.Popup({ closeButton: true, closeOnClick: true, offset: 10, className: "fortress-weather-pop", maxWidth: "290px" })
          .setLngLat(e.lngLat).setHTML(html).addTo(map);
        popupRef.current = pop;
        pop.getElement()?.querySelector('[data-weather-series="1"]')?.addEventListener("click", async () => {
          const sr = await fetch(`/fortress/weather/point/series?lat=${lat}&lon=${lon}`, { credentials: "same-origin" });
          if (!sr.ok) return;
          const sd = (await sr.json()) as { location_name?: string; series?: SeriesEntry[] };
          setSeriesModal({ title: sd.location_name || title, rows: sd.series ?? [] });
        });
      } catch { /* ignore */ }
    };
    map.on("click", onClick);
    return () => { map.off("click", onClick); popupRef.current?.remove(); };
  }, [map, canView, layer]);

  const timelineIdx = useMemo(() => {
    if (timeline.length === 0) return -1;
    const target = (time === "current" ? currentHour : time).slice(0, 13);
    const idx = timeline.findIndex((h) => h.slice(0, 13) === target);
    return idx >= 0 ? idx : timeline.length - 1;
  }, [timeline, time, currentHour]);

  if (!canView || !meta) return null;
  const displayGradient = legend?.stops?.length ? legendGradientFromStops(legend.stops) : meta.gradient;
  const minTxt = legend?.display_range ? `${legend.display_range[0]}${legend.unit}` : meta.minLabel;
  const maxTxt = legend?.display_range ? `${legend.display_range[1]} ${legend.unit}` : meta.maxLabel;
  const displayTitle = legend?.name ? `${legend.name} (${legend.unit})` : `${meta.short} (${meta.unit})`;

  return (
    <>
      <div className="pointer-events-auto fixed bottom-9 right-3 z-30 w-72 rounded-lg border border-border/80 bg-background/92 p-2.5 text-xs shadow-lg backdrop-blur" role="region" aria-label="Active weather overlay legend and timeline">
        <div className="flex items-center justify-between gap-2">
          <div className="flex min-w-0 items-center gap-1.5 font-medium">
            <CloudRain className="h-3.5 w-3.5 shrink-0 text-primary" aria-hidden="true" />
            <span className="truncate">{displayTitle}</span>
          </div>
          <button type="button" onClick={() => { setPlaying(false); setWeatherLayer(null); }} aria-label="Turn off weather overlay" className="rounded p-0.5 text-muted-foreground hover:bg-accent hover:text-foreground">
            <X className="h-3.5 w-3.5" aria-hidden="true" />
          </button>
        </div>
        <div className="mt-1.5 h-2 w-full rounded-full border border-border/50" style={{ background: displayGradient }} />
        <div className="mt-1 flex items-center justify-between text-[11px] text-muted-foreground tabular-nums">
          <span>{minTxt}</span><span>Globe · GFS</span><span>{maxTxt}</span>
        </div>
        <div className="mt-2 border-t border-border/60 pt-2">
          <div className="flex items-center justify-between gap-1 text-[11px]">
            <span className="truncate font-medium">{formatRoundHourLabel(time === "current" ? currentHour : time)}</span>
            <div className="flex items-center gap-0.5">
              <button type="button" disabled={timeline.length === 0 || timelineIdx <= 0} onClick={() => setWeatherTime(timeline[Math.max(0, timelineIdx - 1)].slice(0, 13))} aria-label="Previous forecast hour" className="rounded p-1 hover:bg-accent disabled:opacity-40"><SkipBack className="h-3 w-3" aria-hidden="true" /></button>
              <button type="button" disabled={timeline.length === 0} onClick={() => setPlaying((p) => !p)} aria-label={playing ? "Pause forecast playback" : "Play forecast playback"} className="rounded p-1 hover:bg-accent disabled:opacity-40">{playing ? <Pause className="h-3 w-3" aria-hidden="true" /> : <Play className="h-3 w-3" aria-hidden="true" />}</button>
              <button type="button" disabled={timeline.length === 0 || timelineIdx >= timeline.length - 1} onClick={() => setWeatherTime(timeline[Math.min(timeline.length - 1, timelineIdx + 1)].slice(0, 13))} aria-label="Next forecast hour" className="rounded p-1 hover:bg-accent disabled:opacity-40"><SkipForward className="h-3 w-3" aria-hidden="true" /></button>
              {time !== "current" && <button type="button" onClick={() => { setPlaying(false); setWeatherTime("current"); }} aria-label="Reset to current hour" className="rounded p-1 text-primary hover:bg-accent"><RotateCcw className="h-3 w-3" aria-hidden="true" /></button>}
            </div>
          </div>
          {timeline.length > 1 && <input type="range" aria-label="Forecast hour scrubber" min={0} max={timeline.length - 1} value={Math.max(0, timelineIdx)} onChange={(e) => { setPlaying(false); setWeatherTime(timeline[Number(e.target.value)].slice(0, 13)); }} className="mt-1 h-1.5 w-full accent-primary" />}
        </div>
      </div>

      {seriesModal && (
        <div className="pointer-events-auto fixed inset-0 z-50 flex items-center justify-center bg-black/50 p-4" role="dialog" aria-modal="true" aria-label="5-day weather forecast">
          <div className="w-full max-w-lg rounded-lg border bg-background p-4 text-xs shadow-xl">
            <div className="flex items-center justify-between border-b pb-2">
              <span className="text-sm font-semibold">5-day forecast · {seriesModal.title}</span>
              <button type="button" onClick={() => setSeriesModal(null)} aria-label="Close forecast modal" className="rounded p-1 text-muted-foreground hover:bg-accent"><X className="h-4 w-4" aria-hidden="true" /></button>
            </div>
            <div className="mt-3 max-h-72 overflow-auto">
              <table className="w-full text-left tabular-nums">
                <thead className="border-b text-[11px] text-muted-foreground"><tr><th className="py-1.5 pe-2">Time</th><th className="py-1.5 pe-2">Temp (°C)</th><th className="py-1.5 pe-2">Rain (mm/h)</th><th className="py-1.5">Wind (km/h)</th></tr></thead>
                <tbody className="divide-y">{seriesModal.rows.map((r, i) => (<tr key={i}><td className="py-1 pe-2">{formatRoundHourLabel(r.time || r.valid_time || "")}</td><td className="py-1 pe-2">{r.temperature_2m ?? "--"}</td><td className="py-1 pe-2">{r.precipitation ?? "--"}</td><td className="py-1">{r.wind_speed_10m ?? "--"}</td></tr>))}</tbody>
              </table>
            </div>
          </div>
        </div>
      )}
    </>
  );
}
