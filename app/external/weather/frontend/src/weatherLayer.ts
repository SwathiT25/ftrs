import maplibregl from 'maplibre-gl';

export const WEATHER_LAYER_A = 'weather-raster-layer-a';
export const WEATHER_SOURCE_A = 'weather-raster-source-a';
export const WEATHER_LAYER_B = 'weather-raster-layer-b';
export const WEATHER_SOURCE_B = 'weather-raster-source-b';

export const PLACE_LABELS_LAYER = 'place-labels-layer';
export const PLACE_LABELS_SOURCE = 'place-labels-source';

export const BASEMAP_LAYER = 'basemap-tiles';
export const BASEMAP_SOURCE = 'basemap-base';

export type BasemapStyle = 'osm' | 'satellite';

export const BASEMAP_TILES: Record<BasemapStyle, { tiles: string[]; labels?: string[]; attribution: string }> = {
  osm: {
    tiles: ['https://tile.openstreetmap.org/{z}/{x}/{y}.png'],
    labels: undefined,
    attribution: '© OpenStreetMap contributors',
  },
  satellite: {
    tiles: ['https://server.arcgisonline.com/ArcGIS/rest/services/World_Imagery/MapServer/tile/{z}/{y}/{x}'],
    labels: ['https://server.arcgisonline.com/ArcGIS/rest/services/Reference/World_Boundaries_and_Places/MapServer/tile/{z}/{y}/{x}'],
    attribution: '© Esri, Maxar, Earthstar Geographics',
  },
};

/**
 * Builds the dynamic XYZ raster tile URL for a given weather variable and forecast time.
 */
export function buildTileUrl(
  tileServerUrl: string,
  variable: string,
  time?: string,
  profile: string = 'india_test',
  model: string = 'gfs'
): string {
  const cleanProfile = profile === 'global' ? 'global' : 'india_test';
  const base = `${tileServerUrl}/weather/${variable}/{z}/{x}/{y}.png`;
  const params = new URLSearchParams();
  if (time) params.set('time', time);
  if (cleanProfile) params.set('profile', cleanProfile);
  if (model) params.set('model', model);
  const qs = params.toString();
  return qs ? `${base}?${qs}` : base;
}

// Track active slot ('a' or 'b') and animation frame
let activeSlot: 'a' | 'b' = 'a';
let currentCrossfadeAnim: number | null = null;
let lastRequestedTime: string | undefined = undefined;
let lastRequestedVar: string | undefined = undefined;
let lastRequestedProfile: string | undefined = undefined;
let lastRequestedModel: string | undefined = undefined;
let lastTransitionTimestamp: number = 0;
let currentBasemapStyle: BasemapStyle = 'osm';

function areTileArraysEqual(a?: string[], b?: string[]): boolean {
  if (!a || !b) return a === b;
  if (a.length !== b.length) return false;
  return a.every((val, idx) => val === b[idx]);
}

/**
 * Sets or switches the basemap style (dark, light, osm) and place-labels layer.
 */
export function setBasemapStyle(map: maplibregl.Map, style: BasemapStyle): void {
  const config = BASEMAP_TILES[style] || BASEMAP_TILES.osm;
  currentBasemapStyle = style;

  try {
    // 1. Update basemap tile source if tiles actually differ
    const baseSource = map.getSource(BASEMAP_SOURCE) as maplibregl.RasterTileSource | undefined;
    if (baseSource) {
      const currentTiles = (baseSource as any)._options?.tiles || (baseSource as any).tiles;
      if (!areTileArraysEqual(currentTiles, config.tiles)) {
        baseSource.setTiles(config.tiles);
      }
    }

    // 2. Update place labels source
    const labelsSource = map.getSource(PLACE_LABELS_SOURCE) as maplibregl.RasterTileSource | undefined;
    if (labelsSource && config.labels) {
      const currentLabelTiles = (labelsSource as any)._options?.tiles || (labelsSource as any).tiles;
      if (!areTileArraysEqual(currentLabelTiles, config.labels)) {
        labelsSource.setTiles(config.labels);
      }
      if (map.getLayer(PLACE_LABELS_LAYER)) {
        map.setLayoutProperty(PLACE_LABELS_LAYER, 'visibility', 'visible');
      }
    } else if (map.getLayer(PLACE_LABELS_LAYER)) {
      // OSM has labels baked in
      map.setLayoutProperty(PLACE_LABELS_LAYER, 'visibility', 'none');
    }
  } catch (err: any) {
    if (err?.name === 'AbortError' || err?.message?.toLowerCase().includes('abort')) {
      return; // Expected tile cancellation during basemap switch
    }
    console.warn('Error setting basemap style:', err);
  }
}

