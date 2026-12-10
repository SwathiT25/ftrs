/**
 * Trend analysis of the night-light workspace, laid out like the satellite "Change trend" page: header with a count, then (1) a date range, (2) a region, a load button, a playback card that
 * steps the night chosen in the timeline, and the region's light history (summary cards, chart, the chosen night, the nights table).
 */
import { useEffect, useMemo, useRef, useState } from "react";
import type React from "react";
import { ChevronLeft, ChevronRight, Crosshair, Download, Loader2, MapPin, Pause, Pencil, Play, RefreshCw, Search, X } from "lucide-react";
import type { MapController } from "@geoint/map";
import type maplibregl from "maplibre-gl";
import { cn } from "@geoint/ui";
import { Badge, ErrorNote, useLoad } from "@app/admin/ui";
import { downloadAoiDailyExport, drawnTimeline, fetchRegions, fetchSeries, type ManualTrend, type Point, type RegionRow } from "./api";
import { DateInput } from "../components/DateInput";
import { useMapInstance } from "../borders/useMapInstance";
import { polygonBounds, setHighlight } from "./highlight";
import { useDrawPolygon } from "./useDrawPolygon";
import { PlaceDetail } from "./PlaceHistory";
import { NightTrendGraph } from "./NightTrendGraph";
import { ManualTrendEditor } from "./ManualTrendEditor";
import { setNightDate, setPlaying, stepNight, useNightState } from "./night-state";
import { CLASS_COLOUR, CLASS_LABEL, changeText, changeTone, classShares, dayText, filterRegions, inRange, radianceText, trendRange, trendRangeProblem, type MetricId, type TrendPreset } from "./logic";

const PRESETS = [{ value: "30", label: "30 days" }, { value: "90", label: "90 days" }, { value: "365", label: "1 year" }, { value: "all", label: "All" }, { value: "custom", label: "Custom" }] as const satisfies ReadonlyArray<{ value: TrendPreset; label: string }>;
type Preset = TrendPreset;
const SPEEDS = [0.5, 1, 2, 4] as const;
const iconButton = "inline-flex h-8 w-8 items-center justify-center rounded-md border border-input bg-background text-muted-foreground transition-colors hover:bg-muted hover:text-foreground focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring disabled:opacity-50";
const card = "rounded-xl border border-border bg-card p-3 shadow-sm";

function Segmented<T extends string>({ label, value, options, onChange }: { label: string; value: T; options: ReadonlyArray<{ value: T; label: string }>; onChange: (v: T) => void }) {
  return (
    <div role="radiogroup" aria-label={label} className="inline-flex w-full rounded-lg border border-input bg-muted/50 p-0.5">
      {options.map((o) => (
        <button key={o.value} type="button" role="radio" aria-checked={o.value === value} onClick={() => onChange(o.value)}
          className={`flex-1 rounded-md px-2.5 py-1.5 text-xs font-medium transition-colors focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring ${o.value === value ? "bg-background text-foreground shadow-sm" : "text-muted-foreground hover:text-foreground"}`}>{o.label}</button>))}
    </div>
  );
}

function SectionTitle({ step, title, hint }: { step: number; title: string; hint?: string }) {
  return (
    <div className="flex items-start gap-2.5">
      <span className="mt-0.5 flex h-5 w-5 shrink-0 items-center justify-center rounded-full bg-primary/15 text-xs font-semibold text-primary" aria-hidden="true">{step}</span>
      <div className="min-w-0"><h3 className="text-sm font-semibold leading-5">{title}</h3>{hint && <p className="text-xs leading-4 text-muted-foreground">{hint}</p>}</div>
    </div>
  );
}

function Metric({ label, value, detail }: { label: string; value: string; detail?: string }) {
  return (
    <div className="min-w-0 rounded-lg border border-border/70 bg-background/55 px-3 py-2.5">
      <p className="text-xs font-medium leading-4 text-muted-foreground">{label}</p>
      <p className="mt-0.5 text-lg font-semibold tabular-nums leading-6">{value}</p>
      {detail && <p className="mt-1 break-words text-xs leading-4 text-muted-foreground">{detail}</p>}
    </div>
  );
}

