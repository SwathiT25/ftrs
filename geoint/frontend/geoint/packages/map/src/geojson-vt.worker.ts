/// <reference lib="webworker" />

import { GeoJSONVT, Supercluster, type GeoJSONVTTile } from "@maplibre/geojson-vt";
import { fromGeojsonVt } from "@maplibre/vt-pbf";

const TILE_SOURCE_LAYER = "data";
const TILE_EXTENT = 4096;
const TILE_MAX_ZOOM = 16;

interface TileIndex {
  getTile(z: number, x: number, y: number): GeoJSONVTTile | null;
}

interface SourceOptions {
  cluster: boolean;
  clusterRadius: number;
  clusterMaxZoom: number;
}

interface RegisterMessage {
  type: "register";
  requestId: number;
  layerId: string;
  geojson: GeoJSON.FeatureCollection;
  options: SourceOptions;
}

interface UnregisterMessage {
  type: "unregister";
  requestId: number;
  layerId: string;
}

interface TileMessage {
  type: "tile";
  requestId: number;
  layerId: string;
  z: number;
  x: number;
  y: number;
}

type WorkerMessage = RegisterMessage | UnregisterMessage | TileMessage;

const indexes = new Map<string, TileIndex>();
const scope = globalThis as unknown as DedicatedWorkerGlobalScope;

function buildIndex(geojson: GeoJSON.FeatureCollection, options: SourceOptions): TileIndex {
  if (options.cluster) {
    // Supercluster handles points only; this mirrors MapLibre's source-level
    // clustering behavior for a clustered point layer.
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
    // Keep every source vertex. The work is moved off the UI thread, so
    // large boundary layers stay accurate without freezing the workspace.
    tolerance: 0,
  });
}

function encodeTile(index: TileIndex, z: number, x: number, y: number): ArrayBuffer {
  const tile = index.getTile(z, x, y);
  if (!tile) return new ArrayBuffer(0);
  const pbf = fromGeojsonVt(
    { [TILE_SOURCE_LAYER]: tile } as unknown as Parameters<typeof fromGeojsonVt>[0],
    { version: 2, extent: TILE_EXTENT },
  );
  return pbf.buffer.slice(pbf.byteOffset, pbf.byteOffset + pbf.byteLength) as ArrayBuffer;
}

scope.onmessage = (event: MessageEvent<WorkerMessage>) => {
  const message = event.data;
  try {
    if (message.type === "register") {
      indexes.set(message.layerId, buildIndex(message.geojson, message.options));
      scope.postMessage({ type: "registered", requestId: message.requestId }, []);
      return;
    }

    if (message.type === "unregister") {
      indexes.delete(message.layerId);
      scope.postMessage({ type: "unregistered", requestId: message.requestId }, []);
      return;
    }

    const index = indexes.get(message.layerId);
    const data = index ? encodeTile(index, message.z, message.x, message.y) : new ArrayBuffer(0);
    scope.postMessage({ type: "tile", requestId: message.requestId, data }, [data]);
  } catch (error) {
    scope.postMessage({
      type: "error",
      requestId: message.requestId,
      error: error instanceof Error ? error.message : String(error),
    });
  }
};