/**
 * Initializes double-buffered weather raster layers (A and B) and place-labels layer
 * to guarantee strict stacking order: Basemap -> Weather Raster -> Labels -> Wind Particles.
 */
export function initWeatherRasterLayers(map: maplibregl.Map, tileServerUrl: string): void {
  // Add place labels layer first (if not present) so it sits on top of weather raster
  if (!map.getSource(PLACE_LABELS_SOURCE)) {
    map.addSource(PLACE_LABELS_SOURCE, {
      type: 'raster',
      tiles: BASEMAP_TILES.satellite.labels || [],
      tileSize: 256,
      attribution: '© Esri reference labels',
    });
  }

  const dummyUrl = `${tileServerUrl}/weather/temperature_2m/{z}/{x}/{y}.png`;

  // Layer A
  if (!map.getSource(WEATHER_SOURCE_A)) {
    map.addSource(WEATHER_SOURCE_A, {
      type: 'raster',
      tiles: [dummyUrl],
      tileSize: 256,
      attribution: 'Weather: Open-Meteo | Bicubic Spline',
    });
  }

  // Layer B
  if (!map.getSource(WEATHER_SOURCE_B)) {
    map.addSource(WEATHER_SOURCE_B, {
      type: 'raster',
      tiles: [dummyUrl],
      tileSize: 256,
      attribution: 'Weather: Open-Meteo | Bicubic Spline',
    });
  }

  // Add raster layers BEFORE place-labels layer
  const beforeId = map.getLayer(PLACE_LABELS_LAYER) ? PLACE_LABELS_LAYER : undefined;

  if (!map.getLayer(WEATHER_LAYER_A)) {
    map.addLayer(
      {
        id: WEATHER_LAYER_A,
        type: 'raster',
        source: WEATHER_SOURCE_A,
        paint: {
          'raster-resampling': 'linear',
          'raster-fade-duration': 0,
          'raster-opacity': 0,
        },
      },
      beforeId
    );
  }

  if (!map.getLayer(WEATHER_LAYER_B)) {
    map.addLayer(
      {
        id: WEATHER_LAYER_B,
        type: 'raster',
        source: WEATHER_SOURCE_B,
        paint: {
          'raster-resampling': 'linear',
          'raster-fade-duration': 0,
          'raster-opacity': 0,
        },
      },
      beforeId
    );
  }

  // Ensure place-labels layer is added on top of weather raster (hidden by default for OSM)
  if (!map.getLayer(PLACE_LABELS_LAYER)) {
    map.addLayer({
      id: PLACE_LABELS_LAYER,
      type: 'raster',
      source: PLACE_LABELS_SOURCE,
      layout: {
        visibility: currentBasemapStyle === 'osm' ? 'none' : 'visible',
      },
      paint: {
        'raster-opacity': 1.0,
      },
    });
  }
}

/**
 * Cancels any active crossfade animation in progress.
 */
function cancelCurrentCrossfade(): void {
  if (currentCrossfadeAnim !== null) {
    cancelAnimationFrame(currentCrossfadeAnim);
    currentCrossfadeAnim = null;
  }
}

/**
 * Updates weather raster overlay using double-buffered A/B crossfade to eliminate flicker.
 */