export function NightTrendDockPanel({ onResizeStart, mapControllerRef }: { onResizeStart: (e: React.PointerEvent<HTMLDivElement>) => void; mapControllerRef: React.RefObject<MapController | null> }) {
  const map = useMapInstance(mapControllerRef);
  const regions = useLoad(fetchRegions, [], 60_000);
  const n = useNightState();
  const [preset, setPreset] = useState<Preset>("90");
  const [fromDate, setFromDate] = useState("");
  const [toDate, setToDate] = useState("");
  const [q, setQ] = useState("");
  const [listOpen, setListOpen] = useState(false);
  const [source, setSource] = useState<"region" | "area" | "pixel">("region");
  const [open, setOpen] = useState<number | null>(null);
  const [customGeom, setCustomGeom] = useState<GeoJSON.Polygon | GeoJSON.Point | null>(null);
  const [pickingPixel, setPickingPixel] = useState(false);
  const [loaded, setLoaded] = useState<{ label: string; region: RegionRow | null; geom: GeoJSON.Polygon | GeoJSON.Point | null; targetKey: string; geomKey: string; points: Point[]; key: string } | null>(null);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState("");
  const [speed, setSpeed] = useState<(typeof SPEEDS)[number]>(1);
  const [metric, setMetric] = useState<MetricId>("mean");
  const [minValidPct, setMinValidPct] = useState(0);
  const [medianFilter, setMedianFilter] = useState(false);
  const [manualTrend, setManualTrend] = useState<ManualTrend | null>(null);
  const root = useRef<HTMLDivElement>(null);
  const shown = useMemo(() => filterRegions(regions.data ?? [], q), [regions.data, q]);
  const region = (regions.data ?? []).find((r) => r.region_id === open) ?? null;
  const draw = useDrawPolygon(map, (polygon) => { setCustomGeom(polygon); setHighlight(polygon); });
  useEffect(() => {
    if (!pickingPixel || !map) return;
    map.getCanvas().style.cursor = "crosshair";
    const onClick = (e: maplibregl.MapMouseEvent) => {
      const pt: GeoJSON.Point = { type: "Point", coordinates: [e.lngLat.lng, e.lngLat.lat] };
      setCustomGeom(pt);
      setPickingPixel(false);
      map.getCanvas().style.cursor = "";
    };
    map.once("click", onClick);
    return () => { map.off("click", onClick); map.getCanvas().style.cursor = ""; };
  }, [pickingPixel, map]);
  const last = n.days.length ? [...n.days].sort((a, b) => b.date.localeCompare(a.date))[0].date : "";
  const range = trendRange(preset, last, fromDate, toDate);
  const rangeProblem = trendRangeProblem(range);
  const rangeKey = `${range.from}|${range.to}`;
  const setCustom = (patch: { from?: string; to?: string }) => { if (patch.from !== undefined) setFromDate(patch.from); if (patch.to !== undefined) setToDate(patch.to); setPreset("custom"); };
  const choosePreset = (p: Preset) => { if (p === "custom" && !fromDate && !toDate) { const r = trendRange(preset, last, "", ""); setFromDate(r.from); setToDate(r.to); } setPreset(p); };
  // choosing a region goes to it and outlines it, so the person sees which place the chart is about
  useEffect(() => {
    if (!region || !map || source !== "region") return;
    setHighlight(region.geometry);
    map.fitBounds(polygonBounds(region.geometry), { padding: 80, duration: 800, maxZoom: 11 });
  }, [region?.region_id, map, source]);                                          // eslint-disable-line react-hooks/exhaustive-deps

  useEffect(() => { const h = (e: MouseEvent) => { if (root.current && !root.current.contains(e.target as Node)) setListOpen(false); }; document.addEventListener("mousedown", h); return () => document.removeEventListener("mousedown", h); }, []);
  useEffect(() => () => setPlaying(false), []);
  useEffect(() => { if (n.playing) { setPlaying(false); setPlaying(true); } }, [speed]);       // eslint-disable-line react-hooks/exhaustive-deps

  const geomKey = source === "region" ? `r:${open ?? ""}` : customGeom ? JSON.stringify(customGeom) : "";
  const filterKey = `${rangeKey}|${minValidPct}|${medianFilter}`;
  const canLoad = !rangeProblem && (source === "region" ? !!region : !!customGeom);
  const load = async () => {
    if (!canLoad) return;
    setLoading(true); setError("");
    try {
      if (source === "region" && region) {
        const s = await fetchSeries(region.region_id);
        const filteredPts = inRange(s.points, range).map((p) =>
          minValidPct > 0 && p.observed_percent < minValidPct ? { ...p, mean: null, median: null, p90: null, max: null, sum: null } : p,
        );
        setLoaded({ label: region.name, region, geom: null, targetKey: `region:${region.region_id}`, geomKey, points: filteredPts, key: filterKey });
      } else if (customGeom) {
        const ptsOut = await drawnTimeline(customGeom, 0.25, range.from || undefined, range.to || undefined, { medianFilter, minValidPercent: minValidPct });
        const label = customGeom.type === "Point"
          ? `Pixel (${customGeom.coordinates[1].toFixed(3)}, ${customGeom.coordinates[0].toFixed(3)})`
          : `Drawn area (${customGeom.coordinates[0].length - 1} corners)`;
        const targetKey = customGeom.type === "Point"
          ? `pixel:${customGeom.coordinates[1].toFixed(3)},${customGeom.coordinates[0].toFixed(3)}`
          : `aoi:${customGeom.coordinates[0].slice(0, 3).map((c) => `${c[0].toFixed(2)},${c[1].toFixed(2)}`).join(";")}`;
        setLoaded({ label, region: null, geom: customGeom, targetKey, geomKey, points: inRange(ptsOut, range), key: filterKey });
      }
    } catch (e) { setError(e instanceof Error ? e.message : "Could not load the light history."); setLoaded(null); }
    finally { setLoading(false); }
  };
  const clear = () => { setOpen(null); setCustomGeom(null); setPickingPixel(false); if (draw.drawing) draw.cancel(); setLoaded(null); setManualTrend(null); setError(""); setQ(""); setHighlight(null); };
  const changed = !!loaded && (loaded.geomKey !== geomKey || loaded.key !== filterKey);
  const pts = loaded?.points ?? [];
  const at = pts.find((p) => p.date === n.date) ?? pts[pts.length - 1];

  return (
    <div ref={root} className="relative flex h-full w-full min-w-0 shrink-0 flex-col overflow-hidden bg-card text-foreground md:w-[var(--trend-analysis-panel-width)] md:flex-none">
      <div onPointerDown={onResizeStart} className={cn("absolute right-0 top-0 z-10 h-full w-1 cursor-col-resize", "transition-colors hover:bg-primary")} title="Drag to resize" />
      <header className="shrink-0 border-b border-border bg-card/90 px-4 py-3">
        <div className="flex items-center justify-between gap-3">
          <div className="min-w-0"><h2 className="truncate text-lg font-semibold">Light trend</h2><p className="text-xs text-muted-foreground">How the light over a region changes from night to night</p></div>
          {loaded && <span className="shrink-0 rounded-full border border-border bg-background px-2.5 py-1 text-xs font-medium text-muted-foreground">{pts.length} night{pts.length === 1 ? "" : "s"}</span>}
        </div>
      </header>

      <div className="min-h-0 flex-1 space-y-6 overflow-y-auto p-4 [scrollbar-width:none] [&::-webkit-scrollbar]:hidden">
        <ErrorNote error={regions.error} />
        <form className="space-y-6" onSubmit={(e) => { e.preventDefault(); void load(); }}>
          <section className="space-y-3" aria-label="Date range">
            <SectionTitle step={1} title="Date range" />
            <Segmented<Preset> label="Date range preset" value={preset} options={PRESETS} onChange={choosePreset} />
            <div className="grid grid-cols-2 gap-2">
              <div className="flex min-w-0 flex-col gap-1"><span className="text-xs font-medium text-muted-foreground">From</span><DateInput aria-label="From date" value={range.from} max={range.to || last} onChange={(iso) => setCustom({ from: iso })} /></div>
              <div className="flex min-w-0 flex-col gap-1"><span className="text-xs font-medium text-muted-foreground">To</span><DateInput aria-label="To date" value={range.to} min={range.from} max={last} onChange={(iso) => setCustom({ to: iso })} /></div>
            </div>
            {rangeProblem ? <p role="alert" className="text-xs text-destructive">{rangeProblem}</p> : <p className="text-xs tabular-nums text-muted-foreground">{range.from ? `${dayText(range.from)} → ${dayText(range.to || last)}` : last ? `Every night up to ${dayText(range.to || last)}` : "No night registered yet"}</p>}
          </section>

          <section className="space-y-3" aria-label="Target area">
            <SectionTitle step={2} title="Region, area, or pixel" hint="Pick a region, draw a polygon, or click a pixel on the map." />
            <div className="flex gap-1 text-xs" role="group" aria-label="Analysis target">
              {([["region", "Region"], ["area", "Draw area"], ["pixel", "Pick pixel"]] as const).map(([k, l]) => (
                <button key={k} type="button" aria-pressed={source === k}
                  onClick={() => { setSource(k); setPickingPixel(false); if (draw.drawing) draw.cancel(); if (k !== "region") setCustomGeom(null); }}
                  className={`flex-1 rounded-md border px-2 py-1 text-xs font-medium ${source === k ? "border-primary bg-primary text-primary-foreground" : "bg-background hover:bg-accent"}`}>
                  {l}
                </button>
              ))}
            </div>
            {source === "region" && (region ? (
              <div className="flex items-center gap-2 rounded-lg border border-primary/40 bg-primary/10 px-3 py-2">
                <MapPin className="h-4 w-4 shrink-0 text-primary" aria-hidden="true" />
                <div className="min-w-0 flex-1"><p className="truncate text-sm font-medium">{region.name}</p><p className="text-xs tabular-nums text-muted-foreground">{region.lat.toFixed(4)}, {region.lon.toFixed(4)}</p></div>
                <button type="button" onClick={clear} className="rounded-md px-2 py-1 text-xs font-medium text-muted-foreground hover:bg-background hover:text-foreground">Change</button>
              </div>
            ) : (
              <div className="relative">
                <div className="flex items-center gap-2 rounded-lg border border-input bg-background px-3 py-2 focus-within:ring-2 focus-within:ring-ring">
                  <Search className="h-4 w-4 shrink-0 text-muted-foreground" aria-hidden="true" />
                  <input value={q} onChange={(e) => { setQ(e.target.value); setListOpen(true); }} onFocus={() => setListOpen(true)} placeholder="Search regions…" aria-label="Search regions" className="min-w-0 flex-1 bg-transparent text-sm outline-none placeholder:text-muted-foreground" />
                  {q && <button type="button" aria-label="Clear search" onClick={() => setQ("")} className="text-muted-foreground hover:text-foreground"><X className="h-3.5 w-3.5" /></button>}
                </div>
                {listOpen && (
                  <ul role="listbox" aria-label="Regions" className="absolute left-0 right-0 top-full z-30 mt-1 max-h-64 overflow-y-auto rounded-lg border border-border bg-popover p-1 shadow-lg">
                    {shown.length ? shown.map((r) => (
                      <li key={r.region_id} role="option" aria-selected={false}>
                        <button type="button" onClick={() => { setOpen(r.region_id); setListOpen(false); setQ(""); }} className="flex w-full items-center justify-between gap-2 rounded-md px-3 py-2 text-start text-sm hover:bg-accent hover:text-accent-foreground">
                          <span className="flex min-w-0 items-center gap-2"><MapPin className="h-3.5 w-3.5 shrink-0 text-muted-foreground" aria-hidden="true" /><span className="truncate">{r.name}</span></span>
                          <span className="shrink-0 text-xs tabular-nums text-muted-foreground">{r.latest ? radianceText(r.latest.mean) : "not measured"}</span>
                        </button>
                      </li>)) : <li className="p-3 text-center text-xs text-muted-foreground">{regions.loading ? "Loading regions…" : "No matching region"}</li>}
                  </ul>)}
              </div>))}
            {source === "area" && (
              <div className="space-y-1.5 rounded-lg border border-border p-2.5 text-xs">
                <button type="button" onClick={() => (draw.drawing ? draw.cancel() : draw.start())} className="inline-flex items-center gap-1.5 rounded-md border px-2.5 py-1 font-medium hover:bg-accent">
                  <Pencil className="h-3.5 w-3.5" aria-hidden="true" />{draw.drawing ? "Cancel drawing" : customGeom?.type === "Polygon" ? "Draw again" : "Draw area on map"}
                </button>
                {draw.drawing && <p className="text-amber-500">Click corners on the map; double-click or Enter to finish.</p>}
                {customGeom?.type === "Polygon" && <p className="text-muted-foreground">Polygon ready ({customGeom.coordinates[0].length - 1} corners).</p>}
              </div>
            )}
            {source === "pixel" && (
              <div className="space-y-1.5 rounded-lg border border-border p-2.5 text-xs">
                <button type="button" onClick={() => setPickingPixel((v) => !v)} className="inline-flex items-center gap-1.5 rounded-md border px-2.5 py-1 font-medium hover:bg-accent">
                  <Crosshair className="h-3.5 w-3.5" aria-hidden="true" />{pickingPixel ? "Cancel pixel pick" : customGeom?.type === "Point" ? "Pick another pixel" : "Click pixel on map"}
                </button>
                {pickingPixel && <p className="text-amber-500">Click any spot on the map to sample that pixel.</p>}
                {customGeom?.type === "Point" && <p className="tabular-nums text-muted-foreground">Pixel: {customGeom.coordinates[1].toFixed(4)}°, {customGeom.coordinates[0].toFixed(4)}°</p>}
              </div>
            )}
            <div className="space-y-2 rounded-lg border border-border/80 bg-background/50 p-2.5 text-xs">
              <label className="block space-y-1">
                <span className="flex justify-between text-muted-foreground"><span>Valid pixel threshold (swath edges)</span><span className="tabular-nums text-foreground">{minValidPct === 0 ? "Off (0%)" : `${minValidPct}%`}</span></span>
                <input type="range" min={0} max={90} step={5} value={minValidPct} onChange={(e) => setMinValidPct(Number(e.target.value))} className="w-full accent-cyan-400" />
              </label>
              {source !== "region" && (
                <label className="flex items-center gap-2">
                  <input type="checkbox" checked={medianFilter} onChange={(e) => setMedianFilter(e.target.checked)} />
                  <span>Apply 3×3 median filter (pixel & AOI denoising)</span>
                </label>
              )}
            </div>
          </section>

          <div className="space-y-2">
            <div className="flex gap-2">
              <button type="button" onClick={clear} className="rounded-lg border border-input bg-background px-3 py-2 text-sm font-medium hover:bg-muted focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring">Clear</button>
              <button type="submit" disabled={!canLoad || loading} className="inline-flex min-w-0 flex-1 items-center justify-center gap-2 rounded-lg bg-primary px-3 py-2 text-sm font-semibold text-primary-foreground transition-colors hover:bg-primary/90 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring disabled:cursor-not-allowed disabled:opacity-50">
                {loading ? <Loader2 className="h-4 w-4 animate-spin" aria-hidden="true" /> : <RefreshCw className="h-4 w-4" aria-hidden="true" />}{loading ? "Loading…" : loaded ? "Update trend" : "Show trend"}
              </button>
            </div>
            <p className={`text-center text-xs ${changed ? "font-medium text-amber-700 dark:text-amber-300" : "text-muted-foreground"}`} role="status">
              {changed ? "Filters changed — update to refresh the chart." : loaded ? `${pts.length} nights loaded` : !canLoad ? "Select a region, area, or pixel" : "Ready to load"}
            </p>
          </div>
        </form>

        {n.days.length > 0 && (
          <section className="space-y-1.5 rounded-xl border border-border bg-background/70 p-3" aria-label="Timeline playback">
            <div className="flex items-center justify-between gap-2 text-sm">
              <span className="font-semibold tabular-nums">{n.date ? dayText(n.date) : "-"}</span>
              <span className="shrink-0 text-xs tabular-nums text-muted-foreground">{n.days.length} nights</span>
            </div>
            <div className="flex items-center gap-1.5">
              <button type="button" title="Previous night" aria-label="Previous night" onClick={() => stepNight(-1)} className={iconButton}><ChevronLeft className="h-4 w-4" /></button>
              <button type="button" onClick={() => setPlaying(!n.playing)} className="inline-flex h-8 min-w-0 flex-1 items-center justify-center gap-1.5 rounded-md bg-primary px-2 text-sm font-medium text-primary-foreground transition-colors hover:bg-primary/90">
                {n.playing ? <Pause className="h-4 w-4" aria-hidden="true" /> : <Play className="h-4 w-4" aria-hidden="true" />}{n.playing ? "Pause" : "Play"}
              </button>
              <button type="button" title="Next night" aria-label="Next night" onClick={() => stepNight(1)} className={iconButton}><ChevronRight className="h-4 w-4" /></button>
              <button type="button" aria-label={`Playback speed ${speed}×, click to change`} onClick={() => setSpeed(SPEEDS[(SPEEDS.indexOf(speed) + 1) % SPEEDS.length])} className="inline-flex h-8 w-11 shrink-0 items-center justify-center rounded-md border border-input bg-background text-xs font-medium tabular-nums hover:bg-muted">{speed}×</button>
            </div>
          </section>)}

        <ErrorNote error={error} />
        {!loading && loaded && (
          <>
            <div className="flex flex-wrap items-center justify-between gap-2">
              <div className="flex min-w-0 items-center gap-1.5 text-primary"><MapPin className="h-3.5 w-3.5 shrink-0" aria-hidden="true" /><p className="truncate text-sm font-medium">{loaded.label}</p></div>
              {pts.length > 0 && <p className="text-xs tabular-nums text-muted-foreground">{dayText(pts[0].date)} → {dayText(pts[pts.length - 1].date)}</p>}
            </div>
            {at && (
              <section aria-label="Summary" className={card}>
                <div className="mb-2"><h3 className="text-sm font-semibold">Night summary</h3><p className="mt-0.5 text-xs text-muted-foreground">{dayText(at.date)}, the night chosen in the timeline.</p></div>
                <div className="grid grid-cols-2 gap-2">
                  <Metric label="Mean" value={radianceText(at.mean)} detail="nW/cm²/sr" />
                  <Metric label="Peak" value={radianceText(at.max)} detail="brightest cell" />
                  <Metric label="Seen" value={`${at.observed_percent.toFixed(0)}%`} detail="of the region observed" />
                  <Metric label="Nights" value={String(pts.length)} detail="in this period" />
                </div>
              </section>)}
            {loaded.region ? (
              <>
                <PlaceDetail place={loaded.region} selected={n.date} points={pts} range={range} manualTrend={manualTrend} onBack={clear} onPick={setNightDate} />
                <ManualTrendEditor targetKey={loaded.targetKey} label={loaded.label} defaultDate={at?.date ?? last} defaultBaseline={at?.mean ?? null} onChange={setManualTrend} />
              </>
            ) : (
              <div className="space-y-3">
                <NightTrendGraph points={pts} selected={n.date} onSelect={setNightDate} metric={metric} onMetric={setMetric} manualTrend={manualTrend} />
                {at && (
                  <div className="space-y-2 rounded-xl border border-border bg-card p-3 text-xs shadow-sm">
                    <div className="flex items-center justify-between">
                      <span className="font-medium">{dayText(at.date)} · Pixel & AOI outputs</span>
                      <Badge tone={changeTone(at.change_percent) === "bad" ? "bad" : changeTone(at.change_percent) === "warn" ? "warn" : changeTone(at.change_percent) === "ok" ? "ok" : "neutral"} icon={false}>{changeText(at.change_percent)}</Badge>
                    </div>
                    <div className="grid grid-cols-3 gap-2 text-center">
                      <div><p className="text-muted-foreground">Median</p><p className="font-semibold tabular-nums">{radianceText(at.median)}</p></div>
                      <div><p className="text-muted-foreground">P90</p><p className="font-semibold tabular-nums">{radianceText(at.p90)}</p></div>
                      <div><p className="text-muted-foreground">Total sum</p><p className="font-semibold tabular-nums">{radianceText(at.sum)}</p></div>
                    </div>
                    <p className="text-[11px] tabular-nums text-muted-foreground">
                      Valid pixels: {at.observed_cells.toLocaleString("en-US")} / {at.total_cells.toLocaleString("en-US")} ({at.observed_percent.toFixed(1)}%)
                    </p>
                    <div className="flex h-2 overflow-hidden rounded-full bg-muted" role="img" aria-label="Share of lit cells by brightness class">
                      {classShares(at).map((c) => <span key={c.key} style={{ width: `${c.share}%`, background: CLASS_COLOUR[c.key] }} title={`${CLASS_LABEL[c.key]}: ${c.share}%`} />)}
                    </div>
                  </div>
                )}
                <ManualTrendEditor targetKey={loaded.targetKey} label={loaded.label} defaultDate={at?.date ?? last} defaultBaseline={at?.mean ?? null} onChange={setManualTrend} />
                {loaded.geom && pts.length > 0 && (
                  <div className="flex items-center justify-between gap-2 text-xs">
                    <span className="font-medium text-muted-foreground">Daily pixel/AOI values ({pts.length})</span>
                    <div className="flex items-center gap-1">
                      <button type="button" onClick={() => void downloadAoiDailyExport(loaded.geom!, "csv", loaded.label)} className="inline-flex items-center gap-1 rounded border px-2 py-0.5 hover:bg-accent"><Download className="h-3 w-3" aria-hidden="true" />CSV</button>
                      <button type="button" onClick={() => void downloadAoiDailyExport(loaded.geom!, "xlsx", loaded.label)} className="inline-flex items-center gap-1 rounded border px-2 py-0.5 hover:bg-accent"><Download className="h-3 w-3" aria-hidden="true" />Excel</button>
                    </div>
                  </div>
                )}
                <div className="rounded-lg border p-2 text-xs">
                  <div className="max-h-56 overflow-auto">
                    <table className="w-full text-xs">
                      <thead><tr><th className="py-1 text-start">Night</th><th className="py-1 text-end">Mean</th><th className="py-1 text-end">Median</th><th className="py-1 text-end">Peak</th><th className="py-1 text-end">Valid px</th><th className="py-1 text-end">Seen</th></tr></thead>
                      <tbody>{[...pts].reverse().map((p) => (
                        <tr key={p.date} className={`cursor-pointer border-t hover:bg-accent ${p.date === n.date ? "bg-accent/60" : ""}`} onClick={() => setNightDate(p.date)}>
                          <td className="whitespace-nowrap py-1 tabular-nums">{dayText(p.date)}</td>
                          <td className="py-1 text-end tabular-nums">{radianceText(p.mean)}</td>
                          <td className="py-1 text-end tabular-nums">{radianceText(p.median)}</td>
                          <td className="py-1 text-end tabular-nums">{radianceText(p.max)}</td>
                          <td className="py-1 text-end tabular-nums">{p.observed_cells}</td>
                          <td className="py-1 text-end tabular-nums">{p.observed_percent.toFixed(0)}%</td>
                        </tr>
                      ))}</tbody>
                    </table>
                  </div>
                </div>
              </div>
            )}
          </>)}
        {!loading && !loaded && (
          <div className="flex min-h-48 items-center justify-center rounded-xl border border-dashed border-border p-8 text-center">
            <div className="max-w-xs"><MapPin className="mx-auto h-6 w-6 text-muted-foreground" aria-hidden="true" /><p className="mt-2 text-sm font-semibold">{region ? `Ready to analyse ${region.name}` : "Pick a region to see its trend"}</p>
              <p className="mt-1 text-xs text-muted-foreground">{region ? "Press “Show trend” to chart its light over the selected dates." : "Set a date range and choose a region, then show the trend."}</p></div>
          </div>)}
      </div>
    </div>
  );
}
