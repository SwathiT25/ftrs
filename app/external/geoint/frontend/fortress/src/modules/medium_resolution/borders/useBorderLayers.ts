import { useEffect, useRef } from "react";
import maplibregl from "maplibre-gl";
import { BORDER_COLORS, FALLBACK_BORDER_COLOR, PART_COLORS, type LineCollection, type TargetCollection } from "../../../lib/borders";
import { tileSquaresInView, type TileRunList } from "../../../lib/tilemath";

export interface BorderLayerState {
  lines: LineCollection | null;
  /** Corridor tiles already turned into polygons (`runsToPolygons`), per part. */
  tiles: { border: GeoJSON.FeatureCollection; india: GeoJSON.FeatureCollection; foreign: GeoJSON.FeatureCollection } | null;
  /** Borders to highlight; `null` = all of them. */
  selected: ReadonlySet<string> | null;
  /** The same corridor tiles as runs `[row, firstX, lastX]`: drawn as one box (four sides) per tile once the map is zoomed in. */
  runs: { border: TileRunList; india: TileRunList; foreign: TileRunList } | null;
  show: { chevrons: boolean; glow: boolean; tiles: boolean; targets: boolean };
  targets: TargetCollection | null;
}

const P = "fz-border";
const SRC = { lines: `${P}-lines`, border: `${P}-tiles-border`, india: `${P}-tiles-india`, foreign: `${P}-tiles-foreign`, targets: `${P}-targets`,
  gridBorder: `${P}-grid-border`, gridIndia: `${P}-grid-india`, gridForeign: `${P}-grid-foreign` };
const PARTS = ["foreign", "india", "border"] as const;
const GRID_SRC = { border: SRC.gridBorder, india: SRC.gridIndia, foreign: SRC.gridForeign } as const;
/** From this zoom on every tile is drawn as its own box (a zoom-15 tile is 16 px wide at zoom 11). */
const GRID_MIN_ZOOM = 11;
const LAYERS = [
  `${P}-tiles-foreign-fill`, `${P}-grid-foreign-line`, `${P}-tiles-india-fill`, `${P}-grid-india-line`, `${P}-tiles-border-fill`, `${P}-grid-border-line`,
  `${P}-targets-fill`, `${P}-targets-line`, `${P}-glow`, `${P}-line`, `${P}-chevrons`, `${P}-image-raster`, `${P}-image-outline`,
];
const CHEVRON = `${P}-chevron`;
const EMPTY: GeoJSON.FeatureCollection = { type: "FeatureCollection", features: [] };

const colorMatch = (): maplibregl.ExpressionSpecification => ["match", ["get", "CODE"], ...Object.entries(BORDER_COLORS).flat(), FALLBACK_BORDER_COLOR] as unknown as maplibregl.ExpressionSpecification;

/** A chevron on each side of the line, pointing away from it (the original atlas' "dual-side chevrons"), as an SDF icon so each border keeps its colour. */
function chevronImage(): ImageData {
  const size = 96, c = size / 2, offset = 15, wing = 10;     // drawn at 2x: 7.5 px from the line, 5 px wings
  const canvas = document.createElement("canvas");
  canvas.width = canvas.height = size;
  const ctx = canvas.getContext("2d")!;
  ctx.strokeStyle = "#fff";
  ctx.lineWidth = 3.4;
  ctx.lineCap = ctx.lineJoin = "round";
  for (const side of [-1, 1]) {
    ctx.beginPath();
    ctx.moveTo(c - wing, c + side * offset);
    ctx.lineTo(c, c + side * (offset + wing));
    ctx.lineTo(c + wing, c + side * offset);
    ctx.stroke();
  }
  return ctx.getImageData(0, 0, size, size);
}

function ensure(map: maplibregl.Map): void {
  const geo = (id: string) => { if (!map.getSource(id)) map.addSource(id, { type: "geojson", data: EMPTY }); };
  for (const id of Object.values(SRC)) geo(id);
  if (!map.hasImage(CHEVRON)) map.addImage(CHEVRON, chevronImage(), { sdf: true, pixelRatio: 2 });
  const add = (layer: maplibregl.LayerSpecification) => { if (!map.getLayer(layer.id)) map.addLayer(layer); };
  const zoomFade = (high: number, low: number): maplibregl.ExpressionSpecification => ["interpolate", ["linear"], ["zoom"], 5, high, 11, low];
  for (const part of PARTS) {
    // No seams between the row rectangles, and no per-row outlines until the map is close enough to read individual tiles: the strip looks like one smooth band.
    add({ id: `${P}-tiles-${part}-fill`, type: "fill", source: SRC[part], paint: { "fill-color": PART_COLORS[part].fill, "fill-opacity": part === "border" ? 1 : zoomFade(1, 0.5), "fill-antialias": false } });
    // each tile is its own square, so all four sides show (the fill above is merged per row and has no outlines)
    add({ id: `${P}-grid-${part}-line`, type: "line", source: GRID_SRC[part], minzoom: GRID_MIN_ZOOM, paint: { "line-color": PART_COLORS[part].line, "line-width": ["interpolate", ["linear"], ["zoom"], GRID_MIN_ZOOM, 0.5, 15, 1.4], "line-opacity": 0.95 } });
  }
  add({ id: `${P}-targets-fill`, type: "fill", source: SRC.targets, paint: { "fill-color": ["case", ["get", "queued"], "#10b981", "#f59e0b"], "fill-opacity": 0.28 } });
  add({ id: `${P}-targets-line`, type: "line", source: SRC.targets, paint: { "line-color": ["case", ["get", "queued"], "#10b981", "#f59e0b"], "line-width": 1.2 } });
  add({ id: `${P}-glow`, type: "line", source: SRC.lines, layout: { "line-cap": "round", "line-join": "round" }, paint: { "line-color": colorMatch(), "line-width": 11, "line-blur": 4, "line-opacity": 0.16 } });
  add({ id: `${P}-line`, type: "line", source: SRC.lines, layout: { "line-cap": "round", "line-join": "round" }, paint: { "line-color": colorMatch(), "line-width": 3.25, "line-opacity": 0.96 } });
  add({ id: `${P}-chevrons`, type: "symbol", source: SRC.lines, layout: { "symbol-placement": "line", "symbol-spacing": 56, "icon-image": CHEVRON, "icon-rotation-alignment": "map", "icon-allow-overlap": true, "icon-ignore-placement": true, "icon-size": 1.25 }, paint: { "icon-color": colorMatch(), "icon-opacity": 0.85 } });
}