export function updateWeatherRasterOverlay(
  map: maplibregl.Map,
  variable: string,
  time: string | undefined,
  targetOpacity: number,
  tileServerUrl: string = typeof window !== 'undefined'
    ? `http://${window.location.hostname}:8082`
    : 'http://localhost:8082',
  isVisible: boolean = true,
  profile: string = 'india_test',
  model: string = 'gfs'
): void {
  // Ensure layers are initialized
  initWeatherRasterLayers(map, tileServerUrl);

  // If wind direction, no variable selected, or hidden: hide both raster layers
  if (!isVisible || !variable || variable === '' || variable === 'none' || variable === 'wind_direction_10m') {
    cancelCurrentCrossfade();
    if (map.getLayer(WEATHER_LAYER_A)) map.setPaintProperty(WEATHER_LAYER_A, 'raster-opacity', 0);
    if (map.getLayer(WEATHER_LAYER_B)) map.setPaintProperty(WEATHER_LAYER_B, 'raster-opacity', 0);
    lastRequestedVar = variable;
    lastRequestedTime = time;
    lastRequestedProfile = profile;
    lastRequestedModel = model;
    return;
  }

  // If same variable, profile, model, and time already displayed, restore opacity if toggling back on
  if (
    variable === lastRequestedVar &&
    time === lastRequestedTime &&
    profile === lastRequestedProfile &&
    model === lastRequestedModel
  ) {
    const activeLayer = activeSlot === 'a' ? WEATHER_LAYER_A : WEATHER_LAYER_B;
    if (map.getLayer(activeLayer)) {
      map.setPaintProperty(activeLayer, 'raster-opacity', Math.max(0, Math.min(targetOpacity, 1.0)));
    }
    return;
  }

  const isProfileChange = profile !== lastRequestedProfile;
  const isModelChange = model !== lastRequestedModel;
  const isVarChange = variable !== lastRequestedVar || isProfileChange || isModelChange;
  lastRequestedVar = variable;
  lastRequestedTime = time;
  lastRequestedProfile = profile;
  lastRequestedModel = model;

  const currentActiveLayer = activeSlot === 'a' ? WEATHER_LAYER_A : WEATHER_LAYER_B;
  const currentActiveSource = activeSlot === 'a' ? WEATHER_SOURCE_A : WEATHER_SOURCE_B;

  const nextSlot = activeSlot === 'a' ? 'b' : 'a';
  const nextLayer = nextSlot === 'a' ? WEATHER_LAYER_A : WEATHER_LAYER_B;
  const nextSource = nextSlot === 'a' ? WEATHER_SOURCE_A : WEATHER_SOURCE_B;

  const newTileUrl = buildTileUrl(tileServerUrl, variable, time, profile, model);

  // If variable changed: cleanly transition without tile bleeding between different weather variables
  if (isVarChange) {
    cancelCurrentCrossfade();
    if (map.getLayer(currentActiveLayer)) {
      map.setPaintProperty(currentActiveLayer, 'raster-opacity', 0);
    }
    if (map.getLayer(nextLayer)) {
      map.setPaintProperty(nextLayer, 'raster-opacity', 0);
    }

    // Flush old variable tiles from previous slot to prevent bleed-through
    const prevSrc = map.getSource(currentActiveSource) as maplibregl.RasterTileSource | undefined;
    if (prevSrc) {
      prevSrc.setTiles(['data:image/png;base64,iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mNkYAAAAAYAAjCB0C8AAAAASUVORK5CYII=']);
    }

    const nextSrc = map.getSource(nextSource) as maplibregl.RasterTileSource | undefined;
    if (nextSrc) {
      nextSrc.setTiles([newTileUrl]);
      let loaded = false;
      const onVarLoaded = () => {
        if (loaded) return;
        loaded = true;
        map.off('sourcedata', checkLoaded);
        if (map.getLayer(nextLayer)) {
          map.setPaintProperty(nextLayer, 'raster-opacity', targetOpacity);
          activeSlot = nextSlot;
        }
      };
      const checkLoaded = (e: any) => {
        if (e.sourceId === nextSource && map.isSourceLoaded(nextSource)) {
          onVarLoaded();
        }
      };
      map.on('sourcedata', checkLoaded);
      setTimeout(onVarLoaded, 80);
    }
    return;
  }

  // Time step transition: load next slot and crossfade with adaptive duration
  cancelCurrentCrossfade();

  const nextSrc = map.getSource(nextSource) as maplibregl.RasterTileSource | undefined;
  if (!nextSrc) return;

  // Measure scrub velocity: if slider is being actively dragged, use ultra-snappy 50ms transition
  const nowTime = performance.now();
  const timeSinceLast = nowTime - lastTransitionTimestamp;
  lastTransitionTimestamp = nowTime;
  const isRapidScrub = timeSinceLast < 250;
  const duration = isRapidScrub ? 50 : 120; // 50ms on rapid scrub, 120ms on normal step/play
  const timeoutFallback = isRapidScrub ? 25 : 60;

  // Set new tiles in standby layer (initially opacity 0)
  map.setPaintProperty(nextLayer, 'raster-opacity', 0);
  nextSrc.setTiles([newTileUrl]);

  // Trigger crossfade as soon as source loads or fallback fires
  let crossfadeTriggered = false;
  const performCrossfade = () => {
    if (crossfadeTriggered) return;
    crossfadeTriggered = true;

    const startTime = performance.now();

    const step = (now: number) => {
      const elapsed = now - startTime;
      const progress = Math.max(0, Math.min(elapsed / duration, 1.0));

      const nextOpacity = Math.max(0, Math.min(progress * targetOpacity, 1.0));
      const prevOpacity = Math.max(0, Math.min((1.0 - progress) * targetOpacity, 1.0));

      if (map.getLayer(nextLayer)) {
        map.setPaintProperty(nextLayer, 'raster-opacity', nextOpacity);
      }
      if (map.getLayer(currentActiveLayer)) {
        map.setPaintProperty(currentActiveLayer, 'raster-opacity', prevOpacity);
      }

      if (progress < 1.0) {
        currentCrossfadeAnim = requestAnimationFrame(step);
      } else {
        // Swap slots
        map.setPaintProperty(nextLayer, 'raster-opacity', Math.max(0, Math.min(targetOpacity, 1.0)));
        map.setPaintProperty(currentActiveLayer, 'raster-opacity', 0);
        activeSlot = nextSlot;
        currentCrossfadeAnim = null;
      }
    };

    currentCrossfadeAnim = requestAnimationFrame(step);
  };

  // Immediate event hook for instant switch
  const onSourceData = (e: any) => {
    if (e.sourceId === nextSource && map.isSourceLoaded(nextSource)) {
      map.off('sourcedata', onSourceData);
      performCrossfade();
    }
  };
  map.on('sourcedata', onSourceData);
  setTimeout(performCrossfade, timeoutFallback);
}

