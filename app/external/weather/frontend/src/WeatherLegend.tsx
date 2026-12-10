import React, { useEffect, useState } from 'react';

export interface LegendColorStop {
  value: number;
  color: string;
}

export interface LegendData {
  variable: string;
  name: string;
  unit: string;
  display_range: [number, number];
  log: boolean;
  stops: Array<[number, [number, number, number, number]]>;
}

interface WeatherLegendProps {
  activeVariable: string;
  apiBaseUrl?: string;
}

interface TickItem {
  pct: number;
  label: string;
}

const DEFAULT_API_BASE_URL = typeof window !== 'undefined'
  ? `http://${window.location.hostname}:8082`
  : 'http://localhost:8082';

export const WeatherLegend: React.FC<WeatherLegendProps> = ({
  activeVariable,
  apiBaseUrl = DEFAULT_API_BASE_URL,
}) => {
  const [legendData, setLegendData] = useState<LegendData | null>(null);
  const [isLoading, setIsLoading] = useState<boolean>(true);

  useEffect(() => {
    let isMounted = true;
    if (!activeVariable || activeVariable === 'none') {
      setLegendData(null);
      setIsLoading(false);
      return;
    }

    setIsLoading(true);

    fetch(`${apiBaseUrl}/weather/legend/${activeVariable}`)
      .then((res) => {
        if (!res.ok) throw new Error('Legend fetch failed');
        return res.json();
      })
      .then((data: LegendData) => {
        if (isMounted) {
          setLegendData(data);
          setIsLoading(false);
        }
      })
      .catch((err) => {
        console.warn('Could not load legend from backend:', err);
        if (isMounted) {
          setIsLoading(false);
        }
      });

    return () => {
      isMounted = false;
    };
  }, [activeVariable, apiBaseUrl]);

  if (isLoading || !legendData || !legendData.stops || legendData.stops.length === 0) {
    return null;
  }

  const { variable, name, unit, display_range, log: isLog, stops } = legendData;
  const [minVal, maxVal] = display_range;

  // Calculate CSS gradient stops
  const gradientStops = stops
    .map(([val, [r, g, b, a]]) => {
      let pct = 0;
      if (isLog) {
        const logMin = Math.log10(Math.max(minVal, 1e-4));
        const logMax = Math.log10(Math.max(maxVal, 1e-4));
        const logVal = Math.log10(Math.max(val, 1e-4));
        pct = ((logVal - logMin) / (logMax - logMin)) * 100;
      } else {
        pct = ((val - minVal) / Math.max(maxVal - minVal, 1e-6)) * 100;
      }
      pct = Math.max(0, Math.min(100, pct));
      const alphaNorm = (a / 255).toFixed(2);
      return `rgba(${r}, ${g}, ${b}, ${alphaNorm}) ${pct.toFixed(1)}%`;
    })
    .join(', ');

  // Compute ticks embedded directly inside the pill capsule
  let ticks: TickItem[] = [];

  if (variable === 'temperature_2m' || variable === 'temperature') {
    ticks = [
      { pct: 8, label: '-20' },
      { pct: 23, label: '-10' },
      { pct: 38, label: '0' },
      { pct: 53, label: '10' },
      { pct: 68, label: '20' },
      { pct: 83, label: '30' },
      { pct: 95, label: '40' },
    ];
  } else if (variable === 'precipitation') {
    ticks = [
      { pct: 8, label: '0' },
      { pct: 28, label: '1' },
      { pct: 50, label: '5' },
      { pct: 72, label: '15' },
      { pct: 94, label: '30' },
    ];
  } else if (variable === 'wind_speed_10m' || variable === 'wind_gusts_10m') {
    ticks = [
      { pct: 8, label: '0' },
      { pct: 26, label: '5' },
      { pct: 48, label: '12' },
      { pct: 70, label: '20' },
      { pct: 94, label: '35' },
    ];
  } else if (variable === 'relative_humidity_2m') {
    ticks = [
      { pct: 8, label: '0' },
      { pct: 32, label: '30' },
      { pct: 52, label: '50' },
      { pct: 74, label: '70' },
      { pct: 94, label: '100' },
    ];
  } else if (variable === 'cloud_cover') {
    ticks = [
      { pct: 6, label: '0%' },
      { pct: 24, label: '20%' },
      { pct: 42, label: '40%' },
      { pct: 60, label: '60%' },
      { pct: 78, label: '80%' },
      { pct: 94, label: '100%' },
    ];
  } else if (variable === 'snow_depth') {
    ticks = [
      { pct: 8, label: '0' },
      { pct: 35, label: '10' },
      { pct: 65, label: '100' },
      { pct: 94, label: '500' },
    ];
  } else if (variable === 'pressure_msl') {
    ticks = [
      { pct: 8, label: '980' },
      { pct: 36, label: '1005' },
      { pct: 66, label: '1015' },
      { pct: 94, label: '1035' },
    ];
  } else if (unit === '°') {
    // Direction ticks
    ticks = [
      { pct: 5, label: 'N' },
      { pct: 25, label: 'E' },
      { pct: 50, label: 'S' },
      { pct: 75, label: 'W' },
      { pct: 95, label: 'N' },
    ];
  } else {
    // General numeric ticks for other variables
    const candidateStops = stops.filter((_, idx) => {
      if (stops.length <= 6) return true;
      return idx % 2 === 0 || idx === stops.length - 1;
    });

    ticks = candidateStops.map(([val]) => {
      let pct = 0;
      if (isLog) {
        const logMin = Math.log10(Math.max(minVal, 1e-4));
        const logMax = Math.log10(Math.max(maxVal, 1e-4));
        const logVal = Math.log10(Math.max(val, 1e-4));
        pct = ((logVal - logMin) / (logMax - logMin)) * 100;
      } else {
        pct = ((val - minVal) / Math.max(maxVal - minVal, 1e-6)) * 100;
      }
      return {
        pct: Math.max(8, Math.min(94, pct)),
        label: String(val),
      };
    });
  }

  const isCloud = variable === 'cloud_cover';

  return (
    <div style={{ display: 'flex', flexDirection: 'column', alignItems: 'flex-start', userSelect: 'none' }}>
      {/* Subtle layer name label above pill */}
      <div style={{ marginBottom: '4px', paddingLeft: '8px' }}>
        <span
          style={{
            fontSize: '11px',
            fontWeight: 700,
            color: 'rgba(255, 255, 255, 0.9)',
            textShadow: '0 1px 3px rgba(0, 0, 0, 0.9)',
            letterSpacing: '0.5px',
            textTransform: 'uppercase',
          }}
        >
          {variable === 'cloud_cover'
            ? 'Cloud Coverage (%)'
            : variable === 'snow_depth'
            ? 'Snow Depth (cm)'
            : `${name} ${unit ? `(${unit})` : ''}`}
        </span>
      </div>

      {/* Continuous Color Scale Capsule */}
      <div
        style={{
          position: 'relative',
          width: 'clamp(280px, 360px, 88vw)',
          height: '26px',
          borderRadius: '9999px',
          overflow: 'hidden',
          backgroundColor: isCloud ? '#1e293b' : 'rgba(15, 23, 42, 0.75)',
          backgroundImage: isCloud
            ? 'linear-gradient(45deg, #0f172a 25%, transparent 25%), linear-gradient(-45deg, #0f172a 25%, transparent 25%), linear-gradient(45deg, transparent 75%, #0f172a 75%), linear-gradient(-45deg, transparent 75%, #0f172a 75%)'
            : undefined,
          backgroundSize: isCloud ? '8px 8px' : undefined,
          boxShadow: '0 4px 14px rgba(0, 0, 0, 0.65), 0 0 0 1px rgba(0, 0, 0, 0.4), inset 0 1px 1px rgba(255, 255, 255, 0.25)',
        }}
      >
        {/* Continuous Gradient Fill */}
        <div
          style={{
            position: 'absolute',
            inset: 0,
            background: `linear-gradient(to right, ${gradientStops})`,
          }}
        />

        {/* Embedded White Drop-Shadowed Labels */}
        {ticks.map((t, idx) => (
          <span
            key={idx}
            style={{
              position: 'absolute',
              left: `${t.pct}%`,
              top: '50%',
              transform: 'translate(-50%, -50%)',
              fontSize: '12.5px',
              fontWeight: 600,
              fontFamily: 'var(--font-sans)',
              color: '#ffffff',
              textShadow: '0 1px 2px rgba(0, 0, 0, 0.95), 0 0 2px rgba(0, 0, 0, 0.9)',
              letterSpacing: '-0.3px',
              whiteSpace: 'nowrap',
              pointerEvents: 'none',
            }}
          >
            {t.label}
          </span>
        ))}
      </div>
    </div>
  );
};
