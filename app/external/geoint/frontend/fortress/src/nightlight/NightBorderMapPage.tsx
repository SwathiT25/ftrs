/** Administration > Places & regions > Border map, in the night-light workspace: the border corridor explorer on a full-page map (the satellite workspace's Border map page), measuring a night's light
 *  instead of setting up a scan. Pick a night, pick the borders / states / stretch / distance, press Measure: the light inside that corridor is drawn on the map and counted. */
import { useCallback, useEffect, useRef, useState } from "react";
import maplibregl from "maplibre-gl";
import "maplibre-gl/dist/maplibre-gl.css";
import { getOsmLiveServerTileUrl } from "@geoint/core";
import { ArrowLeft, Eraser, PanelLeftClose, PanelLeftOpen } from "lucide-react";
import { Button } from "@geoint/ui";
import { goBack } from "@app/admin/plain";
import { ErrorNote, Spinner, TableScroll, useLoad } from "@app/admin/ui";
import { BorderExplorer, type CorridorSettings } from "../borders/BorderExplorer";
import { borderMeasure, clipUrl, fetchDates, nightBorderClient, type BorderBody, type BorderMeasured } from "./api";
import { CLASS_COLOUR, dayText, radianceText } from "./logic";

type Base = "dark" | "satellite";
const ESRI: maplibregl.StyleSpecification = {
  version: 8,
  sources: { base: { type: "raster", tiles: ["https://server.arcgisonline.com/ArcGIS/rest/services/World_Imagery/MapServer/tile/{z}/{y}/{x}"], tileSize: 256, maxzoom: 19, attribution: "Imagery © Esri" } },
  layers: [{ id: "base", type: "raster", source: "base" }],
};
const darkStyle = (): maplibregl.StyleSpecification => {
  const tiles = getOsmLiveServerTileUrl("dark");
  return tiles ? { version: 8, sources: { base: { type: "raster", tiles: [tiles], tileSize: 256, maxzoom: 19, attribution: "© OpenStreetMap contributors" } }, layers: [{ id: "base", type: "raster", source: "base" }] } : ESRI;
};
const PART: Record<string, string> = { india: "India side", foreign: "Other side" };
const label = (key: string, names: Record<string, string> | undefined): string => { const [code, part] = key.split(":"); return `${names?.[code] ?? code} · ${PART[part] ?? part}`; };
const toBody = (date: string, s: CorridorSettings): BorderBody => ({ date, codes: s.codes, states: s.states, india_km: s.indiaKm ?? 1, foreign_km: s.foreignKm ?? 1,
  segment: s.segment ? { a: s.segment.a, b: s.segment.b, code: s.segment.code ?? null } : null,
  region: s.region && s.region.shape === "rectangle" ? { west: s.region.west, south: s.region.south, east: s.region.east, north: s.region.north } : null });

const SRC = "nl-border-light";
function showLight(map: maplibregl.Map, r: BorderMeasured | null): void {
  try {
    if (map.getLayer(SRC)) map.removeLayer(SRC);
    if (map.getSource(SRC)) map.removeSource(SRC);
    if (r) { map.addSource(SRC, { type: "image", url: clipUrl(r.token), coordinates: r.coordinates as never }); map.addLayer({ id: SRC, type: "raster", source: SRC, paint: { "raster-opacity": 0.95, "raster-fade-duration": 0 } }); }
  } catch { /* the style is being replaced: the next measure draws again */ }
}

