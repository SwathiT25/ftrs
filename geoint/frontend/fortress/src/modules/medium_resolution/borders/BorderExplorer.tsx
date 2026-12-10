import { useEffect, useMemo, useRef, useState } from "react";
import type maplibregl from "maplibre-gl";
import { Button, Input } from "@geoint/ui";
import { Check, Crosshair, Eraser, Minus, Plus, Rocket, Square } from "lucide-react";
import { Tabs, useDebounced } from "@app/admin/ui";
import { borderColor, choiceLabel, DEFAULT_SIDE_TILES, fmt, getBorderLines, getBorders, getBorderStates, getCoverage, pairId, PART_COLORS, type BorderCoverage, type BorderSegment, type LatLon, type LineCollection, type RegionShape, type StateInfo, type TargetCollection } from "../../../lib/borders";
import { runsToPolygons } from "../../../lib/tilemath";
import { useBorderLayers } from "./useBorderLayers";

/** Where the explorer reads the borders from: the Border scan's own routes by default; night light passes its own read-only copies. */
export interface BorderClient { getBorders: typeof getBorders; getBorderStates: typeof getBorderStates; getBorderLines: typeof getBorderLines; getCoverage: typeof getCoverage }
const BORDER_SCAN_CLIENT: BorderClient = { getBorders, getBorderStates, getBorderLines, getCoverage };

export interface CorridorSettings { codes: string[] | null; indiaN: number; foreignN: number; indiaKm?: number; foreignKm?: number; block: number; states?: string[]; segment?: BorderSegment | null; region?: RegionShape | null }

/** Which part of the chosen borders is scanned: all of it, the part in chosen states, or the stretch between two clicked points. */
type Part = "border" | "states" | "points";
const EMPTY_LINES: LineCollection = { type: "FeatureCollection", features: [] };
const PART_TABS: { id: Part; label: string }[] = [{ id: "border", label: "Whole border" }, { id: "states", label: "By state" }, { id: "points", label: "Two points" }];

const clampN = (v: string) => Math.max(0, Math.min(500, Math.floor(Number(v) || 0)));
const clampKm = (v: string) => Math.max(0, Math.min(500, Math.round((Number(v) || 0) * 100) / 100));

function Stepper({ label, value, onChange, hint, exactKm }: { label: string; value: string; onChange: (v: string) => void; hint: string; exactKm?: boolean }) {
  // tiles: whole numbers, one step = one tile. Exact km: any distance (0.5, 1, 2.5 …), one step = 0.5 km, measured on the ground, not in tiles.
  const n = exactKm ? clampKm(value) : clampN(value);
  const step = exactKm ? 0.5 : 1;
  const set = (v: number) => onChange(String(Math.round(v * 10) / 10));
  return (
    <div className="space-y-1">
      <div className="flex items-baseline justify-between text-xs"><span className="font-medium">{label}</span><span className="text-muted-foreground">{hint}</span></div>
      <div className="flex items-center gap-1">
        <Button type="button" size="icon" variant="outline" className="h-8 w-8" aria-label={exactKm ? `Remove ${step} km` : `Remove one ${label.toLowerCase()} tile`} disabled={n <= 0} onClick={() => set(Math.max(0, n - step))}><Minus className="h-3.5 w-3.5" /></Button>
        <Input type="number" min={0} max={500} step={exactKm ? 0.1 : 1} inputMode="decimal" className="h-8 text-center" aria-label={label} value={value} onChange={(e) => onChange(e.target.value)} />
        <Button type="button" size="icon" variant="outline" className="h-8 w-8" aria-label={exactKm ? `Add ${step} km` : `Add one ${label.toLowerCase()} tile`} disabled={n >= 500} onClick={() => set(Math.min(500, n + step))}><Plus className="h-3.5 w-3.5" /></Button>
      </div>
    </div>
  );
}

function Toggle({ checked, onChange, label, swatch }: { checked: boolean; onChange: (v: boolean) => void; label: string; swatch?: string }) {
  return (
    <label className="flex cursor-pointer items-center gap-2 py-1 text-sm">
      <input type="checkbox" className="h-4 w-4 accent-[hsl(var(--primary))]" checked={checked} onChange={(e) => onChange(e.target.checked)} />
      {swatch && <i className="inline-block h-2.5 w-2.5 rounded-sm" style={{ background: swatch }} aria-hidden="true" />}
      <span>{label}</span>
    </label>
  );
}

