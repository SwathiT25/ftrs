import { useSyncExternalStore } from "react";

export type WeatherLayerId =
  | "temperature_2m"
  | "precipitation"
  | "wind_speed_10m"
  | "cloud_cover"
  | "relative_humidity_2m"
  | "snow_depth";

export interface WeatherLayerMeta {
  id: WeatherLayerId;
  name: string;
  short: string;
  unit: string;
  gradient: string;
  minLabel: string;
  maxLabel: string;
}

export const WEATHER_LAYERS: readonly WeatherLayerMeta[] = [
  {
    id: "temperature_2m",
    name: "Temperature (2m)",
    short: "Temperature",
    unit: "°C",
    gradient: "linear-gradient(90deg, #9085cd, #96d0d8, #67b4bb, #518c40, #aaa10e, #f29606, #bf4212, #8a2a0a)",
    minLabel: "-20°C",
    maxLabel: "45°C",
  },
  {
    id: "precipitation",
    name: "Precipitation",
    short: "Precipitation",
    unit: "mm/h",
    gradient: "linear-gradient(90deg, #5ab4ff, #2dc350, #f5dc23, #f57d19, #e62323)",
    minLabel: "0",
    maxLabel: "30 mm/h",
  },
  {
    id: "wind_speed_10m",
    name: "Wind Speed (10m)",
    short: "Wind Speed",
    unit: "km/h",
    gradient: "linear-gradient(90deg, #7387af, #419bcd, #32b4a5, #41c35f, #d7d72d, #f59b23)",
    minLabel: "0",
    maxLabel: "35 km/h",
  },
  {
    id: "cloud_cover",
    name: "Cloud Cover",
    short: "Cloud Cover",
    unit: "%",
    gradient: "linear-gradient(90deg, rgba(245,248,252,0.18), rgba(250,252,255,0.6), #ffffff)",
    minLabel: "0%",
    maxLabel: "100%",
  },
  {
    id: "relative_humidity_2m",
    name: "Relative Humidity",
    short: "Humidity",
    unit: "%",
    gradient: "linear-gradient(90deg, #87501e, #c3a041, #55be73, #238cd2, #193cb4)",
    minLabel: "0%",
    maxLabel: "100%",
  },
  {
    id: "snow_depth",
    name: "Snow Depth",
    short: "Snow Depth",
    unit: "cm",
    gradient: "linear-gradient(90deg, rgba(190,230,255,0.2), #bee6ff, #6eb9fa, #966ef0)",
    minLabel: "0",
    maxLabel: "500 cm",
  },
];

export interface WeatherOverlayState {
  layer: WeatherLayerId | null;
  opacity: number;
  time: string;
  isobars: boolean;
}

const STORAGE_KEY = "fortress.weather.overlay.v2";

function loadInitial(): WeatherOverlayState {
  try {
    const raw = typeof localStorage !== "undefined" ? localStorage.getItem(STORAGE_KEY) : null;
    if (raw) {
      const parsed = JSON.parse(raw) as Partial<WeatherOverlayState>;
      const validLayer = WEATHER_LAYERS.some((w) => w.id === parsed.layer) ? (parsed.layer as WeatherLayerId) : null;
      const opacity = typeof parsed.opacity === "number" && parsed.opacity >= 0.1 && parsed.opacity <= 1 ? parsed.opacity : 0.65;
      const isobars = Boolean(parsed.isobars);
      return { layer: validLayer, opacity, time: "current", isobars };
    }
  } catch {
    // Ignore unavailable storage.
  }
  return { layer: null, opacity: 0.65, time: "current", isobars: false };
}

let state: WeatherOverlayState = loadInitial();
const listeners = new Set<() => void>();

function emit(): void {
  try {
    if (typeof localStorage !== "undefined") {
      localStorage.setItem(STORAGE_KEY, JSON.stringify({ layer: state.layer, opacity: state.opacity, isobars: state.isobars }));
    }
  } catch {
    // Ignore storage errors.
  }
  for (const fn of listeners) fn();
}

export function setWeatherLayer(layer: WeatherLayerId | null): void {
  if (state.layer === layer) return;
  state = { ...state, layer };
  emit();
}

export function setWeatherOpacity(opacity: number): void {
  const clamped = Math.max(0.1, Math.min(1, Math.round(opacity * 100) / 100));
  if (state.opacity === clamped) return;
  state = { ...state, opacity: clamped };
  emit();
}

export function setWeatherTime(time: string): void {
  const norm = time.trim() || "current";
  if (state.time === norm) return;
  state = { ...state, time: norm };
  emit();
}

export function setWeatherIsobars(isobars: boolean): void {
  if (state.isobars === isobars) return;
  state = { ...state, isobars };
  emit();
}

export function weatherTileUrl(layer: WeatherLayerId, time = "current"): string {
  const cleanTime = time && time !== "current" ? time.slice(0, 13) : "current";
  return `/fortress/weather/tiles/${encodeURIComponent(layer)}/{z}/{x}/{y}.png?time=${encodeURIComponent(cleanTime)}&profile=global&model=gfs`;
}

export function legendGradientFromStops(stops: Array<[number, number[]]>): string {
  if (!Array.isArray(stops) || stops.length === 0) return "";
  if (stops.length === 1) {
    const [, c] = stops[0];
    return `rgba(${c[0]},${c[1]},${c[2]},${((c[3] ?? 255) / 255).toFixed(2)})`;
  }
  const parts = stops.map(([, c], idx) => {
    const pct = Math.round((idx / (stops.length - 1)) * 100);
    const alpha = Math.max(0.15, (c[3] ?? 255) / 255).toFixed(2);
    return `rgba(${c[0]},${c[1]},${c[2]},${alpha}) ${pct}%`;
  });
  return `linear-gradient(90deg, ${parts.join(", ")})`;
}

export function weatherLayerMeta(layer: WeatherLayerId | null): WeatherLayerMeta | null {
  if (!layer) return null;
  return WEATHER_LAYERS.find((w) => w.id === layer) ?? null;
}

/** Format an ISO forecast timestamp floored to the whole hour (:00), never :30 in half-hour timezones like IST. */
export function formatRoundHourLabel(iso: string): string {
  if (!iso || iso === "current") return "Current hour";
  const normalized = iso.length === 13 ? `${iso}:00:00Z` : iso.endsWith("Z") || iso.includes("+") ? iso : `${iso}:00Z`;
  const d = new Date(normalized);
  if (Number.isNaN(d.getTime())) return iso;
  d.setMinutes(0, 0, 0);
  return d.toLocaleString(undefined, { month: "short", day: "2-digit", hour: "2-digit", minute: "2-digit" });
}

export function useWeatherOverlay(): WeatherOverlayState {
  return useSyncExternalStore(
    (cb) => {
      listeners.add(cb);
      return () => {
        listeners.delete(cb);
      };
    },
    () => state,
    () => state,
  );
}