export default function NightBorderMapPage() {
  const container = useRef<HTMLDivElement>(null);
  const [map, setMap] = useState<maplibregl.Map | null>(null);
  const [base, setBase] = useState<Base>("dark");
  const [open, setOpen] = useState(true);
  const dates = useLoad(fetchDates, [], 0);
  const nights = (dates.data ?? []).filter((d) => d.state === "accepted");
  const [night, setNight] = useState("");
  const [result, setResult] = useState<BorderMeasured | null>(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<unknown>(null);
  const last = useRef<CorridorSettings | null>(null);
  const seq = useRef(0);
  const date = night || nights[0]?.date || "";

  useEffect(() => {
    if (!container.current) return;
    const m = new maplibregl.Map({ container: container.current, style: darkStyle(), center: [80, 27], zoom: 4, minZoom: 2, attributionControl: { compact: true } });
    m.addControl(new maplibregl.NavigationControl({ showCompass: false }), "top-right");
    m.addControl(new maplibregl.ScaleControl({ unit: "metric" }), "bottom-right");
    m.once("load", () => setMap(m));
    return () => { setMap(null); m.remove(); };
  }, []);
  useEffect(() => { if (map) { map.setStyle(base === "dark" ? darkStyle() : ESRI); map.once("style.load", () => { if (result) showLight(map, result); }); } }, [map, base]);          // eslint-disable-line react-hooks/exhaustive-deps
  useEffect(() => { map?.resize(); }, [map, open]);

  const run = useCallback(async (s: CorridorSettings, d: string) => {
    const mine = ++seq.current;
    setBusy(true); setError(null);
    try {
      const r = await borderMeasure(toBody(d, s));
      if (mine !== seq.current) return;
      setResult(r);
      if (map) showLight(map, r);
    } catch (e) { if (mine === seq.current) { setError(e); setResult(null); if (map) showLight(map, null); } }
    finally { if (mine === seq.current) setBusy(false); }
  }, [map]);
  const measure = (s: CorridorSettings) => { last.current = s; if (date) void run(s, date); };
  useEffect(() => { if (last.current && date) void run(last.current, date); }, [date]);           // eslint-disable-line react-hooks/exhaustive-deps
  const clear = () => { last.current = null; seq.current++; setResult(null); setError(null); setBusy(false); if (map) showLight(map, null); };

  const t = result?.total ?? null;
  const total = t ? t.low + t.average + t.high : 0;
  return (
    <div className="absolute inset-0">
      <div className="absolute inset-0"><div ref={container} className="h-full w-full" aria-label="Map of the border corridors" /></div>
      <div className="absolute left-3 top-3 z-10 flex gap-1 rounded-md border bg-card/95 p-1 shadow">
        <Button size="sm" variant="ghost" className="h-7 gap-1 px-2 text-xs" onClick={() => goBack("#/nl-regions")} aria-label="Back to Regions"><ArrowLeft className="h-4 w-4" aria-hidden="true" />Back</Button>
        <Button size="icon" variant="ghost" className="h-7 w-7" onClick={() => setOpen(!open)} aria-label={open ? "Hide the panel" : "Show the panel"} aria-expanded={open}>{open ? <PanelLeftClose className="h-4 w-4" /> : <PanelLeftOpen className="h-4 w-4" />}</Button>
        {(["dark", "satellite"] as Base[]).map((b) => <button key={b} type="button" aria-pressed={base === b} onClick={() => setBase(b)} className={`rounded px-2 py-1 text-xs ${base === b ? "bg-primary text-primary-foreground" : "hover:bg-accent"}`}>{b === "dark" ? "Dark map" : "Satellite"}</button>)}
      </div>
      {open && (
        <aside className="absolute bottom-3 left-3 top-14 z-10 flex w-[min(26rem,calc(100%-1.5rem))] flex-col gap-3 overflow-y-auto rounded-lg border bg-card/95 p-3 shadow-lg backdrop-blur" aria-label="Border corridor explorer">
          <label className="block text-xs font-medium">Night
            <select aria-label="Night" className="mt-1 h-8 w-full rounded-md border bg-background px-2 text-sm" value={date} onChange={(e) => setNight(e.target.value)}>{nights.map((d) => <option key={d.date} value={d.date}>{dayText(d.date)} · {d.valid_cells.toLocaleString("en-US")} cells</option>)}</select>
          </label>
          {dates.data && nights.length === 0 && <p className="rounded-md border border-dashed p-2 text-xs text-muted-foreground">No night with accepted light is registered yet.</p>}
          <BorderExplorer map={map} targets={null} onCreate={measure} actionLabel="Measure the light in this corridor" boxLabel="Measure the box between them" client={nightBorderClient} exactKm busy={busy || !date} />
          <ErrorNote error={error} />
          {busy && <Spinner label="Measuring the corridor (the first time for a night takes a little while)…" />}
          {t && result && (
            <div className="space-y-2 border-t pt-3" aria-label="Border light">
              <div className="flex items-center justify-between"><p className="text-sm font-semibold">Light on {dayText(result.date)}</p><Button size="sm" variant="ghost" className="h-7 px-2 text-xs" onClick={clear}><Eraser className="me-1 h-3 w-3" aria-hidden="true" />Clear</Button></div>
              <div className="grid grid-cols-3 gap-2 text-center text-xs">
                <div className="rounded-md border p-2"><p className="text-muted-foreground">Lit cells</p><p className="text-base font-semibold tabular-nums">{t.lit.toLocaleString("en-US")}</p></div>
                <div className="rounded-md border p-2"><p className="text-muted-foreground">Mean</p><p className="text-base font-semibold tabular-nums">{radianceText(t.mean)}</p></div>
                <div className="rounded-md border p-2"><p className="text-muted-foreground">Peak</p><p className="text-base font-semibold tabular-nums">{radianceText(t.peak)}</p></div>
              </div>
              {total > 0 && <div className="flex h-2 overflow-hidden rounded-full bg-muted" role="img" aria-label="Brightness classes in the corridor">{(["low", "average", "high"] as const).map((k) => <span key={k} style={{ width: `${(100 * t[k]) / total}%`, background: CLASS_COLOUR[k] }} />)}</div>}
              {Object.keys(result.parts).length > 0 && (
                <TableScroll><table className="w-full text-xs"><thead><tr><th className="px-2 py-1 text-start">Part</th><th className="px-2 py-1 text-end">Lit cells</th><th className="px-2 py-1 text-end">Mean</th><th className="px-2 py-1 text-end">Peak</th></tr></thead>
                  <tbody>{Object.entries(result.parts).map(([k, v]) => <tr key={k} className="border-t"><td className="px-2 py-1 font-medium">{label(k, result.names)}</td><td className="px-2 py-1 text-end tabular-nums">{v.lit.toLocaleString("en-US")}</td><td className="px-2 py-1 text-end tabular-nums">{radianceText(v.mean)}</td><td className="px-2 py-1 text-end tabular-nums">{radianceText(v.peak)}</td></tr>)}</tbody></table></TableScroll>)}
              <p className="text-[11px] text-muted-foreground">Only the light inside the corridor is drawn on the map.</p>
            </div>)}
        </aside>)}
    </div>
  );
}
