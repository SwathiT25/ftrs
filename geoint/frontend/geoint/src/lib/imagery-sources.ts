/**
 * Curated imagery-provider definitions used by Add Data → Imagery Sources.
 * Providers are data, not React branches: adding another source normally means
 * adding one object here and, if needed, one placeholder in the resolver.
 */

export interface ImagerySourceDefinition {
  id: string;
  label: string;
  description: string;
  urlTemplate: string;
  tileSize: number;
  minZoom: number;
  maxZoom: number;
  attribution: string;
  requiresToken?: boolean;
  tokenLabel?: string;
  tokenPlaceholder?: string;
  defaultDate?: string;
  dateLabel?: string;
}

export const IMAGERY_SOURCE_CATALOG: readonly ImagerySourceDefinition[] = [
  {
    id: "planetscope",
    label: "PlanetScope",
    description: "Planet tile imagery. Supply a Planet API key with tile access.",
    urlTemplate: "https://tiles.planet.com/data/v1/{z}/{x}/{y}.png?api_key={{TOKEN}}",
    tileSize: 256,
    minZoom: 0,
    maxZoom: 20,
    attribution: "Planet Labs PBC",
    requiresToken: true,
    tokenLabel: "Planet API key",
    tokenPlaceholder: "Paste a Planet API key",
  },
  {
    id: "sentinel-2-cloudless",
    label: "Sentinel-2 cloudless",
    description: "Public EOX Sentinel-2 cloudless imagery tiles for global context.",
    urlTemplate:
      "https://tiles.maps.eox.at/wmts/1.0.0/s2cloudless-2025_3857/default/g/{z}/{y}/{x}.jpg",
    tileSize: 256,
    minZoom: 0,
    maxZoom: 18,
    attribution:
      'Sentinel-2 cloudless 2025 by <a href="https://s2maps.eu" target="_blank" rel="noreferrer">EOX IT Services GmbH</a> (contains modified Copernicus Sentinel data 2025)',
  },
  {
    id: "viirs-nighttime-lights",
    label: "VIIRS nighttime lights",
    description: "NASA GIBS VIIRS day/night-band imagery for a selected date.",
    urlTemplate:
      "https://gibs.earthdata.nasa.gov/wmts/epsg3857/best/VIIRS_SNPP_DayNightBand_ENCC/default/{{DATE}}/GoogleMapsCompatible_Level8/{z}/{y}/{x}.png",
    tileSize: 256,
    minZoom: 0,
    maxZoom: 8,
    attribution:
      'NASA EOSDIS GIBS imagery, courtesy of NASA Earthdata <a href="https://earthdata.nasa.gov/eosdis/science-system-description/eosdis-components/gibs" target="_blank" rel="noreferrer">GIBS</a>',
    defaultDate: "2023-07-07",
    dateLabel: "Imagery date",
  },
] as const;

export function resolveImagerySourceUrl(
  definition: ImagerySourceDefinition,
  options: { token?: string; date?: string },
): string {
  return definition.urlTemplate
    .replaceAll("{{TOKEN}}", encodeURIComponent(options.token?.trim() ?? ""))
    .replaceAll("{{DATE}}", encodeURIComponent(options.date?.trim() || definition.defaultDate || ""));
}
