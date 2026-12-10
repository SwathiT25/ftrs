/** RGB composite: three nights of a region in one picture, so a change between them shows as colour; or how much each cell changed.
 *  Sets of nights: sliding (neighbouring nights), random (seeded), or any three the person chooses (the first is red, the second green, the third blue).
 *  Files to keep: a titled PNG (axes, legend, coverage), GeoTIFFs for QGIS, and a contact sheet of all the sets. */
import { useEffect, useMemo, useRef, useState } from "react";
import { Crosshair, Download, Grid2x2, Palette, Pause, Pencil, Play, SkipBack, SkipForward } from "lucide-react";
import type maplibregl from "maplibre-gl";
import { Button, Dialog, DialogContent, DialogDescription, DialogHeader, DialogTitle } from "@geoint/ui";
import type { RailPanelProps } from "@app/modules/types";
import { ErrorNote, Spinner, useLoad } from "@app/admin/ui";
import { downloadAreaRgb, fetchAreaPlan, fetchAreaRgb, fetchRegions, fetchRgb, fetchRgbPlan, rgbExportUrl, rgbSheetUrl, type RgbPlan, type RgbResult } from "./api";
import { useDrawPolygon } from "./useDrawPolygon";
import { PanelShell } from "./PanelShell";
import { clearClip, showClip } from "./layers";
import { dayText } from "./logic";
import { useNightState } from "./night-state";
import { polygonBounds, setHighlight } from "./highlight";
import { useMapInstance } from "../borders/useMapInstance";
import { pickProblem, setsFor, startPick, SWATCH, withPick, type RgbMode } from "./rgb-logic";

type Source = "region" | "area" | "pixel";
const MODES: [RgbMode, string][] = [["choose", "T-2 / T-1 / T (Manual)"], ["sliding", "Neighbouring nights"], ["random", "Random sets"]];

