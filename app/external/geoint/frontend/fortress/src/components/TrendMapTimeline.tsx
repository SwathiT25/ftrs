import { useAppStore, DEFAULT_LAYER_STYLE } from "@geoint/core";
import { acquireMosaicLayer, releaseMosaicLayer, type MosaicId } from "@geoint/plugins";
import type { MapController } from "@geoint/map";
import type { FeatureCollection } from "geojson";
import type { Map as MapLibreMap } from "maplibre-gl";
import { Loader2 } from "lucide-react";
import React, { useCallback, useEffect, useRef, useState } from "react";
import { createPortal } from "react-dom";
import { fetchMosaicBbox } from "@app/lib/assistant/cd-outputs-client";
import { addMosaicLayer, prefetchMosaic } from "@app/lib/mosaic-layer";
import type { MosaicBbox } from "@app/lib/assistant/cd-outputs-client";
import type { TrendTimelineFrame } from "../types/trend-analysis";
import { CHANGE_RED } from "../review/layers";
import { closeBeforeAfterCompare, openBeforeAfterCompare } from "./BeforeAfterCompareOverlay";

export type OverlayMode = "progressive" | "cumulative";
export type TrendMapLoadState = "idle" | "loading" | "ready" | "error";

interface TrendMapTimelineProps {
  mapControllerRef: React.RefObject<MapController | null>;
  locationId: number;
  locationName: string;
  /** Start of the analysed period, so the map's cumulative layer matches the graph. */
  periodStart: string;
  frame: TrendTimelineFrame | null;
  frames: TrendTimelineFrame[];
  selectedIndex: number;
  playing: boolean;
  /** progressive = new change on the selected date; cumulative = unique change up to it. */
  overlayMode: OverlayMode;
  imageryOpacity?: number;
  imageryVisible?: boolean;
  overlayOpacity?: number;
  overlayVisible?: boolean;
  /** Reports each frame's load progress so playback can wait for the map. */
  onLoadStateChange?: (state: TrendMapLoadState) => void;
}

type ActiveMosaic = { mosaicId: MosaicId; layerId: string };
type MapLoadState = TrendMapLoadState;
// Warm upcoming frames so playback rarely waits on a cold fetch, and only load the frame a scrub settles on.
const PREFETCH_LOOKAHEAD = 4;
const SCRUB_DEBOUNCE_MS = 150;
// Smooth crossfade like the mosaic timeline: the new frame dissolves in while the old one dissolves out.
const CROSSFADE_MS = 400;
const CROSSFADE_STEPS = 12;
const GEOMETRY_CACHE_MAX = 96;

const OVERLAY_STYLE: Record<OverlayMode, Partial<typeof DEFAULT_LAYER_STYLE>> = {
  progressive: {
    fillColor: CHANGE_RED,
    strokeColor: CHANGE_RED,
    fillOpacity: 0.46,
    strokeWidth: 1,
  },
  cumulative: {
    // The initial view is cumulative, so it must use the same change-red
    // visual language as a clicked daily observation.
    fillColor: CHANGE_RED,
    strokeColor: CHANGE_RED,
    fillOpacity: 0.34,
    strokeWidth: 1,
  },
};

function dmy(iso: string): string {
  const match = /^(\d{4})-(\d{2})-(\d{2})/.exec(iso);
  return match ? `${match[3]}-${match[2]}-${match[1]}` : iso;
}

type TrendGeometry = { progressive: FeatureCollection; cumulative: FeatureCollection };

const geometryCache = new Map<string, Promise<TrendGeometry>>();

function splitGeometry(collection: FeatureCollection): TrendGeometry {
  const pick = (mode: OverlayMode): FeatureCollection => ({
    type: "FeatureCollection",
    features: collection.features.filter((feature) => feature.properties?.mode === mode),
  });
  return { progressive: pick("progressive"), cumulative: pick("cumulative") };
}

async function requestGeometry(url: string, signal?: AbortSignal): Promise<Response> {
  return fetch(url, { signal, cache: "no-store" });
}

