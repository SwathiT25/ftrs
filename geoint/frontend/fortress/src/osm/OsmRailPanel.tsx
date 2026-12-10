import { useCallback, useEffect, useMemo, useRef, useState, type PointerEvent as ReactPointerEvent } from "react";
import maplibregl from "maplibre-gl";
import { Button, DropdownMenu, DropdownMenuContent, DropdownMenuItem, DropdownMenuLabel, DropdownMenuTrigger, Input } from "@geoint/ui";
import { Activity, ArrowLeft, Bell, Crosshair, Download, Eraser, GitCompare, Maximize2, PanelBottomOpen, Plus, RefreshCw, ScanSearch, Table2, X } from "lucide-react";
import type { RailPanelProps } from "@app/modules/types";
import { Badge, ConfirmDialog, ErrorNote, Spinner, useAction, useLoad } from "@app/admin/ui";
import { useCan, useOptionalSession } from "@app/access/SessionContext";
import { useMapInstance } from "../borders/useMapInstance";
import { backfill, downloadFile, exportUrl, fetchAlerts, fetchChangeCount, fetchChanges, fetchChangesets, fetchEditors, fetchHealth, fetchHistory, fetchSnapshot, runScan, stopScan, type Change, type ChangesetRow, type Filter, type ShapeFeature, type Target, type Version } from "./monitor/api";
import { POINT_COLOUR, beacon, boxOf, changeKey, defaultPair, diffShapes, clampPanelWidth, KIND_CHIPS, SORTS, navigation, objectLabel, periodProblem, periodText, pointKind, snapshotTime, type Period, type SortKey } from "./monitor/logic";
import { parseOsmUrl } from "./monitor/links";
import { safeFit } from "./monitor/mapfit";
import AreaPicker from "./monitor/AreaPicker";
import ObjectDetail, { type DetailNav, type DetailState } from "./monitor/ObjectDetail";
import RunProgress from "./monitor/RunProgress";
import ChangesetPanel from "./monitor/ChangesetPanel";
import AddAreaView from "./monitor/AddAreaView";
import Highlights from "./monitor/Highlights";
import type { TileSyncFeature } from "./monitor/tilesyncApi";
import { boundsForTileFeature, featureCollectionForTileDiff } from "./monitor/tilesyncLogic";
import OsmDrawer, { PAGE, type DockTab } from "./OsmDrawer";
import OsmIcon from "./monitor/OsmIcon";
import PeriodPicker from "./monitor/PeriodPicker";
import { areaFromHash, areasForSelection, borderCodeOf, deleteArea, fetchAreas, isBorderRegion, patchArea, regionLabel, type OsmArea } from "./osm";
import { ago } from "./osm";

const PAST = "#f59e0b", NOW = "#3b82f6", ADDED = "#22c55e", REMOVED = "#ef4444", SAME = "#94a3b8";
const SRC = { placePins: "osm-mon-place-pins", areas: "osm-mon-areas", changes: "osm-mon-changes", past: "osm-mon-past", now: "osm-mon-now", same: "osm-mon-same", added: "osm-mon-added", removed: "osm-mon-removed", moved: "osm-mon-moved", sel: "osm-mon-selected", tileDiff: "osm-mon-tile-diff" } as const;
const LAYERS = ["osm-mon-tile-diff-pt", "osm-mon-tile-diff-line", "osm-mon-place-pins", "osm-mon-selected", "osm-mon-area-line", "osm-mon-area-fill", "osm-mon-moved", "osm-mon-now-pt", "osm-mon-now-line", "osm-mon-now-fill", "osm-mon-past-pt", "osm-mon-past-line", "osm-mon-past-fill", "osm-mon-added", "osm-mon-removed", "osm-mon-same", "osm-mon-changes", "osm-mon-cluster-count", "osm-mon-cluster", "osm-mon-halo"];
const DIFF = ["osm-mon-same", "osm-mon-added", "osm-mon-removed"];
const EMPTY: GeoJSON.FeatureCollection = { type: "FeatureCollection", features: [] };
const clampW = (w: number) => clampPanelWidth(w);
type Detail = { kind: "object"; target: Target } | { kind: "changeset"; id: string } | { kind: "alerts" } | { kind: "add-area" };
type Mode = "diff" | "both";

const isValidCoord = (lat: number | null, lon: number | null): boolean =>
  lat !== null && lon !== null && Number.isFinite(Number(lat)) && Number.isFinite(Number(lon))
  && Math.abs(Number(lat)) <= 90 && Math.abs(Number(lon)) <= 180 && !(Number(lat) === 0 && Number(lon) === 0);

const toPoints = (list: Change[]): GeoJSON.FeatureCollection => ({
  type: "FeatureCollection",
  features: list.filter((c) => isValidCoord(c.lat, c.lon)).map((c) => ({
    type: "Feature" as const,
    geometry: { type: "Point" as const, coordinates: [Number(c.lon), Number(c.lat)] },
    properties: { key: changeKey(c), kind: pointKind(c), cs: c.changeset, label: objectLabel(c), editor: c.editor || "unknown", ts: c.ts, hot: c.sensitive ? 1 : 0 },
  })),
});
const colourExpr = ["match", ["get", "kind"], "sensitive", POINT_COLOUR.sensitive, "added", POINT_COLOUR.added, "changed", POINT_COLOUR.changed, "removed", POINT_COLOUR.removed, POINT_COLOUR.other] as maplibregl.ExpressionSpecification;