/** Everything is removed again when the panel closes, so the map is exactly as it was. */
function teardown(map: maplibregl.Map): void {
  if (!map.getStyle()) return;
  for (const id of LAYERS) if (map.getLayer(id)) map.removeLayer(id);
  for (const id of Object.values(SRC)) if (map.getSource(id)) map.removeSource(id);
  if (map.hasImage(CHEVRON)) map.removeImage(CHEVRON);
}

const setVisible = (map: maplibregl.Map, ids: string[], visible: boolean) => ids.forEach((id) => map.getLayer(id) && map.setLayoutProperty(id, "visibility", visible ? "visible" : "none"));
const setData = (map: maplibregl.Map, id: string, data: GeoJSON.FeatureCollection | null) => (map.getSource(id) as maplibregl.GeoJSONSource | undefined)?.setData(data ?? EMPTY);

/** Draw the tiles inside the current view as separate boxes (nothing when zoomed out or when there is no corridor). */
function refreshGrid(map: maplibregl.Map, runs: BorderLayerState["runs"]): void {
  if (!map.getSource(SRC.gridBorder)) return;
  const draw = !!runs && map.getZoom() >= GRID_MIN_ZOOM;
  const b = map.getBounds();
  const view = { west: b.getWest(), south: b.getSouth(), east: b.getEast(), north: b.getNorth() };
  for (const part of PARTS) setData(map, GRID_SRC[part], draw && runs ? tileSquaresInView(runs[part], view) : null);
}

function apply(map: maplibregl.Map, s: BorderLayerState): void {
  if (!map.getSource(SRC.lines)) return;
  setVisible(map, [`${P}-chevrons`], s.show.chevrons);
  setVisible(map, [`${P}-glow`], s.show.glow);
  setVisible(map, LAYERS.filter((id) => id.includes("tiles") || id.includes("grid")), s.show.tiles);
  setVisible(map, [`${P}-targets-fill`, `${P}-targets-line`], s.show.targets);
  // With a selection, render only the checked borders.  With no selection,
  // remove the filter so the initial map shows the complete border network.
  const selectedFilter = s.selected
    ? ["in", ["get", "CODE"], ["literal", [...s.selected]]] as unknown as maplibregl.FilterSpecification
    : null;
  for (const id of [`${P}-line`, `${P}-glow`, `${P}-chevrons`]) map.setFilter(id, selectedFilter);
  map.setPaintProperty(`${P}-line`, "line-opacity", 0.96);
  map.setPaintProperty(`${P}-line`, "line-width", 3.25);
  map.setPaintProperty(`${P}-glow`, "line-opacity", 0.16);
  map.setPaintProperty(`${P}-chevrons`, "icon-opacity", 0.85);
}

export function useBorderLayers(map: maplibregl.Map | null, state: BorderLayerState): void {
  const latest = useRef(state);
  latest.current = state;

  // create the layers (again after a basemap switch) and remove them on unmount
  useEffect(() => {
    if (!map) return;
    const build = () => {
      ensure(map);
      const s = latest.current;
      setData(map, SRC.lines, s.lines);
      setData(map, SRC.border, s.tiles?.border ?? null);
      setData(map, SRC.india, s.tiles?.india ?? null);
      setData(map, SRC.foreign, s.tiles?.foreign ?? null);
      setData(map, SRC.targets, s.targets);
      refreshGrid(map, s.runs);
      apply(map, s);
    };
    // `isStyleLoaded()` is false while tiles are still loading, so just try: MapLibre only refuses while the style itself is not ready
    const tryBuild = () => { try { build(); return true; } catch { return false; } };
    const retry = () => { if (tryBuild()) map.off("styledata", retry); };
    if (!tryBuild()) map.on("styledata", retry);
    const onStyle = () => { tryBuild(); };
    map.on("style.load", onStyle);
    const onMove = () => refreshGrid(map, latest.current.runs);
    map.on("moveend", onMove);
    return () => { map.off("styledata", retry); map.off("style.load", onStyle); map.off("moveend", onMove); teardown(map); };
  }, [map]);

  useEffect(() => { if (map?.getSource(SRC.lines)) setData(map, SRC.lines, state.lines); }, [map, state.lines]);
  useEffect(() => { if (!map?.getSource(SRC.border)) return; setData(map, SRC.border, state.tiles?.border ?? null); setData(map, SRC.india, state.tiles?.india ?? null); setData(map, SRC.foreign, state.tiles?.foreign ?? null); }, [map, state.tiles]);
  useEffect(() => { if (map?.getSource(SRC.targets)) setData(map, SRC.targets, state.targets); }, [map, state.targets]);
  useEffect(() => { if (map) refreshGrid(map, state.runs); }, [map, state.runs]);
  useEffect(() => { if (map) apply(map, state); }, [map, state.selected, state.show]);   // eslint-disable-line react-hooks/exhaustive-deps
}
