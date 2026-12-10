// Client-side vector tiling for large local vector layers.
//
// The tile index and MVT encoding run in a dedicated worker. Previously both
// operations ran synchronously in the browser's main thread, so a large
// GeoJSON import could make the whole workspace appear stuck. The source data
// is still sent unchanged and the worker uses zero simplification for the
// non-clustered path, preserving boundary accuracy.

import { addProtocol, config, type RequestParameters } from "maplibre-gl";
import { GeoJSONVT, Supercluster, type GeoJSONVTTile } from "@maplibre/geojson-vt";
import { fromGeojsonVt } from "@maplibre/vt-pbf";

/** Custom protocol scheme handled by {@link ensureGeoJsonVtProtocol}. */
export const GEOJSONVT_PROTOCOL = "geoint-gjvt";

/** The single source-layer name carried by every generated tile. */
export const TILE_SOURCE_LAYER = "data";

/** Tile extent shared by the index builders and the MVT encoder. */
const TILE_EXTENT = 4096;

/** Highest zoom the tile index is built for; MapLibre over-zooms beyond it. */
export const TILE_MAX_ZOOM = 16;

interface TileIndex {
  getTile(z: number, x: number, y: number): GeoJSONVTTile | null;
}

export interface GeoJsonVtSourceOptions {
  cluster: boolean;
  clusterRadius: number;
  clusterMaxZoom: number;
}

interface RegistryEntry {
  /** Reference to the GeoJSON last indexed — used to detect data changes. */
  geojsonRef: GeoJSON.FeatureCollection;
  cluster: boolean;
  clusterRadius: number;
  clusterMaxZoom: number;
  /** Resolves when the worker has finished building this layer's index. */
  ready: Promise<void>;
  /** Main-thread fallback used when module workers are unavailable/fail. */
  index?: TileIndex;
  workerBacked: boolean;
}

// Keyed by layer id. Tile indexes are large, non-serializable objects and must
// not enter app state or be written to `.geoint.json`.
const registry = new Map<string, RegistryEntry>();

type WorkerRequest =
  | {
      type: "register";
      requestId: number;
      layerId: string;
      geojson: GeoJSON.FeatureCollection;
      options: GeoJsonVtSourceOptions;
    }
  | { type: "unregister"; requestId: number; layerId: string }
  | { type: "tile"; requestId: number; layerId: string; z: number; x: number; y: number };

type WorkerRequestPayload =
  | { type: "register"; layerId: string; geojson: GeoJSON.FeatureCollection; options: GeoJsonVtSourceOptions }
  | { type: "unregister"; layerId: string }
  | { type: "tile"; layerId: string; z: number; x: number; y: number };

type WorkerResponse =
  | { type: "registered"; requestId: number }
  | { type: "unregistered"; requestId: number }
  | { type: "tile"; requestId: number; data: ArrayBuffer }
  | { type: "error"; requestId: number; error: string };

let tileWorker: Worker | null = null;
let nextWorkerRequestId = 1;
const workerPending = new Map<
  number,
  { resolve: (response: WorkerResponse) => void; reject: (error: unknown) => void }
>();

function rejectWorkerPending(error: Error): void {
  for (const pending of workerPending.values()) pending.reject(error);
  workerPending.clear();
}

function getTileWorker(): Worker | null {
  if (typeof Worker === "undefined") return null;
  if (tileWorker) return tileWorker;
  try {
    const worker = new Worker(new URL("./geojson-vt.worker.ts", import.meta.url), { type: "module" });
    worker.addEventListener("message", (event: MessageEvent<WorkerResponse>) => {
      const response = event.data;
      const pending = workerPending.get(response.requestId);
      if (!pending) return;
      workerPending.delete(response.requestId);
      if (response.type === "error") pending.reject(new Error(response.error));
      else pending.resolve(response);
    });
    worker.addEventListener("error", (event) => {
      const error = new Error(event.message || "The GeoJSON tile worker failed.");
      rejectWorkerPending(error);
      worker.terminate();
      if (tileWorker === worker) tileWorker = null;
    });
    worker.addEventListener("messageerror", () => {
      const error = new Error("The GeoJSON tile worker returned an invalid message.");
      rejectWorkerPending(error);
      worker.terminate();
      if (tileWorker === worker) tileWorker = null;
    });
    tileWorker = worker;
    return worker;
  } catch {
    return null;
  }
}

function sendWorkerRequest(request: WorkerRequestPayload): Promise<WorkerResponse> {
  const worker = getTileWorker();
  if (!worker) return Promise.reject(new Error("GeoJSON tile workers are unavailable."));
  const requestId = nextWorkerRequestId++;
  return new Promise((resolve, reject) => {
    workerPending.set(requestId, { resolve, reject });
    try {
      worker.postMessage({ ...request, requestId } as WorkerRequest);
    } catch (error) {
      workerPending.delete(requestId);
      reject(error);
    }
  });
}

function buildIndex(geojson: GeoJSON.FeatureCollection, options: GeoJsonVtSourceOptions): TileIndex {
  if (options.cluster) {
    const points = geojson.features.filter(
      (feature) => feature.geometry?.type === "Point",
    ) as Array<GeoJSON.Feature<GeoJSON.Point>>;
    const cluster = new Supercluster({
      radius: options.clusterRadius,
      maxZoom: options.clusterMaxZoom,
      extent: TILE_EXTENT,
      minPoints: 2,
    });
    cluster.load(points);
    return cluster;
  }

  return new GeoJSONVT(geojson, {
    maxZoom: TILE_MAX_ZOOM,
    extent: TILE_EXTENT,
    buffer: 64,
    // Keep every source vertex. Large indexes are built off the UI thread.
    tolerance: 0,
  });
}