function clusterFont(map: maplibregl.Map): string[] | null {
  try {
    const style = map.getStyle();
    const layer = style.layers.find((l) => l.type === "symbol" && Array.isArray((l.layout as Record<string, unknown> | undefined)?.["text-font"]));
    const f = (layer?.layout as Record<string, unknown> | undefined)?.["text-font"];
    if (Array.isArray(f) && f.every((x) => typeof x === "string")) return f as string[];
    return style.glyphs ? ["Open Sans Regular", "Arial Unicode MS Regular"] : null;
  } catch { return null; }
}
const esc = (t: unknown): string => String(t ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" })[c] as string);
const POPUP_CSS = `.osm-pop .maplibregl-popup-content{background:#0b1220;color:#e5e7eb;border:1px solid #1e3a5f;border-radius:8px;padding:8px 10px;font:12px/1.35 system-ui,sans-serif;box-shadow:0 6px 18px rgba(0,0,0,.45)}
.osm-pop .maplibregl-popup-close-button{color:#94a3b8;font-size:16px;padding:2px 6px;right:2px;top:2px}.osm-pop .maplibregl-popup-close-button:hover{color:#f8fafc;background:transparent}
.osm-pop.maplibregl-popup-anchor-top .maplibregl-popup-tip{border-bottom-color:#0b1220}.osm-pop.maplibregl-popup-anchor-bottom .maplibregl-popup-tip{border-top-color:#0b1220}
.osm-pop.maplibregl-popup-anchor-left .maplibregl-popup-tip{border-right-color:#0b1220}.osm-pop.maplibregl-popup-anchor-right .maplibregl-popup-tip{border-left-color:#0b1220}`;

function ensureLayers(map: maplibregl.Map): void {
  if (!map.getStyle()) return;
  for (const id of Object.values(SRC)) {
    if (!map.getSource(id)) {
      map.addSource(id, id === SRC.changes
        ? { type: "geojson", data: EMPTY, cluster: true, clusterRadius: 38, clusterMaxZoom: 11, clusterProperties: { hot: ["+", ["case", ["==", ["get", "kind"], "sensitive"], 1, 0]] } }
        : { type: "geojson", data: EMPTY });
    }
  }
  const add = (spec: maplibregl.LayerSpecification) => { if (!map.getLayer(spec.id)) map.addLayer(spec); };
  add({ id: "osm-mon-place-pins", type: "circle", source: SRC.placePins,
    paint: { "circle-radius": ["interpolate", ["linear"], ["zoom"], 3, 3, 8, 5, 14, 7],
             "circle-color": "#f59e0b", "circle-opacity": 0.9, "circle-stroke-width": 1.5, "circle-stroke-color": "#ffffff" } });
  add({ id: "osm-mon-area-fill", type: "fill", source: SRC.areas, filter: ["any", ["==", ["geometry-type"], "Polygon"], ["==", ["geometry-type"], "MultiPolygon"]], paint: { "fill-color": ["case", ["==", ["get", "sel"], 1], "#0ea5e9", "#38bdf8"], "fill-opacity": ["case", ["==", ["get", "sel"], 1], 0.16, 0.06] } });
  add({ id: "osm-mon-area-line", type: "line", source: SRC.areas, paint: { "line-color": ["case", ["==", ["get", "sel"], 1], "#0ea5e9", "#38bdf8"], "line-width": ["case", ["==", ["get", "sel"], 1], 3, 1.8], "line-dasharray": [4, 2] } });
  add({ id: "osm-mon-halo", type: "circle", source: SRC.changes, filter: ["all", ["!", ["has", "point_count"]], ["==", ["get", "hot"], 1]], paint: { "circle-color": "#ef4444", "circle-radius": 12, "circle-opacity": 0.3, "circle-blur": 0.5 } });
  add({ id: "osm-mon-cluster", type: "circle", source: SRC.changes, filter: ["has", "point_count"], paint: { "circle-color": ["case", [">", ["get", "hot"], 0], "#ef4444", "#3b82f6"], "circle-opacity": 0.88, "circle-radius": ["step", ["get", "point_count"], 14, 10, 18, 50, 23, 200, 29], "circle-stroke-width": 3, "circle-stroke-color": "rgba(255,255,255,0.9)" } });
  const font = clusterFont(map);
  if (font) add({ id: "osm-mon-cluster-count", type: "symbol", source: SRC.changes, filter: ["has", "point_count"], layout: { "text-field": ["get", "point_count_abbreviated"], "text-font": font, "text-size": 12, "text-allow-overlap": true, "text-ignore-placement": true }, paint: { "text-color": "#ffffff" } });
  add({ id: "osm-mon-changes", type: "circle", source: SRC.changes, filter: ["!", ["has", "point_count"]], paint: { "circle-radius": ["match", ["get", "kind"], "sensitive", 6.5, 5], "circle-color": colourExpr, "circle-stroke-width": 2, "circle-stroke-color": "#ffffff", "circle-opacity": 1 } });
  add({ id: "osm-mon-same", type: "line", source: SRC.same, paint: { "line-color": SAME, "line-width": 2.5, "line-opacity": 0.85 } });
  add({ id: "osm-mon-removed", type: "line", source: SRC.removed, paint: { "line-color": REMOVED, "line-width": 4, "line-dasharray": [1.5, 1.5] } });
  add({ id: "osm-mon-added", type: "line", source: SRC.added, paint: { "line-color": ADDED, "line-width": 4.5 } });
  add({ id: "osm-mon-past-fill", type: "fill", source: SRC.past, filter: ["==", ["geometry-type"], "Polygon"], paint: { "fill-color": PAST, "fill-opacity": 0.12 } });
  add({ id: "osm-mon-past-line", type: "line", source: SRC.past, filter: ["!=", ["geometry-type"], "Point"], paint: { "line-color": PAST, "line-width": 3.5, "line-dasharray": [2, 2] } });
  add({ id: "osm-mon-now-fill", type: "fill", source: SRC.now, filter: ["==", ["geometry-type"], "Polygon"], paint: { "fill-color": NOW, "fill-opacity": 0.12 } });
  add({ id: "osm-mon-now-line", type: "line", source: SRC.now, filter: ["!=", ["geometry-type"], "Point"], paint: { "line-color": NOW, "line-width": 3.5 } });
  add({ id: "osm-mon-moved", type: "line", source: SRC.moved, paint: { "line-color": "#facc15", "line-width": 2.5, "line-dasharray": [1, 2] } });
  add({ id: "osm-mon-past-pt", type: "circle", source: SRC.past, filter: ["==", ["geometry-type"], "Point"], paint: { "circle-radius": 11, "circle-color": PAST, "circle-opacity": 0.25, "circle-stroke-width": 3, "circle-stroke-color": PAST } });
  add({ id: "osm-mon-now-pt", type: "circle", source: SRC.now, filter: ["==", ["geometry-type"], "Point"], paint: { "circle-radius": 7, "circle-color": NOW, "circle-stroke-width": 2.5, "circle-stroke-color": "#ffffff" } });
  add({ id: "osm-mon-selected", type: "circle", source: SRC.sel, paint: { "circle-radius": 14, "circle-color": "rgba(0,0,0,0)", "circle-stroke-width": 3, "circle-stroke-color": "#facc15" } });
  add({ id: "osm-mon-tile-diff-line", type: "line", source: SRC.tileDiff, filter: ["==", ["geometry-type"], "LineString"], paint: { "line-color": "#ec4899", "line-width": 4.5, "line-opacity": 0.9 } });
  add({ id: "osm-mon-tile-diff-pt", type: "circle", source: SRC.tileDiff, filter: ["==", ["geometry-type"], "Point"], paint: { "circle-radius": 9, "circle-color": "#ec4899", "circle-stroke-width": 2.5, "circle-stroke-color": "#ffffff" } });
}
const setData = (map: maplibregl.Map | null, id: string, data: GeoJSON.FeatureCollection) => (map?.getSource(id) as maplibregl.GeoJSONSource | undefined)?.setData(data);
const show = (map: maplibregl.Map | null, ids: string[], on: boolean) => { for (const id of ids) if (map?.getLayer(id)) map.setLayoutProperty(id, "visibility", on ? "visible" : "none"); };
const fc = (features: GeoJSON.Feature[]): GeoJSON.FeatureCollection => ({ type: "FeatureCollection", features });

async function shapeOf(kind: string, id: number, v: Version, current: number): Promise<ShapeFeature[]> {
  if (kind === "node") return v.lat !== null && v.lon !== null ? [{ type: "Feature", geometry: { type: "Point", coordinates: [v.lon, v.lat] }, properties: { role: "" } }] : [];
  return (await fetchSnapshot(kind, id, snapshotTime(v, current), v.v)).features;
}
const positionsOf = (features: ShapeFeature[]): [number, number][] => {
  const out: [number, number][] = [];
  const walk = (c: unknown): void => { if (Array.isArray(c) && typeof c[0] === "number") out.push([c[0], c[1] as number]); else if (Array.isArray(c)) c.forEach(walk); };
  features.forEach((f) => walk(f.geometry.coordinates));
  return out;
};
const bboxPolygon = (b: [number, number, number, number]): GeoJSON.Polygon => ({
  type: "Polygon",
  coordinates: [[[b[1], b[0]], [b[3], b[0]], [b[3], b[2]], [b[1], b[2]], [b[1], b[0]]]],
});
/** Area-weighted centre of one linear ring ([lon,lat] pairs); falls back to the mean of its vertices for a degenerate ring. */
function ringCentroid(ring: number[][]): [number, number] | null {
  if (!Array.isArray(ring) || ring.length < 3) return null;
  let twiceArea = 0, cx = 0, cy = 0;
  for (let i = 0; i < ring.length - 1; i++) {
    const [x0, y0] = ring[i], [x1, y1] = ring[i + 1];
    if (![x0, y0, x1, y1].every((n) => Number.isFinite(n))) return null;
    const cross = x0 * y1 - x1 * y0;
    twiceArea += cross; cx += (x0 + x1) * cross; cy += (y0 + y1) * cross;
  }
  if (Math.abs(twiceArea) < 1e-12) {
    const n = ring.length - 1;
    return [ring.slice(0, n).reduce((a, p) => a + p[0], 0) / n, ring.slice(0, n).reduce((a, p) => a + p[1], 0) / n];
  }
  return [cx / (3 * twiceArea), cy / (3 * twiceArea)];
}

/** Centre of a monitored area's real outline, not of its bounding box. */
function geometryCentroid(geometry: GeoJSON.Geometry | null): [number, number] | null {
  if (!geometry) return null;
  const g = geometry as GeoJSON.Polygon | GeoJSON.MultiPolygon | GeoJSON.LineString | GeoJSON.MultiLineString;
  if (g.type === "Polygon") return ringCentroid(g.coordinates[0] as number[][]);
  if (g.type === "MultiPolygon") {
    const centres = g.coordinates.map((poly) => ringCentroid(poly[0] as number[][])).filter((c): c is [number, number] => c !== null);
    if (!centres.length) return null;
    return [centres.reduce((a, c) => a + c[0], 0) / centres.length, centres.reduce((a, c) => a + c[1], 0) / centres.length];
  }
  if (g.type === "LineString" || g.type === "MultiLineString") {
    const pts = g.type === "LineString" ? g.coordinates : g.coordinates.flat();
    if (!pts.length) return null;
    return [pts.reduce((a, p) => a + p[0], 0) / pts.length, pts.reduce((a, p) => a + p[1], 0) / pts.length];
  }
  return null;
}
const areaBounds = (a: OsmArea): [[number, number], [number, number]] | null =>
  a.geometry ? boxOf(positionsOf([{ type: "Feature", geometry: a.geometry as ShapeFeature["geometry"], properties: { role: "" } }])) : a.bbox ? [[a.bbox[1], a.bbox[0]], [a.bbox[3], a.bbox[2]]] : null;

export default function OsmRailPanel({ mapControllerRef, onClose }: RailPanelProps) {
  const map = useMapInstance(mapControllerRef);
  const sess = useOptionalSession();
  const userTag = sess?.session?.user?.id || sess?.session?.user?.email || "anon";
  const widthKey = `osm-rail-width:${userTag}`, heightKey = `osm-drawer-height:${userTag}`, dockKey = `osm-dock-open:${userTag}`, regionKey = `osm-region:${userTag}`;

  const [dockTab, setDockTab] = useState<DockTab>("changes");
  const [kind, setKind] = useState<Filter["kind"]>("All");
  const [sort, setSort] = useState<SortKey>("newest");
  const [period, setPeriod] = useState<Period>({ days: 30, from: "", to: "" });
  const [q, setQ] = useState("");
  const [typed, setTyped] = useState("");
  const [selectedKey, setSelectedKey] = useState<string | null>(null);
  const [selectedTileKey, setSelectedTileKey] = useState<string | null>(null);
  const tileDiffRef = useRef<TileSyncFeature | null>(null);
  const tilePopRef = useRef<maplibregl.Popup | null>(null);
  const openObjectRef = useRef<((t: Target) => void) | null>(null);
  const [stack, setStack] = useState<Detail[]>([]);
  const [changesOn, setChangesOn] = useState(true);
  const [mode, setMode] = useState<Mode>("diff");
  const [blink, setBlink] = useState(false);
  const [flip, setFlip] = useState(false);
  const [hist, setHist] = useState<DetailState | null>(null);
  const [fastPoll, setFastPoll] = useState(false);
  const root = useRef<HTMLElement>(null);
  const canRun = useCan("geoint.scan.run"), canAreas = useCan("fortress_sicd.osm.areas");
  const act = useAction();
  const [region, setRegion] = useState(() => { try { return localStorage.getItem(regionKey) || "All"; } catch { return "All"; } });
  const [drawer, setDrawer] = useState(() => { try { return localStorage.getItem(dockKey) !== "0"; } catch { return true; } });
  const [drawerH, setDrawerH] = useState(() => { try { return Number(localStorage.getItem(heightKey)) || 300; } catch { return 300; } });
  const [areasOn, setAreasOn] = useState(true);
  const pinsKey = `osm-region-pins:${userTag}`;
  const [pinsOn, setPinsOn] = useState(() => { try { return localStorage.getItem(pinsKey) === "1"; } catch { return false; } });
  const [removing, setRemoving] = useState<OsmArea | null>(null);
  const [notice, setNotice] = useState("");
  const [wanted, setWanted] = useState("");
  const [layerState, setLayerState] = useState<{ loading: boolean; error: string; pastLoading: boolean; pastError: string }>({ loading: false, error: "", pastLoading: false, pastError: "" });
  const [width, setWidth] = useState(() => { try { return clampW(Number(localStorage.getItem(widthKey)) || 380); } catch { return 380; } });
  const seq = useRef(0);
  const openChangeRef = useRef<((c: Change) => void) | null>(null);
  const addingRef = useRef(false);
  const fitted = useRef(false);
  const mapCacheRef = useRef<{
    changes: GeoJSON.FeatureCollection; areas: GeoJSON.FeatureCollection; placePins: GeoJSON.FeatureCollection; sel: GeoJSON.FeatureCollection; tileDiff: GeoJSON.FeatureCollection;
    past: GeoJSON.FeatureCollection; now: GeoJSON.FeatureCollection; same: GeoJSON.FeatureCollection; added: GeoJSON.FeatureCollection; removed: GeoJSON.FeatureCollection; moved: GeoJSON.FeatureCollection;
  }>({ changes: EMPTY, areas: EMPTY, placePins: EMPTY, sel: EMPTY, tileDiff: EMPTY, past: EMPTY, now: EMPTY, same: EMPTY, added: EMPTY, removed: EMPTY, moved: EMPTY });
  const visRef = useRef({ changesOn: true, areasOn: true, pinsOn: false, mode: "diff" as Mode, blink: false, flip: false });
  visRef.current = { changesOn, areasOn, pinsOn, mode, blink, flip };
  useEffect(() => { const t = window.setTimeout(() => setQ(typed), 300); return () => window.clearTimeout(t); }, [typed]);
  const badRange = periodProblem(period) !== "";
  const filter: Filter = useMemo(() => ({ region, kind, q, days: period.days, from: period.from, to: period.to, sort }), [region, kind, q, period, sort]);
  const changes = useLoad(() => (badRange ? Promise.resolve([] as Change[]) : fetchChanges(filter, PAGE)), [period, kind, q, region, sort], 60_000);
  const total = useLoad(() => (badRange ? Promise.resolve(0) : fetchChangeCount(filter)), [period, kind, q, region], 60_000);
  const totalAll = useLoad(() => (badRange ? Promise.resolve(0) : fetchChangeCount({ ...filter, kind: "All" })), [period, q, region], 60_000);
  const totalHot = useLoad(() => (badRange ? Promise.resolve(0) : fetchChangeCount({ ...filter, kind: "Sensitive" })), [period, q, region], 60_000);
  const editorList = useLoad(() => (badRange ? Promise.resolve([]) : fetchEditors(region, period.days, q, period.from, period.to)), [period, q, region], 60_000);
  const kindCount = (k: Filter["kind"]) => useLoad(() => (badRange ? Promise.resolve(0) : fetchChangeCount({ ...filter, kind: k })), [period, q, region, k], 60_000); // eslint-disable-line react-hooks/rules-of-hooks
  const nAdded = kindCount("ADDED"), nModified = kindCount("CHANGED"), nRemoved = kindCount("REMOVED");
  const [more, setMore] = useState<Change[]>([]);
  const [loadingMore, setLoadingMore] = useState(false);
  useEffect(() => { setMore([]); }, [period, kind, q, region, sort]);
  const sets = useLoad(() => (badRange ? Promise.resolve([] as ChangesetRow[]) : fetchChangesets(region, period.days, q, kind === "Sensitive", period.from, period.to)), [period, kind, q, region], 60_000);
  const areas = useLoad(fetchAreas, [], 120_000);
  const areaList = useMemo(() => areas.data?.areas ?? [], [areas.data]);
  const borderList = useMemo(() => areas.data?.borders ?? [], [areas.data]);
  const outlinesWanted = areaList.some((a) => a.kind === "relation" && (!a.geometry || a.geometry.type === "MultiLineString"));
  useEffect(() => {
    if (!outlinesWanted) return;
    let n = 0;
    const t = window.setInterval(() => { n += 1; areas.reload(); if (n >= 4) window.clearInterval(t); }, 7000);
    return () => window.clearInterval(t);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [outlinesWanted]);
  useEffect(() => {
    if (region === "All" || !areas.data) return;
    if (!areaList.some((a) => a.name === region)) setRegion("All");
  }, [areas.data, areaList, region]);
  useEffect(() => { try { localStorage.setItem(regionKey, region); } catch { /* ignore */ } }, [regionKey, region]);

  const alerts = useLoad(() => fetchAlerts(60), [], 60_000);
  const health = useLoad(fetchHealth, [], fastPoll ? 4_000 : 60_000);
  const list = useMemo(() => [...(changes.data ?? []), ...more], [changes.data, more]);
  const loadMore = async () => {
    setLoadingMore(true);
    try { const next = await fetchChanges(filter, PAGE, list.length); setMore((m) => [...m, ...next]); } catch (e) { setNotice(e instanceof Error ? e.message : "More changes could not be loaded."); } finally { setLoadingMore(false); }
  };
  const setList: ChangesetRow[] = sets.data ?? [];
  const sel = list.find((c) => changeKey(c) === selectedKey) ?? null;
  const listRef = useRef<Change[]>([]);
  listRef.current = list;
  const reloadAll = useCallback(() => {
    changes.reload(); total.reload(); totalAll.reload(); totalHot.reload();
    nAdded.reload(); nModified.reload(); nRemoved.reload();
    sets.reload(); editorList.reload(); alerts.reload(); health.reload(); areas.reload();
  }, [changes, total, totalAll, totalHot, nAdded, nModified, nRemoved, sets, editorList, alerts, health, areas]);

  const wasRunning = useRef(false);
  useEffect(() => {
    const runningNow = Boolean(health.data?.collector.active);
    setFastPoll(runningNow);
    if (wasRunning.current && !runningNow) reloadAll();
    wasRunning.current = runningNow;
  }, [health.data?.collector.active]); // eslint-disable-line react-hooks/exhaustive-deps

  const applyMapSync = useCallback((m: maplibregl.Map) => {
    ensureLayers(m);
    const d = mapCacheRef.current;
    setData(m, SRC.changes, d.changes); setData(m, SRC.areas, d.areas); setData(m, SRC.placePins, d.placePins); setData(m, SRC.sel, d.sel); setData(m, SRC.tileDiff, d.tileDiff);
    setData(m, SRC.past, d.past); setData(m, SRC.now, d.now); setData(m, SRC.same, d.same);
    setData(m, SRC.added, d.added); setData(m, SRC.removed, d.removed); setData(m, SRC.moved, d.moved);
    const v = visRef.current;
    show(m, ["osm-mon-place-pins"], v.pinsOn);
    show(m, ["osm-mon-area-fill", "osm-mon-area-line"], v.areasOn);
    show(m, ["osm-mon-changes", "osm-mon-cluster", "osm-mon-cluster-count", "osm-mon-halo"], v.changesOn);
    const diffMode = v.mode === "diff";
    show(m, DIFF, diffMode);
    show(m, ["osm-mon-past-line", "osm-mon-past-fill"], !diffMode && (!v.blink || !v.flip));
    show(m, ["osm-mon-now-line", "osm-mon-now-fill"], !diffMode && (!v.blink || v.flip));
    show(m, ["osm-mon-past-pt"], !v.blink || !v.flip);
    show(m, ["osm-mon-now-pt"], !v.blink || v.flip);
    show(m, ["osm-mon-moved"], true);
  }, []);

  useEffect(() => {
    if (!map) return;
    const put = () => { try { applyMapSync(map); } catch { /* wait for style */ } };
    put(); map.on("styledata", put); map.on("style.load", put);
    return () => { map.off("styledata", put); map.off("style.load", put); for (const id of LAYERS) if (map.getLayer(id)) map.removeLayer(id); for (const id of Object.values(SRC)) if (map.getSource(id)) map.removeSource(id); };
  }, [map, applyMapSync]);

  const focusedAreas = useMemo(() => (region === "All" ? [] : areasForSelection(areaList, region)), [region, areaList]);

  useEffect(() => {
    const data = toPoints(list);
    mapCacheRef.current.changes = data;
    setData(map, SRC.changes, data);
  }, [map, list]);

  useEffect(() => {
    const shownAreas = region === "All" ? areaList : focusedAreas;
    const feats: GeoJSON.Feature[] = [];
    const selectedIds = new Set(focusedAreas.map((a) => a.area_id));
    for (const a of shownAreas) {
      const geom = a.geometry ?? (a.bbox ? bboxPolygon(a.bbox) : null);
      if (geom) feats.push({ type: "Feature", geometry: geom as GeoJSON.Geometry, properties: { name: a.name, sel: region !== "All" && selectedIds.has(a.area_id) ? 1 : 0 } });
    }
    const data = fc(feats);
    mapCacheRef.current.areas = data;
    setData(map, SRC.areas, data);
  }, [map, areaList, focusedAreas, region]);

  useEffect(() => {
    const shownAreas = focusedAreas.length ? focusedAreas : areaList;
    const feats: GeoJSON.Feature[] = [];
    for (const a of shownAreas) {
      let centre = geometryCentroid(a.geometry);
      if (!centre) {
        const box = areaBounds(a);
        if (box) centre = [(box[0][0] + box[1][0]) / 2, (box[0][1] + box[1][1]) / 2];
      }
      if (!centre) {
        // Relation areas without a stored outline: place the pin where the
        // monitor actually saw edits, never at a fabricated (0,0) dot.
        const needle = a.name.toLowerCase();
        const pts = list.filter((c) => isValidCoord(c.lat, c.lon) && String(c.region).toLowerCase().includes(needle)).map((c) => [Number(c.lon), Number(c.lat)] as [number, number]);
        const box = boxOf(pts);
        if (box) centre = [(box[0][0] + box[1][0]) / 2, (box[0][1] + box[1][1]) / 2];
      }
      if (centre) feats.push({ type: "Feature", geometry: { type: "Point", coordinates: centre }, properties: { name: a.name, area_id: a.area_id } });
    }
    const data = fc(feats);
    mapCacheRef.current.placePins = data;
    setData(map, SRC.placePins, data);
  }, [map, areaList, focusedAreas, list]);
  useEffect(() => { show(map, ["osm-mon-place-pins"], pinsOn); }, [map, pinsOn, areaList]);
  useEffect(() => { try { localStorage.setItem(pinsKey, pinsOn ? "1" : "0"); } catch { /* ignore */ } }, [pinsKey, pinsOn]);
  useEffect(() => { show(map, ["osm-mon-area-fill", "osm-mon-area-line"], areasOn); }, [map, areasOn, list, areaList]);
  useEffect(() => { try { localStorage.setItem(heightKey, String(drawerH)); localStorage.setItem(dockKey, drawer ? "1" : "0"); } catch { /* ignore */ } }, [heightKey, dockKey, drawerH, drawer]);
  useEffect(() => {
    let pending: { area?: string; tab?: string } | null = null;
    try { const raw = sessionStorage.getItem("osm-open"); if (raw) { pending = JSON.parse(raw); sessionStorage.removeItem("osm-open"); } } catch { /* ignore */ }
    const hashArea = areaFromHash(window.location.hash);
    if (hashArea) pending = { ...(pending ?? {}), area: hashArea };
    if (pending) { setDrawer(true); if (pending.area) setWanted(pending.area); if (pending.tab) setDockTab(pending.tab as DockTab); }
  }, []);
  useEffect(() => {
    if (wanted && areas.data) {
      if (isBorderRegion(wanted)) setRegion(wanted);
      else { const a = areas.data.areas.find((x) => x.area_id === wanted); if (a) setRegion(a.name); }
      setWanted("");
    }
  }, [wanted, areas.data]);

  const pad = useCallback((n: number) => {
    const c = map?.getContainer();
    const w = c?.clientWidth ?? 1000, h = c?.clientHeight ?? 700;
    const side = Math.max(0, Math.min(n, (w - 80) / 2)), top = Math.max(0, Math.min(n, (h - 120) / 4));
    const bottom = Math.max(0, Math.min(n + (drawer ? drawerH : 0), h - top - 80));
    return { top, left: side, right: side, bottom };
  }, [map, drawer, drawerH]);

  useEffect(() => {
    if (!map || fitted.current) return;
    const areaBox = focusedAreas.length ? boxOf(focusedAreas.flatMap((a) => areaBounds(a) ?? [])) : null;
    const ptsBox = list.length ? boxOf(list.filter((c) => isValidCoord(c.lat, c.lon)).map((c) => [Number(c.lon), Number(c.lat)])) : null;
    const b = areaBox ?? ptsBox;
    if (b) { fitted.current = true; safeFit(map, b, { padding: pad(65), maxZoom: 10, duration: 700 }); }
  }, [map, list, focusedAreas, pad]);

  useEffect(() => {
    const data = sel && isValidCoord(sel.lat, sel.lon) ? fc([{ type: "Feature", geometry: { type: "Point", coordinates: [Number(sel.lon), Number(sel.lat)] }, properties: {} }]) : EMPTY;
    mapCacheRef.current.sel = data;
    setData(map, SRC.sel, data);
  }, [map, sel]);

  useEffect(() => {
    show(map, ["osm-mon-changes", "osm-mon-cluster", "osm-mon-cluster-count", "osm-mon-halo"], changesOn);
    const diffMode = mode === "diff";
    show(map, DIFF, diffMode);
    show(map, ["osm-mon-past-line", "osm-mon-past-fill"], !diffMode && (!blink || !flip));
    show(map, ["osm-mon-now-line", "osm-mon-now-fill"], !diffMode && (!blink || flip));
    show(map, ["osm-mon-past-pt"], !blink || !flip);
    show(map, ["osm-mon-now-pt"], !blink || flip);
    show(map, ["osm-mon-moved"], true);
  }, [map, changesOn, mode, blink, flip, list, sel, hist]);
  useEffect(() => { if (!blink) return; const t = window.setInterval(() => setFlip((f) => !f), 900); return () => window.clearInterval(t); }, [blink]);

  useEffect(() => {
    if (!map) return;
    const click = (e: maplibregl.MapMouseEvent) => {
      if (addingRef.current) return;
      const f = map.queryRenderedFeatures(e.point, {
        layers: ["osm-mon-place-pins", "osm-mon-tile-diff-pt", "osm-mon-tile-diff-line", "osm-mon-cluster", "osm-mon-changes"].filter((l) => map.getLayer(l)),
      })[0];
      if (!f) return;
      if (f.layer?.id === "osm-mon-place-pins" && f.properties?.name) { selectRegion(String(f.properties.name)); return; }
      if (f.layer.id === "osm-mon-tile-diff-pt" || f.layer.id === "osm-mon-tile-diff-line") {
        const tf = tileDiffRef.current;
        if (!tf) return;
        tilePopRef.current?.remove();
        const badgeColor = tf.action === "created" ? "#34d399" : tf.action === "deleted" ? "#f87171" : "#fbbf24";
        const borders = (tf.matched_borders ?? []).map((b) => `<span style="display:inline-block;padding:1px 5px;border-radius:4px;background:#1e3a5f;color:#93c5fd;font-size:10px;margin-right:3px">${esc(b)}</span>`).join("");
        const areasTxt = (tf.matched_areas ?? []).length ? `<div style="color:#93c5fd;font-size:11px;margin-top:2px">${esc((tf.matched_areas ?? []).join(", "))}</div>` : "";
        const verTxt = tf.exact_changes?.version_info ? `<div style="opacity:.65;font-size:11px;margin-top:4px">${esc(tf.exact_changes.version_info)}</div>` : "";
        const descTxt = tf.change_desc ? `<div style="opacity:.8;margin-top:4px">${esc(tf.change_desc)}</div>` : "";
        const coordTxt = tf.lat !== null && tf.lon !== null ? `<div style="opacity:.65;font-size:11px;margin-top:3px">${tf.lat.toFixed(5)}, ${tf.lon.toFixed(5)}</div>` : "";
        const numId = Number(tf.id);
        const histBtn = Number.isFinite(numId) && numId > 0
          ? `<button type="button" data-tile-hist="1" style="margin-top:6px;padding:3px 8px;border-radius:5px;border:1px solid #334155;background:#1e293b;color:#f8fafc;font-size:11px;cursor:pointer">Inspect history</button>`
          : "";
        const html = `<div style="padding-right:14px"><div style="display:flex;align-items:center;gap:6px"><b>${esc(tf.name || `${tf.type}/${tf.id}`)}</b><span style="color:${badgeColor};font-size:11px;font-weight:600;text-transform:uppercase">${esc(tf.action)}</span></div><div style="opacity:.75;font-size:11px;margin-top:2px">${esc(tf.category)} · ${esc(tf.type)}/${esc(tf.id)}</div>${borders ? `<div style="margin-top:4px">${borders}</div>` : ""}${areasTxt}${descTxt}${verTxt}${coordTxt}${histBtn}</div>`;
        const pop = new maplibregl.Popup({ closeButton: true, closeOnClick: true, offset: 14, className: "osm-pop", maxWidth: "320px" })
          .setLngLat(e.lngLat)
          .setHTML(html)
          .addTo(map);
        tilePopRef.current = pop;
        const btn = pop.getElement()?.querySelector('[data-tile-hist="1"]');
        btn?.addEventListener("click", () => {
          openObjectRef.current?.({ type: tf.type, osm_id: numId, name: tf.name, version: Number(tf.version) || undefined });
        });
        return;
      }
      if (f.properties?.cluster_id !== undefined) {
        (map.getSource(SRC.changes) as maplibregl.GeoJSONSource).getClusterExpansionZoom(Number(f.properties.cluster_id)).then((z) => map.easeTo({ center: (f.geometry as GeoJSON.Point).coordinates as [number, number], zoom: z + 0.5 })).catch(() => undefined);
      } else if (f.properties?.key) { const c = listRef.current.find((x) => changeKey(x) === String(f.properties?.key)); if (c) openChangeRef.current?.(c); else setSelectedKey(String(f.properties.key)); }
    };
    const enter = () => { map.getCanvas().style.cursor = "pointer"; }, leave = () => { map.getCanvas().style.cursor = ""; };
    map.on("click", click);
    const hoverLayers = ["osm-mon-tile-diff-pt", "osm-mon-tile-diff-line", "osm-mon-cluster", "osm-mon-changes", "osm-mon-place-pins"];
    for (const l of hoverLayers) { map.on("mouseenter", l, enter); map.on("mouseleave", l, leave); }
    return () => {
      map.off("click", click);
      for (const l of hoverLayers) { map.off("mouseenter", l, enter); map.off("mouseleave", l, leave); }
      tilePopRef.current?.remove();
    };
  }, [map]);

  useEffect(() => {
    if (!map || !changesOn) return;
    let raf = 0, last = 0;
    const tick = (t: number) => {
      raf = requestAnimationFrame(tick);
      if (document.hidden || t - last < 50 || !map.getLayer("osm-mon-halo")) return;
      last = t;
      const k = (t % 2000) / 2000;
      map.setPaintProperty("osm-mon-halo", "circle-radius", 9 + 13 * k);
      map.setPaintProperty("osm-mon-halo", "circle-opacity", 0.42 * (1 - k));
    };
    raf = requestAnimationFrame(tick);
    return () => cancelAnimationFrame(raf);
  }, [map, changesOn]);

  useEffect(() => {
    if (!map) return;
    const style = document.createElement("style"); style.textContent = POPUP_CSS; document.head.appendChild(style);
    const pop = new maplibregl.Popup({ closeButton: false, closeOnClick: false, offset: 12, className: "osm-pop", maxWidth: "260px" });
    const over = (e: maplibregl.MapLayerMouseEvent) => {
      const f = e.features?.[0];
      if (!f) return;
      const pr = f.properties ?? {}, at = (f.geometry as GeoJSON.Point).coordinates as [number, number];
      const html = pr.cluster_id !== undefined
        ? `<b>${esc(pr.point_count)} changes</b>${Number(pr.hot) ? ` · <span style="color:#f87171">${esc(pr.hot)} sensitive</span>` : ""}<br><span style="opacity:.7">Click to zoom in</span>`
        : `<b>${esc(pr.label)}</b>${Number(pr.hot) ? ' · <span style="color:#f87171">sensitive</span>' : ""}<br><span style="opacity:.75">${esc(pr.editor)} · ${esc(ago(String(pr.ts)))}</span><br><span style="opacity:.6">Click to inspect</span>`;
      pop.setLngLat(at).setHTML(html).addTo(map);
    };
    const out = () => pop.remove();
    for (const l of ["osm-mon-changes", "osm-mon-cluster"]) { map.on("mousemove", l, over); map.on("mouseleave", l, out); }
    return () => { for (const l of ["osm-mon-changes", "osm-mon-cluster"]) { map.off("mousemove", l, over); map.off("mouseleave", l, out); } pop.remove(); style.remove(); };
  }, [map]);

  const clearLayers = useCallback(() => {
    seq.current += 1;
    for (const k of ["past", "now", "same", "added", "removed", "moved", "tileDiff"] as const) {
      mapCacheRef.current[k] = EMPTY;
      setData(map, SRC[k], EMPTY);
    }
    tileDiffRef.current = null;
    tilePopRef.current?.remove();
    setSelectedTileKey(null);
    setHist(null); setLayerState({ loading: false, error: "", pastLoading: false, pastError: "" });
  }, [map]);

  const showVersions = useCallback(async (kind: string, id: number, openVersion: number | undefined, pick?: { past: number | null; now: number | null }, known?: DetailState["h"]) => {
    const mine = ++seq.current;
    setLayerState({ loading: true, error: "", pastLoading: false, pastError: "" });
    let h: DetailState["h"];
    try { h = known ?? await fetchHistory(kind, id); } catch (e) { if (mine === seq.current) setLayerState({ loading: false, error: e instanceof Error ? e.message : "The history could not be read.", pastLoading: false, pastError: "" }); return; }
    if (mine !== seq.current) return;
    const pair = pick ?? defaultPair(h.versions, openVersion);
    const by = new Map(h.versions.map((v) => [v.v, v]));
    const vPast = pair.past !== null ? by.get(pair.past) : undefined, vNow = pair.now !== null ? by.get(pair.now) : undefined;
    let past: ShapeFeature[] = [], now: ShapeFeature[] = [];
    const publish = (fit: boolean) => {
      const diff = diffShapes(past, now);
      const pastFc = fc(past as GeoJSON.Feature[]), nowFc = fc(now as GeoJSON.Feature[]);
      const sameFc = fc(diff.same), addedFc = fc(diff.added), removedFc = fc(diff.removed), movedFc = fc(diff.moved);
      mapCacheRef.current.past = pastFc; mapCacheRef.current.now = nowFc;
      mapCacheRef.current.same = sameFc; mapCacheRef.current.added = addedFc; mapCacheRef.current.removed = removedFc; mapCacheRef.current.moved = movedFc;
      setData(map, SRC.past, pastFc); setData(map, SRC.now, nowFc);
      setData(map, SRC.same, sameFc); setData(map, SRC.added, addedFc); setData(map, SRC.removed, removedFc); setData(map, SRC.moved, movedFc);
      setHist({ h, ...pair, diff, hasPast: past.length > 0 });
      if (fit) safeFit(map, boxOf([...positionsOf(past), ...positionsOf(now)]), { padding: pad(90), maxZoom: 17, duration: 600 });
    };
    setHist({ h, ...pair, diff: diffShapes([], []), hasPast: false });
    const pastWanted = vPast !== undefined && kind !== "node";
    setLayerState({ loading: false, error: "", pastLoading: pastWanted, pastError: "" });
    try { now = vNow ? await shapeOf(kind, id, vNow, h.current_version) : []; } catch (e) { if (mine === seq.current) setLayerState({ loading: false, error: e instanceof Error ? e.message : "The Now shape could not be read.", pastLoading: false, pastError: "" }); return; }
    if (mine !== seq.current) return;
    if (!vPast) { publish(true); return; }
    if (!pastWanted) { past = await shapeOf(kind, id, vPast, h.current_version); if (mine === seq.current) publish(true); return; }
    publish(true);
    try { past = await shapeOf(kind, id, vPast, h.current_version); if (mine === seq.current) { publish(false); setLayerState((st) => ({ ...st, pastLoading: false })); } }
    catch (e) { if (mine === seq.current) setLayerState((st) => ({ ...st, pastLoading: false, pastError: e instanceof Error ? e.message : "The Past shape could not be loaded." })); }
  }, [map, pad]);

  const current = stack[stack.length - 1] ?? null;
  addingRef.current = current?.kind === "add-area";
  const startAddArea = () => { setStack([{ kind: "add-area" }]); setSelectedKey(null); clearLayers(); };
  const openObject = (t: Target) => { setStack((st) => [...st, { kind: "object", target: t }]); void showVersions(t.type, t.osm_id, t.version); };
  openObjectRef.current = openObject;
  const openChangeset = (id: string) => { setStack((st) => [...st, { kind: "changeset", id }]); };
  const back = () => {
    const prev = stack[stack.length - 2];
    setStack((st) => st.slice(0, -1));
    if (prev?.kind === "object" && hist?.h.osm_id !== prev.target.osm_id) void showVersions(prev.target.type, prev.target.osm_id, prev.target.version);
  };
  const openChange = (c: Change) => {
    setSelectedKey(changeKey(c));
    if (isValidCoord(c.lat, c.lon) && map) { try { map.flyTo({ center: [Number(c.lon), Number(c.lat)], zoom: Math.max(map.getZoom(), 14), duration: 600, padding: pad(0) }); } catch { map.jumpTo({ center: [Number(c.lon), Number(c.lat)] }); } }
    setStack((st) => [...(st[st.length - 1]?.kind === "alerts" ? st : []), { kind: "object", target: { type: c.type, osm_id: c.osm_id, name: c.name || undefined, version: c.version } }]);
    void showVersions(c.type, c.osm_id, c.version);
  };
  openChangeRef.current = openChange;
  const nav = navigation(list, changeKey, selectedKey);
  const openMatches = current?.kind === "object" && sel !== null && sel.type === current.target.type && sel.osm_id === current.target.osm_id;
  const detailNav: DetailNav | null = openMatches && nav.index >= 0 ? { index: nav.index, total: nav.total, onPrev: nav.prev ? () => openChange(nav.prev!) : null, onNext: nav.next ? () => openChange(nav.next!) : null } : null;
  useEffect(() => {
    if (!detailNav) return;
    const key = (e: KeyboardEvent) => {
      const el = e.target as HTMLElement | null;
      if (el && (el.tagName === "INPUT" || el.tagName === "SELECT" || el.tagName === "TEXTAREA" || el.isContentEditable)) return;
      if (e.altKey || e.ctrlKey || e.metaKey) return;
      if (e.key === "ArrowLeft" && detailNav.onPrev) { e.preventDefault(); detailNav.onPrev(); }
      if (e.key === "ArrowRight" && detailNav.onNext) { e.preventDefault(); detailNav.onNext(); }
    };
    window.addEventListener("keydown", key);
    return () => window.removeEventListener("keydown", key);
  }, [detailNav]);

  const focusChangeset = (r: ChangesetRow) => { if (r.bbox) safeFit(map, [[r.bbox[1], r.bbox[0]], [r.bbox[3], r.bbox[2]]], { padding: pad(80), maxZoom: 15, duration: 600 }); };
  const focusTileFeature = (f: TileSyncFeature) => {
    tileDiffRef.current = f;
    tilePopRef.current?.remove();
    setSelectedTileKey(`${f.type}:${f.id}`);
    const data = featureCollectionForTileDiff(f);
    mapCacheRef.current.tileDiff = data;
    setData(map, SRC.tileDiff, data);
    const b = boundsForTileFeature(f);
    if (b) safeFit(map, b, { padding: pad(80), maxZoom: 16, duration: 600 });
  };
  const zoomAll = () => {
    const pts = list.filter((c) => isValidCoord(c.lat, c.lon)).map((c) => [Number(c.lon), Number(c.lat)] as [number, number]);
    const focusBox = focusedAreas.length ? boxOf(focusedAreas.flatMap((a) => areaBounds(a) ?? [])) : null;
    const b = focusBox ?? (boxOf(pts) ?? (areaList.length ? boxOf(areaList.flatMap((a) => areaBounds(a) ?? [])) : null));
    if (b) safeFit(map, b, { padding: pad(65), maxZoom: 11, duration: 600 });
  };
  const selectRegion = (name: string) => {
    setRegion(name);
    setSelectedKey(null);
    setAreasOn(true);
    setChangesOn(true);
    if (!map) return;
    if (name === "All") {
      const allPts = areaList.flatMap((a) => areaBounds(a) ?? []);
      const b = boxOf(allPts.length ? allPts : list.filter((c) => isValidCoord(c.lat, c.lon)).map((c) => [Number(c.lon), Number(c.lat)] as [number, number]));
      if (b) safeFit(map, b, { padding: pad(65), maxZoom: 9, duration: 600 });
      return;
    }
    const matched = areasForSelection(areaList, name);
    if (matched.length) {
      const b = boxOf(matched.flatMap((a) => areaBounds(a) ?? []));
      if (b) { safeFit(map, b, { padding: pad(60), maxZoom: 11, duration: 600 }); return; }
    }
    const pts = list.filter((c) => isValidCoord(c.lat, c.lon) && (isBorderRegion(name) || c.region.includes(name))).map((c) => [Number(c.lon), Number(c.lat)] as [number, number]);
    if (pts.length) safeFit(map, boxOf(pts), { padding: pad(60), maxZoom: 11, duration: 600 });
  };
  const focusArea = (a: OsmArea) => {
    selectRegion(a.name);
  };
  const triggerScan = async () => {
    const r = await act.run(() => runScan());
    if (r.ok) {
      setNotice(r.value.already_running ? "A scan is already queued or running." : "Overpass scan started.");
      window.setTimeout(() => health.reload(), 1200);
    }
  };
  const downloadFiltered = async (what: "csv" | "geojson") => {
    try { await downloadFile(exportUrl(filter, what), what === "csv" ? "osm_border_changes.csv" : "osm_border_changes.geojson"); setNotice(""); }
    catch (e) { setNotice(e instanceof Error ? e.message : "Download failed."); }
  };
  const toggleArea = async (a: OsmArea) => { const r = await act.run(() => patchArea(a.area_id, { active: !a.active })); if (r.ok) { areas.reload(); health.reload(); } };
  const updateAreaBorders = async (a: OsmArea, border_codes: string[]) => { const r = await act.run(() => patchArea(a.area_id, { border_codes })); if (r.ok) { areas.reload(); setNotice(`Updated border tags for "${a.name}".`); } };
  const removeArea = async () => { const gone = removing; setRemoving(null); if (!gone) return; const r = await act.run(() => deleteArea(gone.area_id)); if (r.ok) { if (region === gone.name) setRegion("All"); setNotice("Area removed. The changes already found stay in the history."); areas.reload(); } };
  const loadArea = async (a: OsmArea) => { const r = await act.run(() => backfill(30, [a.area_id])); if (r.ok) setNotice(r.value.already_running ? `"${a.name}" joined the queued history load.` : `Loading the last 30 days of "${a.name}" (no alerts).`); };
  const byEditor = (name: string) => { setTyped(name); setQ(name); setKind("All"); setSelectedKey(null); setStack([]); setDockTab("changes"); setDrawer(true); };
  const fromAlert = (a: { url: string; region: string }) => {
    const ref = parseOsmUrl(a.url);
    if (ref?.kind === "object") { setSelectedKey(null); openObject({ type: ref.type, osm_id: ref.id }); return; }
    if (ref?.kind === "changeset") { openChangeset(ref.id); return; }
    if (ref?.kind === "user") { byEditor(ref.name); return; }
    if (a.region && a.region !== "All") { selectRegion(a.region); setStack([]); setKind("Sensitive"); setDockTab("changes"); setDrawer(true); }
  };
  const startResize = (e: ReactPointerEvent<HTMLDivElement>) => {
    e.preventDefault();
    const x0 = e.clientX, w0 = width;
    const move = (ev: PointerEvent) => setWidth(clampW(w0 + ev.clientX - x0));
    const up = () => { window.removeEventListener("pointermove", move); window.removeEventListener("pointerup", up); map?.resize(); };
    window.addEventListener("pointermove", move); window.addEventListener("pointerup", up);
  };
  useEffect(() => { try { localStorage.setItem(widthKey, String(width)); } catch { /* ignore */ } map?.resize(); }, [widthKey, width, map]);

  const verdict = health.data?.overall;
  const active = health.data?.collector.active ?? null;
  const alertList = alerts.data ?? [];
  const alertCount = alertList.length, hotAlerts = alertList.filter((a) => a.sev === "high").length;
  const bcn = beacon(alertList);
  const plottedCount = useMemo(() => list.filter((c) => isValidCoord(c.lat, c.lon)).length, [list]);
  const quickAreas = useMemo(() => areaList.filter((a) => a.active).sort((x, y) => y.changes - x.changes).slice(0, 5), [areaList]);
  const totalN = total.data ?? list.length, hotN = totalHot.data ?? 0, editorsN = editorList.data?.length ?? 0;
  const kindLabel = KIND_CHIPS.find((k) => k.id === kind)?.label ?? "All";
  const regionTitle = regionLabel(region, borderList);
  const summary = `${region === "All" ? "All areas" : regionTitle} · ${periodText(period)} · ${kindLabel}${q ? ` · “${q}”` : ""}`;

  const openDrawerTab = (t: DockTab) => { setDockTab(t); setDrawer(true); };

  return (
    <section ref={root} aria-label="OSM monitor" style={{ width }} className="relative flex h-full max-w-[94vw] shrink-0 flex-col border-e bg-card" data-testid="osm-panel">
      <div role="separator" aria-orientation="vertical" aria-label="Drag to resize the panel" onPointerDown={startResize} className="absolute inset-y-0 end-0 z-10 w-1.5 cursor-col-resize hover:bg-primary/40 active:bg-primary/60" />

      <header className="flex items-center gap-1.5 border-b px-3 py-2">
        <span className={`flex h-7 w-7 shrink-0 items-center justify-center rounded-lg ${verdict?.status === "fail" ? "bg-destructive/15 text-destructive" : "bg-primary/15 text-primary"}`}><OsmIcon className="h-[18px] w-[18px]" /></span>
        <div className="min-w-0 flex-1">
          <h2 className="truncate text-sm font-semibold leading-tight">OSM monitor</h2>
          <p className="truncate text-[11px] text-muted-foreground">{plottedCount.toLocaleString()} plotted · {verdict?.status === "ok" ? "Monitor nominal" : verdict?.headline ?? "Loading…"}</p>
        </div>
        {canRun && <Button size="icon" variant="ghost" className="h-7 w-7" title="Scan OpenStreetMap now" aria-label="Scan now" disabled={act.busy} onClick={() => void triggerScan()}><ScanSearch className="h-4 w-4" /></Button>}
        <Button size="icon" variant="ghost" className="h-7 w-7" title="Refresh data" aria-label="Refresh OSM data" onClick={reloadAll}><RefreshCw className="h-4 w-4" /></Button>
        <Button size="icon" variant={current?.kind === "alerts" ? "secondary" : "ghost"} className="relative h-7 w-7" title={alertCount ? `${alertCount} alert${alertCount === 1 ? "" : "s"}: view incidents` : "No alerts"} aria-label={`Alerts: ${alertCount}`}
          onClick={() => setStack(current?.kind === "alerts" ? [] : [{ kind: "alerts" }])}>
          <Bell className="h-4 w-4" />{alertCount > 0 && <span className={`absolute -end-0.5 -top-0.5 min-w-4 rounded-full px-1 text-[10px] font-bold leading-4 text-white ${hotAlerts ? "bg-red-600" : "bg-amber-500"}`}>{alertCount > 99 ? "99+" : alertCount}</span>}
        </Button>
        <Button size="icon" variant={drawer ? "secondary" : "ghost"} className="h-7 w-7" title="Open tables drawer (Changes, Past vs now, Analytics & Health)" aria-label="Toggle OSM drawer" aria-pressed={drawer} onClick={() => setDrawer(!drawer)}><PanelBottomOpen className="h-4 w-4" /></Button>
        {canRun && <Button size="icon" variant="ghost" className="h-7 w-7" title="OSM operations (Admin)" aria-label="Open OSM operations" onClick={() => window.location.assign("/admin/osm")}><Maximize2 className="h-4 w-4" /></Button>}
        <Button size="icon" variant="ghost" className="h-7 w-7" onClick={onClose} aria-label="Close the OSM monitor panel"><X className="h-4 w-4" /></Button>
      </header>

      {active && <RunProgress compact active={active} />}

      {!current && alertCount > 0 && (
        <button
          type="button"
          onClick={() => setStack([{ kind: "alerts" }])}
          className="flex w-full items-center gap-2 border-b bg-muted/25 px-3 py-1.5 text-start text-xs transition-colors hover:bg-accent/50"
        >
          <span className={`h-2 w-2 shrink-0 rounded-full ${bcn.tone === "bad" ? "bg-red-500" : bcn.tone === "warn" ? "bg-amber-500" : "bg-emerald-500"}`} aria-hidden="true" />
          <span className="font-semibold">{bcn.title}</span>
          <span className="min-w-0 flex-1 truncate text-muted-foreground">{bcn.sub}</span>
          <span className="shrink-0 text-[11px] font-medium text-primary">Review →</span>
        </button>
      )}

      <div className="min-h-0 flex-1 space-y-4 overflow-y-auto p-3.5">
        {!current && (
          <>
            <section className="space-y-2" aria-label="Watched area">
              <div className="flex items-center justify-between gap-2">
                <span className="text-xs font-semibold uppercase tracking-wide text-muted-foreground">1 · Watched area</span>
                {canAreas && (
                  <button type="button" onClick={startAddArea} className="inline-flex items-center gap-1 text-xs font-medium text-primary hover:underline">
                    <Plus className="h-3.5 w-3.5" aria-hidden="true" />Add area
                  </button>
                )}
              </div>
              <AreaPicker areas={areaList} borders={borderList} loading={areas.loading} value={region} onSelect={selectRegion} />
              {quickAreas.length > 0 && (
                <div className="flex flex-wrap gap-1.5" aria-label="Quick region views">
                  <button type="button" onClick={() => selectRegion("All")} className={`rounded-md border px-2 py-0.5 text-[11px] transition-colors ${region === "All" ? "border-primary bg-primary/15 font-medium text-primary" : "text-muted-foreground hover:bg-accent hover:text-foreground"}`}>
                    All areas
                  </button>
                  {quickAreas.map((a) => (
                    <button key={a.area_id} type="button" onClick={() => selectRegion(a.name)} className={`max-w-[11rem] truncate rounded-md border px-2 py-0.5 text-[11px] transition-colors ${region === a.name ? "border-primary bg-primary/15 font-medium text-primary" : "text-muted-foreground hover:bg-accent hover:text-foreground"}`} title={`${a.name}: click to show boundary and plot changes`}>
                      {a.name}
                    </button>
                  ))}
                </div>
              )}
            </section>

            <section className="space-y-2" aria-label="Time range and filters">
              <span className="block text-xs font-semibold uppercase tracking-wide text-muted-foreground">2 · Time range & search</span>
              <PeriodPicker value={period} onChange={setPeriod} />
              <div className="flex items-center gap-2">
                <Input aria-label="Search changes" placeholder="Search name, editor, tag…" className="h-8 min-w-0 flex-1 text-xs" value={typed} onChange={(e) => setTyped(e.target.value)} />
                <select aria-label="Sort changes" className="h-8 w-[8rem] shrink-0 rounded-md border bg-background px-1.5 text-xs" value={sort} onChange={(e) => setSort(e.target.value as SortKey)}>{SORTS.map(([k, l]) => <option key={k} value={k}>{l}</option>)}</select>
              </div>
            </section>

            <Highlights
              counts={{ total: totalAll.data ?? totalN, hot: hotN, added: nAdded.data ?? 0, modified: nModified.data ?? 0, removed: nRemoved.data ?? 0, changesets: setList.length, editors: editorsN }}
              editors={editorList.data ?? []}
              sets={setList}
              kind={kind}
              periodWords={`${region === "All" ? "all areas" : regionTitle} · ${periodText(period)}`}
              badRange={badRange}
              showRankings={false}
              onKind={(k) => setKind(k)}
              onEditor={byEditor}
              onChangeset={(id, row) => { focusChangeset(row); openChangeset(id); }}
              onShowAll={period.days !== 0 || kind !== "All" || q ? () => { setKind("All"); setPeriod({ days: 0, from: "", to: "" }); setTyped(""); setQ(""); } : undefined}
              footer={(
                <div className="flex flex-wrap items-center justify-between gap-2 text-xs">
                  <button type="button" onClick={() => openDrawerTab("changes")} className="inline-flex items-center gap-1.5 font-medium text-primary hover:underline">
                    <Table2 className="h-3.5 w-3.5" aria-hidden="true" />Changes ({totalN.toLocaleString()})
                  </button>
                  <div className="flex items-center gap-3">
                    <button type="button" onClick={() => openDrawerTab("compare")} className="inline-flex items-center gap-1 text-muted-foreground hover:text-foreground">
                      <GitCompare className="h-3.5 w-3.5" aria-hidden="true" />Past vs now
                    </button>
                    <button type="button" onClick={() => openDrawerTab("analytics")} className="inline-flex items-center gap-1 text-muted-foreground hover:text-foreground">
                      <Activity className="h-3.5 w-3.5" aria-hidden="true" />Analytics & Health
                    </button>
                  </div>
                </div>
              )}
            />

            <section className="flex flex-wrap items-center gap-2 rounded-lg border bg-muted/20 px-3 py-2 text-xs" aria-label="Map controls">
              <label className="flex items-center gap-1.5"><input type="checkbox" checked={areasOn} onChange={(e) => setAreasOn(e.target.checked)} />Areas</label>
              <label className="flex items-center gap-1.5"><input type="checkbox" checked={changesOn} onChange={(e) => setChangesOn(e.target.checked)} />Changes</label>
              <label className="flex items-center gap-1.5" title="Show one pin for each monitored region (points only, no polygons)"><input type="checkbox" checked={pinsOn} onChange={(e) => setPinsOn(e.target.checked)} />Region pins</label>
              <span className="ms-auto flex items-center gap-1">
                <Button size="sm" variant="ghost" className="h-7 px-2 text-xs" onClick={zoomAll} title="Fit map to selected area and changes"><Crosshair className="me-1 h-3.5 w-3.5" aria-hidden="true" />Fit</Button>
                <DropdownMenu>
                  <DropdownMenuTrigger asChild><Button size="sm" variant="ghost" className="h-7 px-2 text-xs"><Download className="me-1 h-3.5 w-3.5" aria-hidden="true" />Export</Button></DropdownMenuTrigger>
                  <DropdownMenuContent align="end"><DropdownMenuLabel>Filtered changes</DropdownMenuLabel><DropdownMenuItem onSelect={() => void downloadFiltered("csv")}>CSV</DropdownMenuItem><DropdownMenuItem onSelect={() => void downloadFiltered("geojson")}>GeoJSON</DropdownMenuItem></DropdownMenuContent>
                </DropdownMenu>
              </span>
            </section>
          </>
        )}

        {current && (current.kind === "object" || current.kind === "changeset") && (
          <div className="space-y-2">
            <button type="button" onClick={() => setStack([])} title="Back to overview" className="flex w-full items-center gap-2 rounded-lg border px-3 py-1.5 text-start text-xs hover:bg-accent/50">
              <span className="font-semibold">Overview</span><span className="min-w-0 flex-1 truncate text-muted-foreground">{summary}</span><span className="text-primary">Back</span>
            </button>
            {current.kind === "object" && (
              <div className="flex flex-wrap items-center gap-2 rounded-lg border bg-muted/20 px-2.5 py-1.5 text-xs">
                <div role="tablist" aria-label="Compare geometry mode" className="flex rounded border bg-background p-0.5">
                  {([["diff", "Difference"], ["both", "Past & Now"]] as const).map(([id, l]) => <button key={id} role="tab" type="button" aria-selected={mode === id} onClick={() => setMode(id)} className={`rounded px-2 py-0.5 ${mode === id ? "bg-primary text-primary-foreground" : "text-muted-foreground hover:text-foreground"}`}>{l}</button>)}
                </div>
                {mode === "both" && <label className="flex items-center gap-1"><input type="checkbox" checked={blink} onChange={(e) => setBlink(e.target.checked)} />Blink</label>}
                <Button size="sm" variant="ghost" className="ms-auto h-6 px-2 text-xs" onClick={clearLayers} disabled={!hist && !layerState.loading}><Eraser className="me-1 h-3 w-3" aria-hidden="true" />Clear</Button>
              </div>
            )}
          </div>
        )}
        {current?.kind === "object" && <ObjectDetail target={current.target} state={hist} loading={layerState.loading} error={layerState.error} pastLoading={layerState.pastLoading} pastError={layerState.pastError} onRetryPast={() => hist && void showVersions(current.target.type, current.target.osm_id, undefined, { past: hist.past, now: hist.now }, hist.h)} onBack={back} onRetry={() => void showVersions(current.target.type, current.target.osm_id, current.target.version)}
          onPick={(pick) => void showVersions(current.target.type, current.target.osm_id, undefined, pick, hist?.h)} onChangeset={openChangeset} nav={detailNav} />}
        {current?.kind === "add-area" && <AddAreaView map={map} existing={areaList} limits={areas.data?.limits ?? null} borders={borderList} onBack={() => setStack([])} onSaved={(m) => { setNotice(m); areas.reload(); health.reload(); }} />}
        {current?.kind === "changeset" && <ChangesetPanel id={current.id} onClose={back} onOpenObject={openObject} />}
        {current?.kind === "alerts" && (
          <div className="space-y-2" data-testid="osm-alerts">
            <div className="flex items-center gap-2"><Button size="icon" variant="ghost" className="h-8 w-8" onClick={back} aria-label="Back"><ArrowLeft className="h-4 w-4" /></Button>
              <div><h3 className="text-sm font-semibold">Alerts</h3><p className="text-xs text-muted-foreground">{alertCount ? `${alertCount} incident${alertCount === 1 ? "" : "s"} in the last 30 days. Click one to open it here.` : "Nothing to report."}</p></div></div>
            <ErrorNote error={alerts.error} onRetry={alerts.reload} />
            {alerts.loading && !alerts.data && <Spinner />}
            {alerts.data && alerts.data.length === 0 && <p className="rounded-md border p-4 text-center text-sm text-muted-foreground">No incidents. The monitored borders are quiet.</p>}
            <ul className="space-y-2">
              {(alerts.data ?? []).map((a) => {
                const ref = parseOsmUrl(a.url);
                const hint = ref?.kind === "object" ? "Open its history and show it on the map" : ref?.kind === "changeset" ? "Open the changeset" : ref?.kind === "user" ? "Show this editor's changes" : "Show this area's changes";
                return (
                  <li key={a.id}>
                    <button type="button" onClick={() => fromAlert(a)} className={`w-full rounded-lg border border-s-4 p-3 text-start text-sm transition-colors hover:bg-accent/50 ${a.sev === "high" ? "border-s-destructive" : "border-s-amber-500"}`}>
                      <span className="flex flex-wrap items-center gap-2"><b>{a.rule}</b><span className="text-xs text-muted-foreground">· {a.region}</span><Badge tone={a.sev === "high" ? "bad" : "warn"} icon={false}>{a.sev.toUpperCase()}</Badge></span>
                      <span className="mt-1 block text-xs">{a.msg}</span>
                      <span className="mt-1 flex items-center justify-between text-xs text-muted-foreground"><span>{ago(a.ts)}</span><span className="text-primary">{hint} →</span></span>
                    </button>
                  </li>
                );
              })}
            </ul>
          </div>
        )}
        <ErrorNote error={!current ? changes.error ?? sets.error : null} onRetry={() => { changes.reload(); sets.reload(); }} />
      </div>

      {notice && <p role="status" className="absolute inset-x-3 bottom-3 z-10 flex items-center gap-2 rounded-md border bg-background p-2 text-xs shadow-lg">{notice}<button type="button" className="ms-auto underline" onClick={() => setNotice("")}>Close</button></p>}
      {drawer && (
        <OsmDrawer anchorRef={root} tab={dockTab} onTab={setDockTab} onClose={() => setDrawer(false)} height={drawerH} onHeight={setDrawerH} panelWidth={width} onPanelWidth={setWidth} filter={filter} rows={list} total={totalN} loadingMore={loadingMore} onLoadMore={() => void loadMore()} loading={changes.loading} selectedKey={selectedKey} selectedTileKey={selectedTileKey}
          sort={sort} onSort={setSort} onOpen={openChange} onChangeset={(id) => openChangeset(id)} onEditor={byEditor} onRegion={selectRegion} onOpenObject={openObject} onFocusChangeset={focusChangeset} onFocusTileFeature={focusTileFeature}
          areas={areaList} borders={borderList} areasLoading={areas.loading} busy={act.busy} canAddAreas={canAreas} onAddArea={startAddArea} onToggleArea={(a) => void toggleArea(a)} onRemoveArea={setRemoving} onFocusArea={focusArea} onLoadArea={canRun ? (a) => void loadArea(a) : undefined} onUpdateAreaBorders={canAreas ? (a, codes) => void updateAreaBorders(a, codes) : undefined} />
      )}
      <ConfirmDialog open={Boolean(removing)} onOpenChange={(o) => !o && setRemoving(null)} title="Remove this area?" description={`${removing?.name ?? ""} stops being watched. The changes already found stay in the history.`} confirmLabel="Remove" destructive onConfirm={removeArea} />
    </section>
  );
}
