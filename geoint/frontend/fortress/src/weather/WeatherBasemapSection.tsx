import { useEffect, useState } from "react";
import { AlertTriangle, Cloud, CloudRain, Droplets, Globe2, Snowflake, Thermometer, Wind } from "lucide-react";
import { useCan } from "@app/access/SessionContext";
import { cn } from "@geoint/ui";
import {
  setWeatherIsobars,
  setWeatherLayer,
  setWeatherOpacity,
  useWeatherOverlay,
  WEATHER_LAYERS,
  type WeatherLayerId,
} from "./weatherState";

const LAYER_ICON: Record<WeatherLayerId, typeof Thermometer> = {
  temperature_2m: Thermometer,
  precipitation: CloudRain,
  wind_speed_10m: Wind,
  cloud_cover: Cloud,
  relative_humidity_2m: Droplets,
  snow_depth: Snowflake,
};

/**
 * Global Weather overlay selector rendered inside BasemapPickerDialog
 * directly below "OpenStreetMap & Esri". Overlays on top of the active basemap.
 */
export default function WeatherBasemapSection({ onClose }: { onClose?: () => void }) {
  const canView = useCan("fortress_sicd.weather.view");
  const { layer, opacity, isobars } = useWeatherOverlay();
  const [ready, setReady] = useState<boolean | null>(null);
  useEffect(() => {
    void fetch("/fortress/weather/status", { credentials: "same-origin" })
      .then((r) => (r.ok ? r.json() : Promise.reject(new Error(String(r.status)))))
      .then((s: { configured?: boolean }) => setReady(Boolean(s.configured)))
      .catch(() => setReady(false));
  }, []);

  if (!canView) return null;

  const pick = (next: WeatherLayerId) => {
    const turningOff = layer === next;
    setWeatherLayer(turningOff ? null : next);
    if (!turningOff) onClose?.();
  };

  return (
    <div className="space-y-3 border-t pt-4">
      <div className="flex items-center justify-between gap-2">
        <p className="flex items-center gap-1.5 text-xs font-medium text-muted-foreground">
          <CloudRain className="h-3.5 w-3.5" aria-hidden="true" />
          Weather layers (Global 0.25° GFS)
        </p>
        <div className="flex items-center gap-2">
          <span className="inline-flex items-center gap-1 rounded border border-input px-1.5 py-0.5 text-[11px] text-muted-foreground">
            <Globe2 className="h-3 w-3" aria-hidden="true" />
            Globe
          </span>
          {layer !== null && (
            <button
              type="button"
              onClick={() => setWeatherLayer(null)}
              className="rounded border border-input px-2 py-0.5 text-[11px] font-medium text-muted-foreground transition-colors hover:bg-accent hover:text-foreground"
            >
              Clear
            </button>
          )}
        </div>
      </div>

      {ready === false && (
        <p className="flex items-start gap-2 rounded-md border border-amber-500/50 bg-amber-500/10 p-2 text-[11px] text-amber-800 dark:text-amber-200">
          <AlertTriangle className="mt-0.5 h-3.5 w-3.5 shrink-0" aria-hidden="true" />
          Weather data is not connected. Configure a weather upstream, rendered-tile folder, or <code className="font-mono">FORTRESS_WEATHER_DB_DSN</code> to enable layers.
        </p>
      )}

      <div className="grid grid-cols-2 gap-2 sm:grid-cols-3">
        {WEATHER_LAYERS.map((w) => {
          const selected = layer === w.id;
          const Icon = LAYER_ICON[w.id];
          return (
            <button
              key={w.id}
              type="button"
              aria-pressed={selected}
              disabled={ready === false}
              onClick={() => pick(w.id)}
              className={cn(
                "flex min-h-10 items-center justify-center gap-2 rounded-md border px-3 py-1.5 text-center text-sm font-medium leading-tight transition-colors",
                "hover:bg-accent hover:text-accent-foreground",
                selected
                  ? "border-primary bg-primary text-primary-foreground hover:bg-primary hover:text-primary-foreground"
                  : "border-input bg-background",
              )}
            >
              <Icon className="h-3.5 w-3.5 shrink-0 opacity-85" aria-hidden="true" />
              <span>{w.short}</span>
            </button>
          );
        })}
      </div>

      {layer !== null && (
        <div className="space-y-2 rounded-md border border-border/60 bg-muted/25 px-3 py-2 text-xs text-muted-foreground">
          <div className="flex items-center gap-3">
            <label htmlFor="weather-overlay-opacity" className="shrink-0">
              Overlay opacity
            </label>
            <input
              id="weather-overlay-opacity"
              type="range"
              min={20}
              max={100}
              step={5}
              value={Math.round(opacity * 100)}
              onChange={(e) => setWeatherOpacity(Number(e.target.value) / 100)}
              className="h-1.5 flex-1 accent-primary"
            />
            <span className="w-9 text-right tabular-nums">{Math.round(opacity * 100)}%</span>
          </div>
          <label className="flex cursor-pointer items-center gap-2">
            <input
              type="checkbox"
              checked={isobars}
              onChange={(e) => setWeatherIsobars(e.target.checked)}
            />
            <span>Show MSL Pressure Isobars (hPa)</span>
          </label>
        </div>
      )}
    </div>
  );
}