function encodeTile(tile: GeoJSONVTTile | null): ArrayBuffer {
  if (!tile) return new ArrayBuffer(0);
  const pbf = fromGeojsonVt(
    { [TILE_SOURCE_LAYER]: tile } as unknown as Parameters<typeof fromGeojsonVt>[0],
    { version: 2, extent: TILE_EXTENT },
  );
  return pbf.buffer.slice(pbf.byteOffset, pbf.byteOffset + pbf.byteLength) as ArrayBuffer;
}

/**
 * Register the tile index backing a layer's vector source.
 *
 * The function remains synchronous from layer-sync's perspective so MapLibre
 * can receive its source immediately. Tile requests wait on `ready` while the
 * worker builds the index, keeping React, controls, and the map responsive.
 */
export function registerGeoJsonVtSource(
  layerId: string,
  geojson: GeoJSON.FeatureCollection,
  options: GeoJsonVtSourceOptions,
): boolean {
  const existing = registry.get(layerId);
  const unchanged =
    existing !== undefined &&
    existing.geojsonRef === geojson &&
    existing.cluster === options.cluster &&
    existing.clusterRadius === options.clusterRadius &&
    existing.clusterMaxZoom === options.clusterMaxZoom;
  if (unchanged) return false;

  const worker = getTileWorker();
  let entry: RegistryEntry;
  if (worker) {
    entry = {
      geojsonRef: geojson,
      ...options,
      ready: Promise.resolve(),
      workerBacked: true,
    };
    // If the worker cannot index this data (for example, a browser kills it
    // for memory), retain the old behavior as a safe fallback. This fallback
    // may be slower, but it never blanks a valid layer.
    entry.ready = sendWorkerRequest({ type: "register", layerId, geojson, options })
      .then(() => undefined)
      .catch(() => {
      if (registry.get(layerId) !== entry) return;
      try {
        entry.index = buildIndex(geojson, options);
        entry.workerBacked = false;
      } catch (error) {
        console.warn("[GeoInt] GeoJSON tile index failed", error);
      }
      });
  } else {
    const index = buildIndex(geojson, options);
    entry = {
      geojsonRef: geojson,
      ...options,
      ready: Promise.resolve(),
      index,
      workerBacked: false,
    };
  }

  registry.set(layerId, entry);
  return true;
}

/** Drop a layer's tile index. Safe to call when none is registered. */
export function unregisterGeoJsonVtSource(layerId: string): void {
  registry.delete(layerId);
  void sendWorkerRequest({ type: "unregister", layerId }).catch(() => undefined);
}

/** Whether a tile index is currently registered for this layer. */
export function hasGeoJsonVtSource(layerId: string): boolean {
  return registry.has(layerId);
}

/** The `tiles` template for a layer's vector source. */
export function geojsonVtTileUrl(layerId: string): string {
  return `${GEOJSONVT_PROTOCOL}://${encodeURIComponent(layerId)}/{z}/{x}/{y}`;
}

/** Register the custom protocol once, including after `setStyle()`. */
export function ensureGeoJsonVtProtocol(): void {
  const registered = (config as { REGISTERED_PROTOCOLS?: Record<string, unknown> })
    .REGISTERED_PROTOCOLS?.[GEOJSONVT_PROTOCOL];
  if (registered) return;
  addProtocol(GEOJSONVT_PROTOCOL, geojsonVtProtocolHandler);
}

async function geojsonVtProtocolHandler(
  params: RequestParameters,
  abortController?: AbortController,
): Promise<{ data: ArrayBuffer }> {
  if (abortController?.signal.aborted) return { data: new ArrayBuffer(0) };
  try {
    const data = await lookupTile(params.url, abortController);
    return { data: data ?? new ArrayBuffer(0) };
  } catch (error) {
    if (!abortController?.signal.aborted) console.warn("[GeoInt] geojson-vt tile request failed", error);
    return { data: new ArrayBuffer(0) };
  }
}

// Parse `geoint-gjvt://<layerId>/<z>/<x>/<y>` and return the encoded tile.
async function lookupTile(url: string, abortController?: AbortController): Promise<ArrayBuffer | null> {
  const path = url.slice(`${GEOJSONVT_PROTOCOL}://`.length);
  const slash = path.indexOf("/");
  if (slash < 0) return null;
  let layerId: string;
  try {
    layerId = decodeURIComponent(path.slice(0, slash));
  } catch {
    return null;
  }
  const [z, x, y] = path
    .slice(slash + 1)
    .split("/")
    .map(Number);
  const entry = registry.get(layerId);
  if (!entry || !Number.isFinite(z) || !Number.isFinite(x) || !Number.isFinite(y)) return null;
  await entry.ready;
  if (abortController?.signal.aborted) return new ArrayBuffer(0);

  if (entry.workerBacked) {
    const response = await sendWorkerRequest({ type: "tile", layerId, z, x, y });
    return response.type === "tile" ? response.data : new ArrayBuffer(0);
  }
  return encodeTile(entry.index?.getTile(z, x, y) ?? null);
}