async function fetchTrendGeometry(locationId: number, date: string, periodStart: string, signal?: AbortSignal): Promise<TrendGeometry> {
  const query = (mode: string) => `/trend/timeline/geometry?${new URLSearchParams({ location_id: String(locationId), date, mode, start_date: periodStart })}`;
  const response = await requestGeometry(query("both"), signal);
  if (response.ok) return splitGeometry((await response.json()) as FeatureCollection);
  if (response.status === 422) {
    // Older server without the combined mode: ask for each layer separately.
    const [daily, cumulative] = await Promise.all(["progressive", "cumulative"].map(async (mode) => {
      const single = await requestGeometry(query(mode), signal);
      if (!single.ok) throw new Error((await single.text().catch(() => "")) || "Could not load change overlay");
      return (await single.json()) as FeatureCollection;
    }));
    return { progressive: daily, cumulative };
  }
  throw new Error((await response.text().catch(() => "")) || "Could not load change overlay");
}

/** One shared request per (place, period, date); reused by playback look-ahead. */
function loadTrendGeometry(locationId: number, date: string, periodStart: string): Promise<TrendGeometry> {
  const key = `${locationId}|${periodStart}|${date}`;
  const cached = geometryCache.get(key);
  if (cached) return cached;
  const request = fetchTrendGeometry(locationId, date, periodStart);
  geometryCache.set(key, request);
  request.catch(() => geometryCache.delete(key));
  while (geometryCache.size > GEOMETRY_CACHE_MAX) {
    const oldest = geometryCache.keys().next().value;
    if (oldest === undefined) break;
    geometryCache.delete(oldest);
  }
  return request;
}

function prefetchFrame(locationId: number, periodStart: string, frame: TrendTimelineFrame): void {
  void loadTrendGeometry(locationId, frame.date, periodStart).catch(() => undefined);
  prefetchMosaic(frame.mosaic_id);               // tiles: just ask the server to prepare them; the whole picture only when tiles are not possible
}

function waitForMap(ref: React.RefObject<MapController | null>, signal: AbortSignal): Promise<MapLibreMap> {
  return new Promise((resolve, reject) => {
    let attempts = 0;
    const check = () => {
      if (signal.aborted) {
        reject(new DOMException("Cancelled", "AbortError"));
        return;
      }
      const map = ref.current?.getMap();
      if (map) {
        resolve(map);
        return;
      }
      attempts += 1;
      if (attempts > 80) {
        reject(new Error("The map is still starting. Try loading the observation again."));
        return;
      }
      window.setTimeout(check, 50);
    };
    check();
  });
}

function updateGeoJsonLayer(
  mode: OverlayMode,
  data: FeatureCollection,
  layerIds: React.MutableRefObject<Record<OverlayMode, string | null>>,
  visible: boolean,
): void {
  const store = useAppStore.getState();
  let layerId = layerIds.current[mode];
  if (!layerId || !store.layers.some((layer) => layer.id === layerId)) {
    layerId = store.addGeoJsonLayer(`Trend · ${mode === "progressive" ? "new change" : "change to date"}`, data);
    layerIds.current[mode] = layerId;
  } else {
    store.updateLayer(layerId, { geojson: data, visible });
  }
  const layer = useAppStore.getState().layers.find((candidate) => candidate.id === layerId);
  if (layer) {
    store.updateLayer(layerId, {
      style: { ...DEFAULT_LAYER_STYLE, ...layer.style, ...OVERLAY_STYLE[mode] },
      visible,
    });
  }
  // The selected mosaic is also a first-class map layer. Always put the
  // change overlays above it so a valid GeoJSON response cannot disappear
  // underneath the imagery after a date switch or layer refresh.
  const latest = useAppStore.getState();
  const topIndex = latest.layers.length - 1;
  if (layerId && latest.layers.findIndex((candidate) => candidate.id === layerId) !== topIndex) {
    latest.moveLayer(layerId, topIndex);
  }
}

interface Crossfade { finish: () => void }