function bboxOf(lines: LineCollection, codes?: ReadonlySet<string> | null): [[number, number], [number, number]] | null {
  let w = 180, s = 90, e = -180, n = -90;
  const visit = (c: unknown): void => {
    if (Array.isArray(c) && typeof c[0] === "number") { w = Math.min(w, c[0]); e = Math.max(e, c[0]); s = Math.min(s, c[1] as number); n = Math.max(n, c[1] as number); } else if (Array.isArray(c)) c.forEach(visit);
  };
  for (const f of lines.features) if (!codes || codes.size === 0 || codes.has(f.properties.CODE)) visit(f.geometry.coordinates);
  return w > e ? null : [[w, s], [e, n]];
}

/**
 * The border scan explorer, the interactive version of the original Border Atlas: pick the borders, set the tiles on the India
 * and other side, see the corridor on the map with its counts, and turn the view into a scan operation.
 */
export function BorderExplorer({ map, targets, onCreate, actionLabel = "Set up a scan for this corridor", boxLabel = "Scan the box between them", busy = false, client = BORDER_SCAN_CLIENT, exactKm = false }: { map: maplibregl.Map | null; targets: TargetCollection | null; onCreate: (settings: CorridorSettings) => void; actionLabel?: string; boxLabel?: string; busy?: boolean; client?: BorderClient; exactKm?: boolean }) {
  const [lines, setLines] = useState<LineCollection | null>(null);
  const [overview, setOverview] = useState<{ code: string; country: string; border_tiles: number }[]>([]);
  const [error, setError] = useState<string | null>(null);
  // Nothing is selected until the operator chooses a border. This prevents a
  // new corridor from silently including every country by default.
  const [selected, setSelected] = useState<Set<string>>(new Set());
  const [indiaN, setIndiaN] = useState(exactKm ? "1" : String(DEFAULT_SIDE_TILES));
  const [foreignN, setForeignN] = useState(exactKm ? "1" : String(DEFAULT_SIDE_TILES));
  const [coverage, setCoverage] = useState<BorderCoverage | null>(null);
  const [counting, setCounting] = useState(false);
  const [show, setShow] = useState({ chevrons: true, glow: true, tiles: true, targets: true });
  const cache = useRef(new Map<string, BorderCoverage>());
  const [part, setPart] = useState<Part>("border");
  const [stateList, setStateList] = useState<StateInfo[]>([]);
  const [stateKeys, setStateKeys] = useState<Set<string>>(new Set());
  const [pts, setPts] = useState<{ a: LatLon | null; b: LatLon | null }>({ a: null, b: null });
  const partRef = useRef<Part>("border");
  partRef.current = part;

  useEffect(() => {
    let live = true;
    Promise.all([client.getBorderLines(), client.getBorders(), client.getBorderStates().catch(() => [] as StateInfo[])]).then(([l, o, st]) => { if (live) { setLines(l); setOverview(o.borders); setStateList(st); } }, (e: unknown) => live && setError(e instanceof Error ? e.message : "Could not load the borders"));
    return () => { live = false; };
  }, []);

  const allCodes = useMemo(() => overview.map((b) => b.code), [overview]);
  const chosen = useMemo(() => [...selected].sort(), [selected]);
  // The request is kept as one string, so the debounce, the cache and the call always agree.
  const statesArr = useMemo(() => (part === "states" ? [...stateKeys].sort() : []), [part, stateKeys]);
  const segment: BorderSegment | null = part === "points" && pts.a && pts.b ? { a: pts.a, b: pts.b, code: chosen.length === 1 ? chosen[0] : null } : null;
  // Nothing is scanned until something is chosen: a country, a state, or two points.
  const ready = part === "points" ? !!segment : part === "states" ? statesArr.length > 0 : chosen.length > 0;
  const key = useDebounced(JSON.stringify({ chosen: part === "states" ? [] : chosen, i: exactKm ? clampKm(indiaN) : clampN(indiaN), f: exactKm ? clampKm(foreignN) : clampN(foreignN), states: statesArr, segment }), 350);

  useEffect(() => {
    if (!overview.length) return;
    if (!ready) { setCoverage(null); setCounting(false); return; }
    const hit = cache.current.get(key);
    if (hit) { setCoverage(hit); setError(null); return; }
    let live = true;
    setCounting(true);
    setCoverage(null);                 // never leave the previous pick drawn while the new one is being counted
    const q = JSON.parse(key) as { chosen: string[]; i: number; f: number; states: string[]; segment: BorderSegment | null };
    client.getCoverage({ codes: q.chosen.length ? q.chosen : null, ...(exactKm ? { india_km: q.i, foreign_km: q.f } : { india_n: q.i, foreign_n: q.f }), ...(q.segment ? { segment: q.segment } : q.states.length ? { states: q.states } : {}) }).then(
      (c) => { cache.current.set(key, c); if (cache.current.size > 12) cache.current.delete(cache.current.keys().next().value as string); if (live) { setCoverage(c); setError(null); } },
      (e: unknown) => { if (live) { setCoverage(null); setError(e instanceof Error ? e.message : "Could not count the tiles"); } },
    ).finally(() => live && setCounting(false));
    return () => { live = false; };
  }, [key, overview.length, ready, exactKm]);

  const tileRuns = useMemo(() => {
    if (!coverage || exactKm) return null;
    const part = (name: "border" | "india" | "foreign") => Object.values(coverage.runs).flatMap((r) => r[name]);
    return { border: part("border"), india: part("india"), foreign: part("foreign") };
  }, [coverage]);
  const tiles = useMemo(() => {
    if (exactKm) {                                          // exact km: the corridor is drawn as its own outlines, not as tiles
      if (!coverage?.corridor) return null;
      const fc = (g: GeoJSON.Geometry | null | undefined): GeoJSON.FeatureCollection => ({ type: "FeatureCollection", features: g ? [{ type: "Feature", properties: {}, geometry: g }] : [] });
      return { border: fc(null), india: fc(coverage.corridor.india), foreign: fc(coverage.corridor.foreign) };
    }
    return tileRuns && { border: runsToPolygons(tileRuns.border), india: runsToPolygons(tileRuns.india), foreign: runsToPolygons(tileRuns.foreign) };
  }, [tileRuns, coverage, exactKm]);

  // No checks means the map is unfiltered and all borders remain visible.
  // Once a check is made, the selected set is used to highlight/filter the map.
  const selectedSet = selected.size ? selected : null;
  // Nothing picked: every border line is drawn. Something picked in "By state" / "Two points": only that border line (clipped by the server),
  // and nothing at all while it is being counted. In "Whole border": only the ticked countries.
  const scoped = (part === "states" && statesArr.length > 0) || (part === "points" && !!segment);
  const mapLines = scoped ? (coverage?.lines ?? EMPTY_LINES) : lines;
  useBorderLayers(map, { lines: mapLines, tiles, runs: tileRuns, selected: scoped ? null : part === "border" ? selectedSet : null, show, targets });

  // Hover shows a border name in the app's own popup style (themed, readable in light and dark).
  // Click on a line selects it (like the original atlas). Tile pointing is intentionally not enabled here.
  useEffect(() => {
    if (!map || !lines) return;
    let popup: maplibregl.Popup | null = null;
    let gl: { Popup: typeof maplibregl.Popup } | null = null;
    void import("maplibre-gl").then((m) => { gl = m.default; });
    const lineLayer = "fz-border-line";
    const show = (at: maplibregl.LngLat, text: string) => {
      if (!gl || !text) return;
      popup?.remove();
      popup = new gl.Popup({ closeButton: false, closeOnClick: false, offset: 8, className: "geoint-identify-popup" }).setLngLat(at).setText(text).addTo(map);
    };
    const hide = () => { map.getCanvas().style.cursor = ""; popup?.remove(); popup = null; };
    const overLine = (e: maplibregl.MapMouseEvent & { features?: maplibregl.MapGeoJSONFeature[] }) => {
      const f = e.features?.[0];
      if (!f) return;
      map.getCanvas().style.cursor = "pointer";
      show(e.lngLat, String(f.properties?.BORDER ?? "").replace("-", " — "));
    };
    const click = (e: maplibregl.MapMouseEvent & { features?: maplibregl.MapGeoJSONFeature[] }) => { if (partRef.current === "points") return; const c = e.features?.[0]?.properties?.CODE; if (c) setSelected(new Set([String(c)])); };
    map.on("mousemove", lineLayer, overLine); map.on("mouseleave", lineLayer, hide); map.on("click", lineLayer, click);
    return () => {
      map.off("mousemove", lineLayer, overLine); map.off("mouseleave", lineLayer, hide); map.off("click", lineLayer, click);
      popup?.remove();
    };
  }, [map, lines]);

  // Two points: the first click is A, the second B, a third starts again from A.
  useEffect(() => {
    if (!map || part !== "points") return;
    const pick = (e: maplibregl.MapMouseEvent) => {
      const at = { lat: Math.round(e.lngLat.lat * 1e5) / 1e5, lon: Math.round(e.lngLat.lng * 1e5) / 1e5 };
      setPts((p) => (!p.a || p.b ? { a: at, b: null } : { a: p.a, b: at }));
    };
    map.on("click", pick);
    map.getCanvas().style.cursor = "crosshair";
    return () => { map.off("click", pick); map.getCanvas().style.cursor = ""; };
  }, [map, part]);

  useEffect(() => {
    if (!map || part !== "points") return;
    let gone = false;
    const markers: maplibregl.Marker[] = [];
    void import("maplibre-gl").then((m) => {
      if (gone) return;
      (["a", "b"] as const).forEach((k) => { const p = pts[k]; if (p) markers.push(new m.default.Marker({ color: k === "a" ? "#2563eb" : "#dc2626" }).setLngLat([p.lon, p.lat]).addTo(map)); });
    });
    return () => { gone = true; markers.forEach((mk) => mk.remove()); };
  }, [map, part, pts]);

  const fit = (codes?: ReadonlySet<string> | null) => { const b = lines && bboxOf(lines, codes); if (map && b) map.fitBounds(b, { padding: 60, maxZoom: 8, duration: 700 }); };
  // After a pick, bring the map to it: the clipped state / two-point line, or the ticked countries.
  useEffect(() => { const b = coverage?.lines && bboxOf(coverage.lines); if (map && b && scoped) map.fitBounds(b, { padding: 70, maxZoom: 11, duration: 700 }); }, [coverage]);   // eslint-disable-line react-hooks/exhaustive-deps
  useEffect(() => { if (part === "border" && chosen.length) fit(selected); }, [chosen.join("+"), part]);   // eslint-disable-line react-hooks/exhaustive-deps
  const didFit = useRef(false);
  useEffect(() => { if (map && lines && !didFit.current) { didFit.current = true; fit(); } }, [map, lines]);   // eslint-disable-line react-hooks/exhaustive-deps

  const toggleCode = (code: string) => {
    const next = new Set(selected);
    if (next.has(code)) next.delete(code); else next.add(code);
    setSelected(next);
  };

  const stats = useMemo(() => {
    if (!coverage) return null;
    return coverage.total;
  }, [coverage]);
  const countryNames = chosen.map((c) => overview.find((b) => b.code === c)?.country ?? c).join(", ");
  const stateNames = statesArr.map((id) => choiceLabel(id, stateList)).join("; ");
  const names = part === "points" ? (coverage?.segment ? `${coverage.segment.country} border between your two points` : "Two points") : part === "states" ? (stateNames || "No state selected") : chosen.length ? countryNames : "No borders selected";
  const toggleChoice = (id: string) => { const next = new Set(stateKeys); if (next.has(id)) next.delete(id); else next.add(id); setStateKeys(next); };
  const toggleState = (st: StateInfo) => {          // the state row ticks (or unticks) all of its countries
    const ids = st.borders.map((b) => pairId(st.key, b.code));
    const next = new Set(stateKeys);
    if (ids.every((i) => next.has(i))) ids.forEach((i) => next.delete(i)); else ids.forEach((i) => next.add(i));
    setStateKeys(next);
  };
  const box = pts.a && pts.b && pts.a.lat !== pts.b.lat && pts.a.lon !== pts.b.lon
    ? { shape: "rectangle" as const, west: Math.min(pts.a.lon, pts.b.lon), east: Math.max(pts.a.lon, pts.b.lon), south: Math.max(-84, Math.min(pts.a.lat, pts.b.lat)), north: Math.min(84, Math.max(pts.a.lat, pts.b.lat)) }
    : null;

  return (
    <div className="space-y-4 text-sm" data-testid="border-explorer">
      {error && <p role="alert" className="rounded-md border border-destructive/40 bg-destructive/10 p-2 text-xs text-destructive">{error}</p>}

      <section aria-labelledby="fz-be-part" className="space-y-2">
        <h3 id="fz-be-part" className="text-xs font-semibold uppercase tracking-wide text-muted-foreground">Part of the border</h3>
        <Tabs<Part> label="Part of the border to scan" value={part} onChange={setPart} tabs={PART_TABS} />
        {part === "border" && <p className="text-xs text-muted-foreground">{chosen.length ? "Only the ticked countries are shown and counted." : "Nothing is ticked, so every border is shown. Tick a country below to see just its strip."}</p>}
        {part === "states" && (
          <div className="space-y-1">
            <p className="text-xs text-muted-foreground">Tick a state for all of its borders, or tick just the countries you want under it. Only those state borders are drawn and scanned. Nothing ticked shows every border.</p>
            {stateList.length === 0 && <p className="text-xs text-muted-foreground">Loading the border states…</p>}
            <ul className="grid grid-cols-1 gap-1.5" aria-label="Border states">
              {stateList.map((st) => {
                const ids = st.borders.map((b) => pairId(st.key, b.code));
                const count = ids.filter((i) => stateKeys.has(i)).length;
                const all = count === ids.length, some = count > 0 && !all;
                return (
                  <li key={st.key} className={`rounded-md border px-2 py-1.5 ${count ? "border-primary/60 bg-primary/5" : ""}`}>
                    <button type="button" aria-pressed={all} onClick={() => toggleState(st)} className="flex w-full items-center gap-2 text-left" title="Tick or untick all of this state's borders">
                      <span role="checkbox" aria-checked={all ? true : some ? "mixed" : false} className={`flex h-4 w-4 shrink-0 items-center justify-center rounded border ${count ? "border-primary bg-primary text-primary-foreground" : "border-muted-foreground/50 bg-background"}`}>{all ? <Check className="h-3 w-3" aria-hidden="true" /> : some ? <Minus className="h-3 w-3" aria-hidden="true" /> : null}</span>
                      <span className="min-w-0 flex-1 truncate font-medium">{st.name}</span>
                      <span className="w-14 text-right text-xs tabular-nums text-muted-foreground">{fmt(st.border_tiles)}</span>
                    </button>
                    <div className="mt-1 flex flex-wrap gap-1 pl-6">
                      {st.borders.map((b) => {
                        const id = pairId(st.key, b.code), on = stateKeys.has(id);
                        return (
                          <button key={id} type="button" aria-pressed={on} onClick={() => toggleChoice(id)} title={`${st.name} — ${b.country}: ${fmt(b.border_tiles)} border tiles`}
                            className={`flex items-center gap-1 rounded-full border px-2 py-0.5 text-xs transition ${on ? "border-primary bg-primary/15" : "opacity-70 hover:opacity-100 hover:bg-accent"}`}>
                            <span className="h-2 w-2 rounded-full" style={{ background: borderColor(b.code) }} aria-hidden="true" />{b.country}<span className="tabular-nums text-muted-foreground">{fmt(b.border_tiles)}</span>
                          </button>
                        );
                      })}
                    </div>
                  </li>
                );
              })}
            </ul>
            {stateKeys.size > 0 && <Button size="sm" variant="ghost" className="h-7 px-2 text-xs" onClick={() => setStateKeys(new Set())}><Eraser className="mr-1 h-3.5 w-3.5" aria-hidden="true" />Clear states</Button>}
          </div>
        )}
        {part === "points" && (
          <div className="space-y-1.5 text-xs" data-testid="border-points">
            <p className="text-muted-foreground">Click a first point near the border on the map, then a second. The stretch of border between them is scanned (each point is moved to the nearest border line; both must be on the same continuous piece). A third click starts again. Tick one country below to be sure which border is meant.</p>
            <p><span className="font-semibold text-blue-600">A</span> {pts.a ? `${pts.a.lat.toFixed(4)}, ${pts.a.lon.toFixed(4)}` : "— click the map"} · <span className="font-semibold text-red-600">B</span> {pts.b ? `${pts.b.lat.toFixed(4)}, ${pts.b.lon.toFixed(4)}` : "—"}</p>
            {coverage?.segment && <p data-testid="border-segment-info"><strong>{coverage.segment.country}</strong> border · about <strong>{fmt(coverage.segment.length_km, 1)} km</strong> · points were moved {coverage.segment.a.off_km} and {coverage.segment.b.off_km} km to the line</p>}
            <div className="flex flex-wrap gap-1">
              <Button size="sm" variant="ghost" className="h-7 px-2 text-xs" disabled={!pts.a} onClick={() => setPts({ a: null, b: null })}><Eraser className="mr-1 h-3.5 w-3.5" aria-hidden="true" />Clear points</Button>
              <Button size="sm" variant="ghost" className="h-7 px-2 text-xs" disabled={!box} title="Scan the whole rectangle between the two points instead of following the border" onClick={() => box && onCreate({ codes: null, indiaN: clampN(indiaN), foreignN: clampN(foreignN), block: 6, region: box })}><Square className="mr-1 h-3.5 w-3.5" aria-hidden="true" />{boxLabel}</Button>
            </div>
          </div>
        )}
      </section>

      {part !== "states" && <section aria-labelledby="fz-be-countries" className="space-y-2">
        <div className="flex items-center justify-between">
          <div>
            <h3 id="fz-be-countries" className="text-xs font-semibold uppercase tracking-wide text-muted-foreground">Borders</h3>
            <p className="mt-0.5 text-xs text-muted-foreground">{chosen.length} of {allCodes.length} selected</p>
          </div>
          <div className="flex gap-1">
            <Button size="sm" variant="ghost" className="h-7 px-2 text-xs" onClick={() => { setSelected(new Set(allCodes)); fit(new Set(allCodes)); }} disabled={!allCodes.length || chosen.length === allCodes.length}>Select all</Button>
            <Button size="sm" variant="ghost" className="h-7 px-2 text-xs" onClick={() => { setSelected(new Set()); fit(new Set()); }} disabled={!chosen.length}>Clear</Button>
            <Button size="sm" variant="ghost" className="h-7 px-2 text-xs" onClick={() => fit(selected)} disabled={!chosen.length} title="Zoom to the selected borders"><Crosshair className="h-3.5 w-3.5" aria-hidden="true" /></Button>
          </div>
        </div>
        <ul className="grid grid-cols-1 gap-1" aria-label="Filter by country">
          {overview.map((b) => {
            const on = selected.has(b.code);
            return (
              <li key={b.code}>
                <button type="button" aria-pressed={on} onClick={() => toggleCode(b.code)} onDoubleClick={() => { setSelected(new Set([b.code])); fit(new Set([b.code])); }}
                  className={`flex w-full items-center gap-2 rounded-md border px-2 py-1.5 text-left transition ${on ? "border-primary/60 bg-primary/10" : "opacity-50 hover:opacity-80"} hover:bg-accent`} title="Click to include or leave out; double-click to show only this border">
                  <span role="checkbox" aria-checked={on} className={`flex h-4 w-4 shrink-0 items-center justify-center rounded border ${on ? "border-primary bg-primary text-primary-foreground" : "border-muted-foreground/50 bg-background"}`}>
                    {on && <Check className="h-3 w-3" aria-hidden="true" />}
                  </span>
                  <span className="h-2.5 w-2.5 shrink-0 rounded-full" style={{ background: borderColor(b.code) }} aria-hidden="true" />
                  <span className="min-w-0 flex-1 truncate">{b.country}</span>
                  <span className="font-mono text-[10px] text-muted-foreground">{b.code}</span>
                  <span className="w-14 text-right text-xs tabular-nums text-muted-foreground">{fmt(b.border_tiles)}</span>
                </button>
              </li>
            );
          })}
        </ul>
      </section>}

      <section aria-labelledby="fz-be-tiles" className="space-y-2">
        <h3 id="fz-be-tiles" className="flex items-center justify-between text-xs font-semibold uppercase tracking-wide text-muted-foreground"><span>{exactKm ? "Distance from the border" : "256 × 256 tile coverage"}</span><em className="not-italic">{exactKm ? "km" : "Z15"}</em></h3>
        <Stepper label={exactKm ? "India side (km)" : "India-side tiles"} hint={exactKm ? `${clampKm(indiaN)} km from the border` : `${clampN(indiaN)} tiles from the border`} value={indiaN} onChange={setIndiaN} exactKm={exactKm} />
        <Stepper label={exactKm ? "Other country (km)" : "Other-country tiles"} hint={exactKm ? `${clampKm(foreignN)} km from the border` : `${clampN(foreignN)} tiles from the border`} value={foreignN} onChange={setForeignN} exactKm={exactKm} />
        {!exactKm && <p className="text-right text-xs text-muted-foreground">{clampN(indiaN)} + border + {clampN(foreignN)}</p>}
        <div className="flex flex-wrap gap-3 text-xs">
          {(exactKm ? ([["india", "India side"], ["foreign", "Other side"]] as const) : ([["border", "Border"], ["india", "India"], ["foreign", "Neighbour's side"]] as const)).map(([k, label]) => <span key={k} className="flex items-center gap-1"><i className="inline-block h-3 w-3 rounded-sm border" style={{ background: PART_COLORS[k].fill, borderColor: PART_COLORS[k].line }} aria-hidden="true" />{label}</span>)}
        </div>
        <div className="grid grid-cols-2 gap-2" aria-live="polite" aria-busy={counting}>
          {exactKm ? (
            ([["india", "India side (km²)"], ["foreign", "other side (km²)"]] as const).map(([k, label]) => (
              <div key={k} className="rounded-md border bg-card p-2"><div className="text-base font-semibold tabular-nums">{coverage?.km2 ? fmt(coverage.km2[k], 0) : "—"}</div><div className="text-[11px] text-muted-foreground">{label}</div></div>))
          ) : (
            ([["border_tiles", "border tiles"], ["india_tiles", "India-side tiles"], ["foreign_tiles", "other-side tiles"], ["total_tiles", "combined tiles"]] as const).map(([k, label]) => (
              <div key={k} className="rounded-md border bg-card p-2"><div className="text-base font-semibold tabular-nums">{stats ? fmt(stats[k]) : "—"}</div><div className="text-[11px] text-muted-foreground">{label}</div></div>)))}
          {exactKm
            ? <div className="col-span-2 rounded-md border bg-card p-2"><div className="text-base font-semibold tabular-nums">{coverage?.km2 ? fmt(coverage.km2.total, 0) : "—"} <span className="text-xs font-normal">km²</span></div><div className="text-[11px] text-muted-foreground">ground area of the corridor</div></div>
            : <div className="col-span-2 rounded-md border bg-card p-2"><div className="text-base font-semibold tabular-nums">{stats ? fmt(stats.area_km2, 1) : "—"} <span className="text-xs font-normal">km²</span></div><div className="text-[11px] text-muted-foreground">ground area covered</div></div>}
        </div>
        <p className="text-xs text-muted-foreground" data-testid="border-summary">{counting ? "Calculating the corridor…" : exactKm ? (coverage?.km2 ? `${names}: ${fmt(coverage.km2.total, 0)} km² within ${clampKm(indiaN)} km (India) and ${clampKm(foreignN)} km (other side) of the border` : "Pick a border to see its corridor.") : stats ? `${names}: ${fmt(stats.border_tiles)} border + ${fmt(stats.india_tiles)} India + ${fmt(stats.foreign_tiles)} other-country = ${fmt(stats.total_tiles)} tiles` : "Pick a border to see its tiles."}</p>
      </section>

      <section aria-labelledby="fz-be-display" className="space-y-1">
        <h3 id="fz-be-display" className="text-xs font-semibold uppercase tracking-wide text-muted-foreground">Map display</h3>
        <Toggle checked={show.chevrons} onChange={(v) => setShow({ ...show, chevrons: v })} label="Dual-side chevrons" />
        <Toggle checked={show.glow} onChange={(v) => setShow({ ...show, glow: v })} label="Boundary glow" />
        {!exactKm && <Toggle checked={show.tiles} onChange={(v) => setShow({ ...show, tiles: v })} label="Tile boxes (zoom in to see every tile)" />}
        {targets && <Toggle checked={show.targets} onChange={(v) => setShow({ ...show, targets: v })} label="Operation targets (green = queued before)" />}
      </section>

      <Button className="w-full" onClick={() => onCreate({ codes: chosen.length && !statesArr.length ? chosen : null, indiaN: exactKm ? 0 : clampN(indiaN), foreignN: exactKm ? 0 : clampN(foreignN), ...(exactKm ? { indiaKm: clampKm(indiaN), foreignKm: clampKm(foreignN) } : {}), block: 6, ...(segment ? { segment } : statesArr.length ? { states: statesArr } : {}) })} disabled={(!stats && !coverage) || !ready || busy}>
        <Rocket className="mr-2 h-4 w-4" aria-hidden="true" />{actionLabel}
      </Button>
      {!ready && <p className="text-center text-xs text-muted-foreground">{part === "states" ? "Tick a state (or one of its countries) first." : part === "points" ? "Click two points near the border first." : "Tick a country first."}</p>}
    </div>
  );
}