/**
 * Dynamically updates opacity of the currently visible weather layer.
 */
export function updateWeatherRasterOpacity(
  map: maplibregl.Map,
  opacity: number
): void {
  const activeLayer = activeSlot === 'a' ? WEATHER_LAYER_A : WEATHER_LAYER_B;
  if (map.getLayer(activeLayer)) {
    map.setPaintProperty(activeLayer, 'raster-opacity', Math.max(0, Math.min(opacity, 1.0)));
  }
}

/**
 * Intelligently prefetches the visible viewport tiles for the upcoming forecast time(s)
 * directly into the browser's HTTP and memory cache with background server pre-warming.
 */
export function prefetchVisibleTiles(
  map: maplibregl.Map,
  tileServerUrl: string,
  variable: string,
  nextTimes?: string | string[],
  profile: string = 'india_test',
  model: string = 'gfs'
): void {
  if (!nextTimes || !variable || variable === 'none' || variable === 'wind_direction_10m') return;
  if (!map || !map.getBounds) return;

  const timesList = Array.isArray(nextTimes) ? nextTimes : [nextTimes];
  if (timesList.length === 0) return;

  try {
    const bounds = map.getBounds();
    const zoom = Math.floor(Math.max(0, Math.min(map.getZoom(), 8))); // clamp zoom for safe prefetching

    const west = Math.max(-180, bounds.getWest());
    const east = Math.min(180, bounds.getEast());
    const north = Math.min(85.0511, bounds.getNorth());
    const south = Math.max(-85.0511, bounds.getSouth());

    const n = Math.pow(2, zoom);
    const minX = Math.max(0, Math.min(n - 1, Math.floor(((west + 180) / 360) * n)));
    const maxX = Math.max(0, Math.min(n - 1, Math.floor(((east + 180) / 360) * n)));

    const lat2tileY = (lat: number) => {
      const rad = (lat * Math.PI) / 180;
      return Math.floor(((1 - Math.log(Math.tan(rad) + 1 / Math.cos(rad)) / Math.PI) / 2) * n);
    };
    const minY = Math.max(0, Math.min(n - 1, lat2tileY(north)));
    const maxY = Math.max(0, Math.min(n - 1, lat2tileY(south)));

    timesList.forEach((timeStr) => {
      if (!timeStr) return;
      const cleanTime = timeStr.slice(0, 13);

      // 1. Warm backend pre-tiler asynchronously in the background
      try {
        fetch(`${tileServerUrl}/v1/pregenerate/${profile}/${variable}/${encodeURIComponent(cleanTime)}?model=${model}`, {
          method: 'POST',
        }).catch(() => {});
      } catch (e) {
        // Non-blocking
      }

      // 2. Pre-fetch visible viewport tiles into browser memory / HTTP cache
      let count = 0;
      for (let x = minX; x <= maxX && count < 24; x++) {
        for (let y = minY; y <= maxY && count < 24; y++) {
          const tileUrl = `${tileServerUrl}/v1/tiles/${profile}/${variable}/${encodeURIComponent(cleanTime)}/${zoom}/${x}/${y}.png?model=${model}`;
          const img = new Image();
          img.src = tileUrl;
          count++;
        }
      }
    });
  } catch (e) {
    // Graceful fallback for non-ready map instances
  }
}