export default function NightRgbPanel({ mapControllerRef, onClose }: RailPanelProps) {
  const map = useMapInstance(mapControllerRef);
  const nightState = useNightState();
  const regions = useLoad(fetchRegions, [], 0);
  const [rid, setRid] = useState<number | null>(null);
  const [source, setSource] = useState<Source>("region");
  const [flyTo, setFlyTo] = useState(false);                                     // go to a region only once the person has picked one (not when the panel opens)
  const [area, setArea] = useState<GeoJSON.Polygon | GeoJSON.Point | null>(null);   // the polygon or pixel point the person picked
  const [pickingPixel, setPickingPixel] = useState(false);
  const [applied, setApplied] = useState<string[] | null>(null);                   // the three nights asked for on a drawn area (made only when "Make composite" is pressed)
  const [mode, setMode] = useState<RgbMode>("choose");
  const [picked, setPicked] = useState<string[]>([]);
  const [i, setI] = useState(-1);
  const [view, setView] = useState<"rgb" | "change">("rgb");
  const [playing, setPlaying] = useState(false);
  const [sheet, setSheet] = useState(false);
  const [smooth, setSmooth] = useState(1);                       // cells of smoothing (0 = off): calms the cell-to-cell speckle between nights
  const [minCovPct, setMinCovPct] = useState(40);
  const [medianFilter, setMedianFilter] = useState(false);
  const [res, setRes] = useState<RgbResult | null>(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<unknown>(null);
  const seq = useRef(0);
  const list = regions.data ?? [];
  const id = rid ?? list[0]?.region_id ?? null;
  const fromArea = source !== "region";
  const plan = useLoad<(Omit<RgbPlan, "region_id"> & { region_id?: number }) | null>(
    () => (fromArea ? (area ? fetchAreaPlan(area, 0.25, minCovPct / 100) : Promise.resolve(null)) : id ? fetchRgbPlan(id, minCovPct / 100) : Promise.resolve(null)),
    [fromArea, id, area, minCovPct],
    0,
  );
  const region = list.find((r) => r.region_id === id);
  const draw = useDrawPolygon(map, (polygon) => { setArea(polygon); setApplied(null); setHighlight(polygon); });
  useEffect(() => {
    if (!pickingPixel || !map) return;
    map.getCanvas().style.cursor = "crosshair";
    const onClick = (e: maplibregl.MapMouseEvent) => {
      setArea({ type: "Point", coordinates: [e.lngLat.lng, e.lngLat.lat] });
      setApplied(null);
      setPickingPixel(false);
      map.getCanvas().style.cursor = "";
    };
    map.once("click", onClick);
    return () => { map.off("click", onClick); map.getCanvas().style.cursor = ""; };
  }, [pickingPixel, map]);
  const switchSource = (next: Source) => { setSource(next); setPlaying(false); setApplied(null); setArea(null); setPickingPixel(false); if (draw.drawing) draw.cancel(); setMode("choose"); };
  // going to the region (and outlining it) when it is picked, so the composite is where the person is looking
  useEffect(() => { if (flyTo && !fromArea && region && map) { setHighlight(region.geometry); map.fitBounds(polygonBounds(region.geometry), { padding: 60, duration: 800, maxZoom: 11 }); } }, [region?.region_id, map, fromArea, flyTo]);   // eslint-disable-line react-hooks/exhaustive-deps
  const sets = useMemo(() => (fromArea ? (applied ? [applied] : []) : setsFor(mode, plan.data, picked)), [fromArea, applied, mode, plan.data, picked]);
  const keepOrder = mode === "choose" || fromArea;
  useEffect(() => { setPicked(startPick(plan.data, nightState.date)); }, [plan.data, nightState.date]);
  useEffect(() => { setI(sets.length ? sets.length - 1 : -1); setRes(null); clearClip("rgb"); }, [sets]);
  const t = i >= 0 ? sets[i] ?? null : null;
  useEffect(() => {
    if (!t || (fromArea ? !area : !id)) return;
    const mine = ++seq.current;
    setBusy(true); setError(null);
    (fromArea ? fetchAreaRgb(area as GeoJSON.Polygon | GeoJSON.Point, t, view, smooth, 0.25, medianFilter) : fetchRgb(id as number, t, view, keepOrder, smooth, medianFilter)).then((r) => { if (mine !== seq.current) return; setRes(r); showClip("rgb", `${view === "rgb" ? "RGB composite" : "Change intensity"} (${source === "pixel" ? "picked pixel" : fromArea ? "drawn area" : plan.data?.name ?? ""})`, r.token, r.coordinates); })
      .catch((e) => { if (mine === seq.current) { setError(e); setRes(null); clearClip("rgb"); } }).finally(() => { if (mine === seq.current) setBusy(false); });
  }, [id, fromArea, area, t?.join(","), view, keepOrder, smooth, medianFilter]);                                                                                    // eslint-disable-line react-hooks/exhaustive-deps
  useEffect(() => {
    if (!playing) return;
    const timer = window.setInterval(() => setI((x) => (x + 1 >= sets.length ? (setPlaying(false), x) : x + 1)), 2500);
    return () => window.clearInterval(timer);
  }, [playing, sets.length]);
  useEffect(() => () => clearClip("rgb"), []);
  const usable = plan.data?.usable ?? [];
  const problem = mode === "choose" || fromArea ? pickProblem(picked) : "";
  const [saving, setSaving] = useState("");
  const saveArea = async (f: "png" | "tif" | "stack") => { if (!area || !t) return; setSaving(f); try { await downloadAreaRgb(area, t, view, smooth, f); } catch (e) { setError(e); } finally { setSaving(""); } };
  const areaFiles = fromArea && area && t ? (["png", "tif", "stack"] as const).map((f) => ({ f, label: f === "png" ? "Picture (PNG)" : f === "tif" ? "GeoTIFF" : "Nights stack" })) : [];
  const files = !fromArea && id && t ? (["png", "tif", "stack"] as const).map((f) => ({ f, href: rgbExportUrl(id, t, view, f, keepOrder, smooth), label: f === "png" ? "Picture (PNG)" : f === "tif" ? "GeoTIFF" : "Nights stack" })) : [];
  const hasSets = fromArea ? usable.length >= 3 : (mode === "sliding" ? plan.data?.triplets.length : mode === "random" ? plan.data?.random?.length : usable.length >= 3) ? true : false;

  return (
    <PanelShell id="rgb" title="RGB composite" icon={<Palette className="h-[18px] w-[18px]" aria-hidden="true" />} onClose={onClose}>
      <p className="text-xs text-muted-foreground">Three nights go into one picture: the first in red, the second in green, the third in blue. Equal light on all three is grey or white; a change shows as colour. The picture is a layer on the map.</p>
      <div className="flex gap-1 text-xs" role="group" aria-label="Where">
        {([["region", "A region"], ["area", "Draw an area"], ["pixel", "Pick pixel"]] as const).map(([k, l]) => <button key={k} type="button" aria-pressed={source === k} onClick={() => switchSource(k)} className={`rounded-full border px-2.5 py-0.5 ${source === k ? "bg-primary text-primary-foreground" : "hover:bg-accent"}`}>{l}</button>)}
      </div>
      {source === "region" ? (
        <label className="block text-xs">Region
          <select aria-label="Region" className="mt-1 h-8 w-full rounded-md border bg-background px-2" value={id ?? ""} onChange={(e) => { setRid(Number(e.target.value)); setFlyTo(true); setPlaying(false); }}>{list.map((r) => <option key={r.region_id} value={r.region_id}>{r.name}</option>)}</select>
        </label>
      ) : source === "area" ? (
        <div className="space-y-1.5 rounded-md border p-2">
          <div className="flex items-center gap-2">
            <Button size="sm" variant={draw.drawing ? "secondary" : "outline"} className="h-7 text-xs" onClick={() => (draw.drawing ? draw.cancel() : draw.start())}><Pencil className="me-1 h-3 w-3" aria-hidden="true" />{draw.drawing ? "Cancel" : area?.type === "Polygon" ? "Draw again" : "Draw an area"}</Button>
            {area?.type === "Polygon" && <span className="text-xs text-muted-foreground">{area.coordinates[0].length - 1} corners</span>}
          </div>
          {draw.drawing && <p className="rounded-md border border-amber-500/40 bg-amber-500/10 p-2 text-xs" role="status">Click the corners on the map. Double-click or press Enter to finish, Esc to cancel.</p>}
          {!area && !draw.drawing && <p className="text-xs text-muted-foreground">Draw the area you want to compare, then choose three nights.</p>}
        </div>
      ) : (
        <div className="space-y-1.5 rounded-md border p-2">
          <div className="flex items-center gap-2">
            <Button size="sm" variant={pickingPixel ? "secondary" : "outline"} className="h-7 text-xs" onClick={() => setPickingPixel((v) => !v)}><Crosshair className="me-1 h-3 w-3" aria-hidden="true" />{pickingPixel ? "Cancel" : area?.type === "Point" ? "Pick another pixel" : "Click pixel on map"}</Button>
            {area?.type === "Point" && <span className="text-xs tabular-nums text-muted-foreground">{area.coordinates[1].toFixed(3)}°, {area.coordinates[0].toFixed(3)}°</span>}
          </div>
          {pickingPixel && <p className="rounded-md border border-amber-500/40 bg-amber-500/10 p-2 text-xs" role="status">Click any spot on the map to sample that pixel.</p>}
          {!area && !pickingPixel && <p className="text-xs text-muted-foreground">Click a pixel on the map, then choose three nights.</p>}
        </div>)}
      {!fromArea && <div className="flex flex-wrap gap-1 text-xs" role="group" aria-label="Which nights">
        {MODES.map(([m, l]) => <button key={m} type="button" aria-pressed={mode === m} onClick={() => { setMode(m); setPlaying(false); }} className={`rounded-full border px-2.5 py-0.5 ${mode === m ? "bg-primary text-primary-foreground" : "hover:bg-accent"}`}>{l}</button>)}
      </div>}
      <ErrorNote error={regions.error ?? plan.error ?? error} />
      {plan.loading && !plan.data && <Spinner />}
      {plan.data && !hasSets && <p className="rounded-md border border-dashed p-2 text-xs text-muted-foreground">{mode === "random" ? "Not enough nights for random sets: at least four nights are needed." : `Not enough nights with light over ${plan.data.name}: at least three nights, each with ${Math.round(plan.data.min_coverage * 100)}% of the region seen.`}</p>}
      {(mode === "choose" || fromArea) && usable.length >= 3 && (fromArea ? !!area : true) && (
        <div className="space-y-1.5 rounded-md border p-2">
          <div className="flex items-center justify-between text-[11px] text-muted-foreground">
            <span>Band temporal assignment</span>
            <button type="button" onClick={() => setPicked(startPick(plan.data, nightState.date))} className="text-primary hover:underline">Reset to T-2 / T-1 / T</button>
          </div>
          {([
            { tag: "1st · Blue", hint: "T - 2 days", k: 2, cls: "w-20 text-blue-400" },
            { tag: "2nd · Green", hint: "T - 1 day", k: 1, cls: "w-20 text-green-500" },
            { tag: "3rd · Red", hint: "Current (T)", k: 0, cls: "w-20 text-red-500" },
          ] as const).map(({ tag, hint, k, cls }) => (
            <label key={tag} className="flex items-center gap-2 text-xs" title={hint}>
              <b className={cls}>{tag}</b>
              <select aria-label={`${tag} night`} className="h-7 flex-1 rounded-md border bg-background px-2" value={picked[k] ?? ""} onChange={(e) => setPicked(withPick(picked, k, e.target.value))}>
                {usable.map((d) => <option key={d} value={d}>{dayText(d)}</option>)}
              </select>
            </label>))}
          {problem && <p className="text-xs text-destructive" role="alert">{problem}</p>}
          {fromArea && <Button size="sm" className="h-7 text-xs" disabled={!!problem || busy} onClick={() => setApplied([...picked])}>{busy ? "Drawing…" : applied ? "Make it again" : "Make composite"}</Button>}
        </div>)}
      <div className="space-y-1.5 rounded-md border p-2 text-xs">
        <label className="flex items-center gap-2">
          <span className="shrink-0 text-muted-foreground">Valid pixel threshold</span>
          <input type="range" min={10} max={90} step={5} value={minCovPct} onChange={(e) => setMinCovPct(Number(e.target.value))} className="min-w-0 flex-1 accent-cyan-400" />
          <span className="w-10 text-end tabular-nums">{minCovPct}%</span>
        </label>
        <label className="flex items-center gap-2">
          <input type="checkbox" checked={medianFilter} onChange={(e) => setMedianFilter(e.target.checked)} />
          <span>Apply 3×3 median filter (swath denoising)</span>
        </label>
      </div>
      {t && (
        <>
          {mode !== "choose" && !fromArea && (
            <div className="space-y-2 rounded-md border p-2">
              <div className="flex items-center gap-1.5">
                <Button size="icon" variant="outline" className="h-7 w-7" aria-label="Earlier nights" disabled={i <= 0} onClick={() => setI(i - 1)}><SkipBack className="h-3.5 w-3.5" /></Button>
                <Button size="icon" variant={playing ? "secondary" : "outline"} className="h-7 w-7" aria-label={playing ? "Pause" : "Play"} aria-pressed={playing} onClick={() => setPlaying(!playing)}>{playing ? <Pause className="h-3.5 w-3.5" /> : <Play className="h-3.5 w-3.5" />}</Button>
                <Button size="icon" variant="outline" className="h-7 w-7" aria-label="Later nights" disabled={i >= sets.length - 1} onClick={() => setI(i + 1)}><SkipForward className="h-3.5 w-3.5" /></Button>
                <span className="ms-auto text-xs tabular-nums">{i + 1} / {sets.length}</span>
              </div>
              <input type="range" aria-label="Which three nights" className="w-full accent-[hsl(var(--primary))]" min={0} max={sets.length - 1} value={i} onChange={(e) => setI(Number(e.target.value))} />
            </div>)}
          <p className="text-xs"><b className="text-red-500">R</b> {dayText(t[0])} · <b className="text-green-500">G</b> {dayText(t[1])} · <b className="text-blue-400">B</b> {dayText(t[2])}</p>
          <div className="flex items-center gap-1 text-xs" role="group" aria-label="View">
            {([["rgb", "RGB composite"], ["change", "Change intensity"]] as const).map(([v, l]) => <button key={v} type="button" aria-pressed={view === v} onClick={() => setView(v)} className={`rounded-full border px-2.5 py-0.5 ${view === v ? "bg-primary text-primary-foreground" : "hover:bg-accent"}`}>{l}</button>)}
            {(busy || nightState.loadingLayer) && <span className="ms-auto"><Spinner label={nightState.loadingLayer || "Rendering composite…"} /></span>}
          </div>
          <label className="flex items-center gap-2 text-xs" title="Averages each night over its neighbouring cells (only cells that had data), so the colours show real change and not cell-to-cell speckle. It adds no light anywhere.">
            <span className="shrink-0">Smoothing</span>
            <input type="range" aria-label="Smoothing" className="min-w-0 flex-1 accent-[hsl(var(--primary))]" min={0} max={3} step={0.5} value={smooth} onChange={(e) => setSmooth(Number(e.target.value))} />
            <span className="w-14 shrink-0 text-end tabular-nums text-muted-foreground">{smooth === 0 ? "off" : `${smooth} cell${smooth === 1 ? "" : "s"}`}</span>
          </label>
          {res && view === "rgb" && <ul className="space-y-1 text-xs">{res.legend.map(([k, v], n) => <li key={k} className="flex items-start gap-2"><span className="mt-1 h-2.5 w-4 shrink-0 rounded-sm border border-border" style={{ background: SWATCH[n] }} /><span><b>{k}</b>: {v}</span></li>)}</ul>}
          {res && view === "change" && <p className="text-xs text-muted-foreground">Brighter colours mean the light of that cell changed more between the three nights; black is no change (or no light).</p>}
          {res?.coverage && <p className="text-[11px] text-muted-foreground">Share of the region seen: {res.coverage.map((c, n) => `${["R", "G", "B"][n]} ${Math.round(c * 100)}%`).join(" · ")}</p>}
          <div className="space-y-1.5 rounded-md border p-2">
            <p className="text-xs font-medium">Keep it</p>
            <div className="flex flex-wrap gap-1.5">
              {files.map((x) => <a key={x.f} href={x.href} download className="inline-flex items-center gap-1 rounded-md border px-2 py-1 text-xs hover:bg-accent" title={x.f === "png" ? "A titled picture with longitude / latitude and the legend" : x.f === "tif" ? "The picture as a GeoTIFF (QGIS)" : "The three nights as log10 radiance bands (QGIS)"}><Download className="h-3.5 w-3.5" aria-hidden="true" />{x.label}</a>)}
              {areaFiles.map((x) => <Button key={x.f} size="sm" variant="outline" className="h-7 text-xs" disabled={saving !== ""} onClick={() => void saveArea(x.f)}><Download className="me-1 h-3.5 w-3.5" aria-hidden="true" />{saving === x.f ? "Making…" : x.label}</Button>)}
              {!fromArea && mode !== "choose" && <Button size="sm" variant="outline" className="h-7 text-xs" onClick={() => setSheet(true)}><Grid2x2 className="me-1 h-3.5 w-3.5" aria-hidden="true" />Contact sheet</Button>}
            </div>
          </div>
          <p className="text-[11px] text-muted-foreground">One stretch is used for all three nights, so colours compare fairly. The picture is in the Layers list as “{view === "rgb" ? "RGB composite" : "Change intensity"}”.</p>
        </>)}
      {sheet && id && (
        <Dialog open onOpenChange={(o) => !o && setSheet(false)}>
          <DialogContent className="max-w-5xl">
            <DialogHeader><DialogTitle>Contact sheet · {plan.data?.name}</DialogTitle><DialogDescription>{mode === "random" ? "The random sets" : "The sets of neighbouring nights"} side by side, each captioned with its three nights.</DialogDescription></DialogHeader>
            <div className="max-h-[70vh] overflow-auto rounded-md border bg-black"><img alt="Contact sheet of RGB composites" src={rgbSheetUrl(id, mode === "random" ? "random" : "sliding", view, smooth)} className="w-full" /></div>
            <div className="flex justify-end gap-2"><a className="inline-flex items-center gap-1 rounded-md border px-3 py-1.5 text-sm hover:bg-accent" href={rgbSheetUrl(id, mode === "random" ? "random" : "sliding", view, smooth)} download={`contact_sheet_${plan.data?.name ?? "region"}.png`}><Download className="h-4 w-4" aria-hidden="true" />Download</a></div>
          </DialogContent>
        </Dialog>)}
    </PanelShell>
  );
}
