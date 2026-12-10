import { useAppStore } from "@geoint/core";
import {
  fetchMosaicTileInfo,
  mosaicImageCoordinates,
  mosaicImageUrl,
  mosaicTileTemplate,
  type MosaicBbox,
} from "./assistant/cd-outputs-client";

/**
 * Put one catalogued mosaic on the map and return its layer id.
 *
 * It is shown as map TILES when the server can make them (the date's original tiles, or tiles cut once from the stitched mosaic): the map then loads only what
 * is in view, nothing is decoded in the page and there is no size limit. When the server says a mosaic cannot be shown as tiles (or the tile request fails) the
 * whole georeferenced picture is used instead, exactly as before. Opacity, visibility and the layer's place in the panel behave the same either way.
 */
export async function addMosaicLayer(
  name: string,
  mosaicId: number | string,
  bbox: MosaicBbox,
  options: { visible?: boolean; opacity?: number; below?: string | null } = {},
): Promise<string> {
  const bounds: [number, number, number, number] = [bbox.west, bbox.south, bbox.east, bbox.north];
  try {
    const info = await fetchMosaicTileInfo(mosaicId);
    const template = mosaicTileTemplate(info);
    if (template) {
      return useAppStore.getState().addTileLayer(
        name,
        {
          tiles: [template],
          type: "raster",
          tileSize: 256,
          minzoom: info.minzoom,
          maxzoom: info.maxzoom,
          bounds: info.bounds ?? bounds,
          visible: options.visible ?? true,
          opacity: options.opacity ?? 1,
          metadata: { mosaicTiles: true, mosaicId, bounds },
        },
        options.below ?? null,
      );
    }
  } catch (error) {
    console.warn(`Tiles are not available for mosaic ${mosaicId}; using the whole picture`, error);
  }
  return useAppStore.getState().addImageOverlayLayer(
    name,
    { url: mosaicImageUrl(mosaicId), coordinates: mosaicImageCoordinates(bbox) },
    { bounds, visible: options.visible ?? true, ...(options.opacity !== undefined ? { opacity: options.opacity } : {}) },
    options.below ?? null,
  );
}

const warmed = new Set<string>();

/**
 * Get a mosaic ready before it is needed (playback look-ahead): asking for its tile info makes the server prepare the zoomed-out tiles in the background, which
 * is all the browser needs to do. Only when tiles are not possible is the whole picture fetched into the HTTP cache, as before.
 */
export function prefetchMosaic(mosaicId: number | string): void {
  const key = String(mosaicId);
  if (warmed.has(key)) return;
  warmed.add(key);
  void fetchMosaicTileInfo(mosaicId)
    .then((info) => {
      if (mosaicTileTemplate(info)) return;
      return fetch(mosaicImageUrl(mosaicId), { cache: "force-cache" }).then(() => undefined);
    })
    .catch(() => warmed.delete(key));
}