/**
 * Backward compatible prefetch helper.
 */
export function prefetchNextHourTile(
  tileServerUrl: string,
  variable: string,
  nextTime?: string
): void {
  if (!nextTime || variable === 'wind_direction_10m') return;
  const prefetchUrl = `${tileServerUrl}/weather/${variable}/5/23/14.png?time=${encodeURIComponent(nextTime)}`;
  const img = new Image();
  img.src = prefetchUrl;
}

export const ISOBARS_SOURCE = 'isobars-source';
export const ISOBARS_LINE_LAYER = 'isobars-lines-layer';
export const ISOBARS_CENTERS_LAYER = 'isobars-centers-layer';
export const ISOBARS_LABELS_LAYER = 'isobars-labels-layer';

export function initIsobarLayers(map: maplibregl.Map): void {
  if (!map.getSource(ISOBARS_SOURCE)) {
    map.addSource(ISOBARS_SOURCE, {
      type: 'geojson',
      data: { type: 'FeatureCollection', features: [] },
    });
  }

  if (!map.getLayer(ISOBARS_LINE_LAYER)) {
    map.addLayer({
      id: ISOBARS_LINE_LAYER,
      type: 'line',
      source: ISOBARS_SOURCE,
      filter: ['==', ['get', 'type'], 'isobar'],
      paint: {
        'line-color': [
          'case',
          ['get', 'is_major'],
          'rgba(255, 255, 255, 0.88)',
          'rgba(255, 255, 255, 0.45)',
        ],
        'line-width': ['case', ['get', 'is_major'], 1.8, 0.9],
      },
      layout: {
        visibility: 'none',
      },
    });
  }

  if (!map.getLayer(ISOBARS_CENTERS_LAYER)) {
    map.addLayer({
      id: ISOBARS_CENTERS_LAYER,
      type: 'circle',
      source: ISOBARS_SOURCE,
      filter: ['==', ['get', 'type'], 'center'],
      paint: {
        'circle-radius': 11,
        'circle-color': [
          'case',
          ['==', ['get', 'symbol'], 'H'],
          'rgba(239, 68, 68, 0.9)',
          'rgba(59, 130, 246, 0.9)',
        ],
        'circle-stroke-width': 2,
        'circle-stroke-color': '#ffffff',
      },
      layout: {
        visibility: 'none',
      },
    });
  }

  // Add symbol layer for H/L labels only if style defines glyphs to prevent MapLibre validation error
  if (!map.getLayer(ISOBARS_LABELS_LAYER)) {
    const hasGlyphs = !!(map.getStyle && map.getStyle()?.glyphs);
    if (hasGlyphs) {
      map.addLayer({
        id: ISOBARS_LABELS_LAYER,
        type: 'symbol',
        source: ISOBARS_SOURCE,
        filter: ['==', ['get', 'type'], 'center'],
        layout: {
          'text-field': ['get', 'symbol'],
          'text-size': 12,
          'text-allow-overlap': true,
          'text-ignore-placement': true,
          visibility: 'none',
        },
        paint: {
          'text-color': '#ffffff',
        },
      });
    }
  }
}

export function updateIsobarLayers(
  map: maplibregl.Map,
  isVisible: boolean,
  geojsonUrl?: string
): void {
  initIsobarLayers(map);

  const vis = isVisible ? 'visible' : 'none';
  if (map.getLayer(ISOBARS_LINE_LAYER)) {
    map.setLayoutProperty(ISOBARS_LINE_LAYER, 'visibility', vis);
  }
  if (map.getLayer(ISOBARS_CENTERS_LAYER)) {
    map.setLayoutProperty(ISOBARS_CENTERS_LAYER, 'visibility', vis);
  }
  if (map.getLayer(ISOBARS_LABELS_LAYER)) {
    map.setLayoutProperty(ISOBARS_LABELS_LAYER, 'visibility', vis);
  }

  if (isVisible && geojsonUrl) {
    const src = map.getSource(ISOBARS_SOURCE) as maplibregl.GeoJSONSource | undefined;
    if (src) {
      src.setData(geojsonUrl);
    }
  }
}