/** Dissolve `fadeIn` layers in while `fadeOut` layers dissolve out, then release the old mosaics. */
function crossfade(fadeIn: string[], fadeOut: ActiveMosaic[], onDone: () => void, targetOpacity = 1): Crossfade {
  const setOpacity = (id: string, value: number) => {
    try { useAppStore.getState().updateLayer(id, { opacity: value }); } catch { /* layer already gone */ }
  };
  let done = false;
  let step = 0;
  fadeIn.forEach((id) => setOpacity(id, 0));
  const finish = () => {
    if (done) return;
    done = true;
    window.clearInterval(timer);
    fadeIn.forEach((id) => setOpacity(id, targetOpacity));
    for (const old of fadeOut) {
      try { releaseMosaicLayer(old.mosaicId); } catch { /* already released */ }
    }
    onDone();
  };
  const timer = window.setInterval(() => {
    step += 1;
    const t = Math.min(1, step / CROSSFADE_STEPS);
    fadeIn.forEach((id) => setOpacity(id, t * targetOpacity));
    fadeOut.forEach((old) => setOpacity(old.layerId, (1 - t) * targetOpacity));
    if (t >= 1) finish();
  }, CROSSFADE_MS / CROSSFADE_STEPS);
  return { finish };
}

export function TrendMapTimeline({
  mapControllerRef,
  locationId,
  locationName,
  periodStart,
  frame: requestedFrame,
  frames,
  selectedIndex,
  playing,
  overlayMode,
  imageryOpacity = 1,
  imageryVisible = true,
  overlayOpacity = 0.9,
  overlayVisible = true,
  onLoadStateChange,
}: TrendMapTimelineProps) {
  const activeMosaicRef = useRef<ActiveMosaic | null>(null);
  const activeBeforeMosaicRef = useRef<ActiveMosaic | null>(null);
  const overlayLayerIds = useRef<Record<OverlayMode, string | null>>({ progressive: null, cumulative: null });
  const fitLocationRef = useRef<number | null>(null);
  const crossfadeRef = useRef<Crossfade | null>(null);
  const [geometry, setGeometry] = useState<TrendGeometry | null>(null);
  const [mapContainer, setMapContainer] = useState<HTMLElement | null>(null);
  const [mapLoadState, setMapLoadState] = useState<MapLoadState>("idle");
  // While scrubbing, only the frame the user settles on is loaded. During playback every frame loads at once.
  const [frame, setFrame] = useState<TrendTimelineFrame | null>(requestedFrame);

  const reportState = useCallback((nextState: MapLoadState) => {
    setMapLoadState(nextState);
    onLoadStateChange?.(nextState);
  }, [onLoadStateChange]);

  useEffect(() => {
    if (playing || !requestedFrame || !frame) {
      setFrame(requestedFrame);
      return;
    }
    const timer = window.setTimeout(() => setFrame(requestedFrame), SCRUB_DEBOUNCE_MS);
    return () => window.clearTimeout(timer);
    // `frame` is intentionally omitted: it only matters on the first selection.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [requestedFrame, playing]);

  // Report "loading" immediately for a pending scrub so playback never advances past an unloaded frame.
  useEffect(() => {
    if (requestedFrame && frame && requestedFrame !== frame) reportState("loading");
  }, [requestedFrame, frame, reportState]);

  useEffect(() => {
    let timer: number | undefined;
    let attempts = 0;
    const attach = () => {
      const container = mapControllerRef.current?.getMap()?.getContainer() ?? null;
      if (container) {
        setMapContainer(container);
        return;
      }
      if (attempts++ < 80) timer = window.setTimeout(attach, 50);
    };
    attach();
    return () => {
      if (timer !== undefined) window.clearTimeout(timer);
      setMapContainer(null);
    };
  }, [mapControllerRef, locationId]);

  useEffect(() => {
    fitLocationRef.current = null;
  }, [locationId]);

  // A new timeline may carry fresher results; never serve overlays from the previous one.
  useEffect(() => {
    geometryCache.clear();
  }, [frames, periodStart]);

  // Warm the next frames (imagery + overlays) while the current one is on screen.
  useEffect(() => {
    for (let ahead = 1; ahead <= PREFETCH_LOOKAHEAD; ahead += 1) {
      const upcoming = frames[selectedIndex + ahead];
      if (upcoming) prefetchFrame(locationId, periodStart, upcoming);
    }
  }, [frames, locationId, periodStart, selectedIndex]);

  useEffect(() => {
    if (!frame) {
      reportState("idle");
      return;
    }

    const controller = new AbortController();
    let alive = true;
    const mosaicId = frame.mosaic_id;
    const beforeMosaicId: MosaicId | null = frame.before_mosaic_id != null && String(frame.before_mosaic_id) !== String(mosaicId)
      ? frame.before_mosaic_id
      : null;

    const load = async () => {
      reportState("loading");
      try {
        const map = await waitForMap(mapControllerRef, controller.signal);
        closeBeforeAfterCompare();
        const bboxPromise = fetchMosaicBbox(mosaicId);
        const beforeBboxPromise: Promise<MosaicBbox | null> = beforeMosaicId
          ? fetchMosaicBbox(beforeMosaicId).catch(() => null)
          : Promise.resolve(null);
        // The geometry is the source of truth for what the analyst must see,
        // even when a summary row's `has_change` flag is out of sync.
        const geometryPromise = loadTrendGeometry(locationId, frame.date, periodStart);

        const afterAcquirePromise = acquireMosaicLayer(mosaicId, async () => {
          const bbox = await bboxPromise;
          return addMosaicLayer(`${locationName} · ${dmy(frame.date)}`, mosaicId, bbox, { visible: true });
        });
        const beforeAcquirePromise = beforeMosaicId
          ? acquireMosaicLayer(beforeMosaicId, async () => {
            const bbox = await beforeBboxPromise;
            if (!bbox) throw new Error("The comparison image is unavailable");
            return addMosaicLayer(`Compared before · ${dmy(frame.before_date ?? "")}`, beforeMosaicId, bbox, { visible: true });
          }).catch(() => null)
          : Promise.resolve(null);
        // Imagery and overlays are fetched together so they appear together.
        const [{ layerId }, beforeResult, loadedGeometry] = await Promise.all([afterAcquirePromise, beforeAcquirePromise, geometryPromise]);

        if (!alive || controller.signal.aborted) {
          releaseMosaicLayer(mosaicId);
          if (beforeMosaicId && beforeResult) releaseMosaicLayer(beforeMosaicId);
          return;
        }

        const bbox = await bboxPromise;
        if (!alive || controller.signal.aborted) {
          releaseMosaicLayer(mosaicId);
          if (beforeMosaicId && beforeResult) releaseMosaicLayer(beforeMosaicId);
          return;
        }
        if (fitLocationRef.current !== locationId) {
          fitLocationRef.current = locationId;
          map.fitBounds([[bbox.west, bbox.south], [bbox.east, bbox.north]], {
            padding: { top: 72, right: 56, bottom: 72, left: 56 },
            maxZoom: 17,
            duration: 700,
          });
        }

        // Settle any fade still running from the previous frame, then dissolve
        // the new frame in over the old one (the mosaic timeline's behaviour).
        crossfadeRef.current?.finish();
        const fadeIn: string[] = [];
        const fadeOut: ActiveMosaic[] = [];
        const swap = (current: ActiveMosaic | null, nextId: MosaicId, nextLayerId: string) => {
          if (current && current.mosaicId === nextId) releaseMosaicLayer(current.mosaicId); // balance the extra reference acquire took
          else {
            fadeIn.push(nextLayerId);
            if (current) fadeOut.push(current);
          }
          return { mosaicId: nextId, layerId: nextLayerId };
        };
        activeMosaicRef.current = swap(activeMosaicRef.current, mosaicId, layerId);
        useAppStore.getState().updateLayer(layerId, { visible: imageryVisible });
        if (beforeMosaicId && beforeResult) {
          activeBeforeMosaicRef.current = swap(activeBeforeMosaicRef.current, beforeMosaicId, beforeResult.layerId);
          useAppStore.getState().updateLayer(beforeResult.layerId, { visible: !playing && imageryVisible });
        } else if (activeBeforeMosaicRef.current) {
          fadeOut.push(activeBeforeMosaicRef.current);
          activeBeforeMosaicRef.current = null;
        }

        const openCompare = () => {
          if (!alive || !beforeMosaicId || !beforeResult || !frame.before_date || playing) return;
          openBeforeAfterCompare({
            beforeLayerId: beforeResult.layerId,
            afterLayerId: layerId,
            beforeLabel: `${dmy(frame.before_date)}${frame.before_source === "detected_pair" ? " · compared" : " · previous"}`,
            afterLabel: `${dmy(frame.date)} · present`,
          });
        };
        const onFadeDone = () => {
          if (!playing) openCompare();
        };
        if (fadeIn.length || fadeOut.length) {
          crossfadeRef.current = crossfade(fadeIn, fadeOut, onFadeDone, imageryOpacity);
        } else {
          useAppStore.getState().updateLayer(layerId, { opacity: imageryOpacity, visible: imageryVisible });
          if (!playing) openCompare();
        }
        // The overlay layers are applied by the effect below, so switching
        // Cumulative / Progressive never reloads the imagery.
        setGeometry({ progressive: loadedGeometry.progressive, cumulative: loadedGeometry.cumulative });
        reportState("ready");
      } catch (error) {
        if (!alive || controller.signal.aborted) return;
        console.warn("Trend observation failed to load", error);
        reportState("error");
      }
    };

    void load();
    return () => {
      alive = false;
      controller.abort();
      closeBeforeAfterCompare();
    };
  }, [frame, imageryOpacity, imageryVisible, locationId, locationName, mapControllerRef, periodStart, playing, reportState]);

  // Sync layer properties (opacity & visibility) dynamically
  useEffect(() => {
    const active = activeMosaicRef.current;
    if (active) {
      useAppStore.getState().updateLayer(active.layerId, {
        opacity: imageryOpacity,
        visible: imageryVisible,
      });
    }
  }, [imageryOpacity, imageryVisible]);

  // Show exactly one change overlay: new change on this date (progressive) or everything to date (cumulative).
  useEffect(() => {
    if (!geometry) return;
    updateGeoJsonLayer("cumulative", geometry.cumulative, overlayLayerIds, overlayVisible && overlayMode === "cumulative");
    updateGeoJsonLayer("progressive", geometry.progressive, overlayLayerIds, overlayVisible && overlayMode === "progressive");
    for (const [mode, layerId] of Object.entries(overlayLayerIds.current)) {
      if (layerId) {
        useAppStore.getState().updateLayer(layerId, {
          opacity: overlayOpacity,
          visible: overlayVisible && overlayMode === mode,
        });
      }
    }
  }, [geometry, overlayMode, overlayOpacity, overlayVisible]);

  useEffect(() => () => {
    crossfadeRef.current?.finish();
    crossfadeRef.current = null;
    closeBeforeAfterCompare();
    const active = activeMosaicRef.current;
    if (active) releaseMosaicLayer(active.mosaicId);
    activeMosaicRef.current = null;
    const activeBefore = activeBeforeMosaicRef.current;
    if (activeBefore) releaseMosaicLayer(activeBefore.mosaicId);
    activeBeforeMosaicRef.current = null;
    const store = useAppStore.getState();
    for (const layerId of Object.values(overlayLayerIds.current)) {
      if (layerId && store.layers.some((layer) => layer.id === layerId)) store.removeLayer(layerId);
    }
    overlayLayerIds.current = { progressive: null, cumulative: null };
  }, []);

  if (!mapContainer || mapLoadState !== "loading") return null;
  return createPortal(
    <div className="pointer-events-none absolute inset-x-0 top-3 z-10 flex justify-center">
      <div className="flex items-center gap-2 rounded-full border border-border/80 bg-background/90 px-3 py-1.5 text-xs text-foreground shadow-lg backdrop-blur-sm">
        <Loader2 className="h-3.5 w-3.5 animate-spin text-primary" aria-hidden="true" />
        Loading {dmy(frame?.date ?? "")}…
      </div>
    </div>,
    mapContainer,
  );
}
