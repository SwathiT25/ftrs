import React, { useEffect, useMemo, useState } from 'react';
import { X, Calendar, TrendingUp, MapPin, Loader2 } from 'lucide-react';

interface SeriesPoint {
  time: string;
  temperature_2m: number | null;
  relative_humidity_2m: number | null;
  precipitation: number | null;
  wind_speed_10m: number | null;
  cloud_cover: number | null;
  pressure_msl: number | null;
}

interface PointWeatherGraphModalProps {
  isOpen: boolean;
  lat: number;
  lon: number;
  locationName: string;
  profile: string;
  model: string;
  apiBaseUrl: string;
  onClose: () => void;
}

const CHART_VARS = [
  { id: 'temperature_2m', label: 'Temperature', unit: '°C', color: '#f97316' },
  { id: 'wind_speed_10m', label: 'Wind Speed', unit: 'km/h', color: '#34d399' },
  { id: 'precipitation', label: 'Rain', unit: 'mm/h', color: '#60a5fa' },
  { id: 'relative_humidity_2m', label: 'Humidity', unit: '%', color: '#38bdf8' },
  { id: 'pressure_msl', label: 'Pressure', unit: 'hPa', color: '#a78bfa' },
] as const;

type ChartVarId = (typeof CHART_VARS)[number]['id'];

export const PointWeatherGraphModal: React.FC<PointWeatherGraphModalProps> = ({
  isOpen,
  lat,
  lon,
  locationName,
  profile,
  model,
  apiBaseUrl,
  onClose,
}) => {
  const todayUtc = useMemo(() => new Date().toISOString().slice(0, 10), []);
  const defaultStart = useMemo(() => {
    const d = new Date();
    d.setUTCDate(d.getUTCDate() - 2);
    return d.toISOString().slice(0, 10);
  }, []);
  const defaultEnd = useMemo(() => {
    const d = new Date();
    d.setUTCDate(d.getUTCDate() + 5);
    return d.toISOString().slice(0, 10);
  }, []);

  const [startDate, setStartDate] = useState<string>(defaultStart);
  const [endDate, setEndDate] = useState<string>(defaultEnd);
  const [minDate, setMinDate] = useState<string>('');
  const [maxDate, setMaxDate] = useState<string>('');
  const [activeVar, setActiveVar] = useState<ChartVarId>('temperature_2m');
  const [series, setSeries] = useState<SeriesPoint[]>([]);
  const [resolvedName, setResolvedName] = useState<string>(locationName);
  const [loading, setLoading] = useState<boolean>(false);
  const [hoverIdx, setHoverIdx] = useState<number | null>(null);

  useEffect(() => {
    setResolvedName(locationName);
  }, [locationName]);

  useEffect(() => {
    if (!isOpen) return;
    let cancelled = false;
    setLoading(true);
    const url = `${apiBaseUrl}/weather/point/series?lat=${lat}&lon=${lon}&start_date=${encodeURIComponent(
      startDate
    )}&end_date=${encodeURIComponent(endDate)}&profile=${profile}&model=${model}`;

    fetch(url)
      .then((r) => r.json())
      .then((data) => {
        if (cancelled) return;
        setSeries(data.series || []);
        if (data.location_name) setResolvedName(data.location_name);
        if (data.min_date) setMinDate(data.min_date);
        if (data.max_date) setMaxDate(data.max_date);
      })
      .catch(() => {
        if (!cancelled) setSeries([]);
      })
      .finally(() => {
        if (!cancelled) setLoading(false);
      });

    return () => {
      cancelled = true;
    };
  }, [isOpen, lat, lon, startDate, endDate, profile, model, apiBaseUrl]);

  if (!isOpen) return null;

  const varMeta = CHART_VARS.find((v) => v.id === activeVar) || CHART_VARS[0];
  const validPoints = series
    .map((pt, idx) => ({ idx, time: pt.time, val: pt[activeVar] }))
    .filter((p): p is { idx: number; time: string; val: number } => p.val !== null && p.val !== undefined);

  const values = validPoints.map((p) => p.val);
  const minVal = values.length ? Math.min(...values) : 0;
  const maxVal = values.length ? Math.max(...values) : 1;
  const avgVal = values.length ? values.reduce((a, b) => a + b, 0) / values.length : 0;
  const span = maxVal - minVal || 1;

  const W = 680;
  const H = 220;
  const PAD_L = 48;
  const PAD_R = 16;
  const PAD_T = 16;
  const PAD_B = 34;
  const plotW = W - PAD_L - PAD_R;
  const plotH = H - PAD_T - PAD_B;

  const coords = validPoints.map((p, i) => {
    const x = PAD_L + (validPoints.length > 1 ? (i / (validPoints.length - 1)) * plotW : plotW / 2);
    const y = PAD_T + plotH - ((p.val - minVal) / span) * plotH;
    return { ...p, x, y };
  });

  const linePath = coords.map((c, i) => `${i === 0 ? 'M' : 'L'} ${c.x.toFixed(1)} ${c.y.toFixed(1)}`).join(' ');
  const areaPath =
    coords.length > 1
      ? `${linePath} L ${coords[coords.length - 1].x.toFixed(1)} ${PAD_T + plotH} L ${coords[0].x.toFixed(1)} ${
          PAD_T + plotH
        } Z`
      : '';

  const applyPreset = (daysBack: number, daysForward: number) => {
    const s = new Date();
    s.setUTCDate(s.getUTCDate() - daysBack);
    const e = new Date();
    e.setUTCDate(e.getUTCDate() + daysForward);
    const sStr = s.toISOString().slice(0, 10);
    const eStr = e.toISOString().slice(0, 10);
    setStartDate(minDate && sStr < minDate ? minDate : sStr);
    setEndDate(maxDate && eStr > maxDate ? maxDate : eStr);
  };

  const hovered = hoverIdx !== null && coords[hoverIdx] ? coords[hoverIdx] : null;

  return (
    <div
      style={{
        position: 'fixed',
        inset: 0,
        zIndex: 80,
        background: 'rgba(2, 6, 23, 0.72)',
        backdropFilter: 'blur(8px)',
        display: 'flex',
        alignItems: 'center',
        justifyContent: 'center',
        padding: '16px',
      }}
      onClick={onClose}
    >
      <div
        className="glass-panel"
        onClick={(e) => e.stopPropagation()}
        style={{
          width: '100%',
          maxWidth: '760px',
          background: 'rgba(11, 18, 33, 0.97)',
          border: '1px solid rgba(56, 189, 248, 0.3)',
          borderRadius: '16px',
          padding: '18px 20px',
          boxShadow: '0 24px 64px rgba(0,0,0,0.85)',
        }}
      >
        {/* Header */}
        <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'flex-start', marginBottom: '14px' }}>
          <div>
            <div style={{ display: 'flex', alignItems: 'center', gap: '8px', fontSize: '16px', fontWeight: 700, color: '#f8fafc' }}>
              <TrendingUp style={{ width: '18px', height: '18px', color: '#38bdf8' }} />
              <span>Weather Trend & Selective Dates</span>
            </div>
            <div style={{ display: 'flex', alignItems: 'center', gap: '6px', marginTop: '4px', fontSize: '12px', color: '#94a3b8' }}>
              <MapPin style={{ width: '13px', height: '13px', color: '#38bdf8' }} />
              <span style={{ color: '#e2e8f0', fontWeight: 600 }}>{resolvedName}</span>
              <span style={{ fontFamily: 'var(--font-mono)', fontSize: '11px' }}>
                ({lat.toFixed(3)}° N, {lon.toFixed(3)}° E)
              </span>
            </div>
          </div>
          <button
            onClick={onClose}
            style={{
              background: 'rgba(255,255,255,0.06)',
              border: '1px solid rgba(255,255,255,0.12)',
              borderRadius: '8px',
              padding: '6px',
              color: '#94a3b8',
              cursor: 'pointer',
            }}
            title="Close Graph"
          >
            <X style={{ width: '16px', height: '16px' }} />
          </button>
        </div>

        {/* Selective Date Range Controls */}
        <div
          style={{
            display: 'flex',
            flexWrap: 'wrap',
            alignItems: 'center',
            justifyContent: 'space-between',
            gap: '10px',
            background: 'rgba(0,0,0,0.35)',
            border: '1px solid rgba(255,255,255,0.08)',
            borderRadius: '10px',
            padding: '10px 12px',
            marginBottom: '12px',
          }}
        >
          <div style={{ display: 'flex', alignItems: 'center', gap: '8px', flexWrap: 'wrap' }}>
            <Calendar style={{ width: '14px', height: '14px', color: '#38bdf8' }} />
            <label style={{ fontSize: '11px', color: '#94a3b8' }}>
              From:
              <input
                type="date"
                value={startDate}
                min={minDate || undefined}
                max={endDate || maxDate || undefined}
                onChange={(e) => setStartDate(e.target.value)}
                style={{
                  marginLeft: '6px',
                  background: 'rgba(15, 23, 42, 0.9)',
                  border: '1px solid rgba(255,255,255,0.16)',
                  borderRadius: '6px',
                  color: '#f8fafc',
                  fontSize: '11px',
                  padding: '4px 6px',
                }}
              />
            </label>
            <label style={{ fontSize: '11px', color: '#94a3b8' }}>
              To:
              <input
                type="date"
                value={endDate}
                min={startDate || minDate || undefined}
                max={maxDate || undefined}
                onChange={(e) => setEndDate(e.target.value)}
                style={{
                  marginLeft: '6px',
                  background: 'rgba(15, 23, 42, 0.9)',
                  border: '1px solid rgba(255,255,255,0.16)',
                  borderRadius: '6px',
                  color: '#f8fafc',
                  fontSize: '11px',
                  padding: '4px 6px',
                }}
              />
            </label>
          </div>

          <div style={{ display: 'flex', alignItems: 'center', gap: '6px' }}>
            {[
              { label: 'Today', fn: () => { setStartDate(todayUtc); setEndDate(todayUtc); } },
              { label: 'Past 5d', fn: () => applyPreset(5, 0) },
              { label: 'Next 5d', fn: () => applyPreset(0, 5) },
              { label: '10-Day', fn: () => applyPreset(5, 5) },
              { label: 'All DB', fn: () => { if (minDate && maxDate) { setStartDate(minDate); setEndDate(maxDate); } } },
            ].map((p) => (
              <button
                key={p.label}
                onClick={p.fn}
                style={{
                  fontSize: '10px',
                  fontWeight: 600,
                  padding: '4px 8px',
                  borderRadius: '6px',
                  background: 'rgba(56, 189, 248, 0.12)',
                  border: '1px solid rgba(56, 189, 248, 0.25)',
                  color: '#38bdf8',
                  cursor: 'pointer',
                }}
              >
                {p.label}
              </button>
            ))}
          </div>
        </div>

        {/* Variable Selector Tabs */}
        <div style={{ display: 'flex', gap: '6px', flexWrap: 'wrap', marginBottom: '12px' }}>
          {CHART_VARS.map((v) => {
            const active = v.id === activeVar;
            return (
              <button
                key={v.id}
                onClick={() => setActiveVar(v.id)}
                style={{
                  padding: '5px 11px',
                  borderRadius: '8px',
                  fontSize: '11px',
                  fontWeight: active ? 700 : 500,
                  background: active ? `${v.color}26` : 'rgba(255,255,255,0.04)',
                  border: `1px solid ${active ? v.color : 'rgba(255,255,255,0.1)'}`,
                  color: active ? v.color : '#94a3b8',
                  cursor: 'pointer',
                }}
              >
                {v.label} ({v.unit})
              </button>
            );
          })}
        </div>

        {/* Summary Stats */}
        <div style={{ display: 'grid', gridTemplateColumns: 'repeat(3, 1fr)', gap: '8px', marginBottom: '12px' }}>
          {[
            { label: 'Minimum', value: values.length ? `${minVal.toFixed(1)} ${varMeta.unit}` : '--' },
            { label: 'Average', value: values.length ? `${avgVal.toFixed(1)} ${varMeta.unit}` : '--' },
            { label: 'Maximum', value: values.length ? `${maxVal.toFixed(1)} ${varMeta.unit}` : '--' },
          ].map((s) => (
            <div
              key={s.label}
              style={{
                background: 'rgba(255,255,255,0.03)',
                border: '1px solid rgba(255,255,255,0.07)',
                borderRadius: '8px',
                padding: '8px 10px',
                display: 'flex',
                justifyContent: 'space-between',
                alignItems: 'center',
              }}
            >
              <span style={{ fontSize: '11px', color: '#94a3b8' }}>{s.label}</span>
              <span style={{ fontSize: '13px', fontWeight: 700, color: '#f8fafc', fontFamily: 'var(--font-mono)' }}>{s.value}</span>
            </div>
          ))}
        </div>

        {/* SVG Line Chart */}
        <div
          style={{
            position: 'relative',
            background: 'rgba(0,0,0,0.4)',
            border: '1px solid rgba(255,255,255,0.08)',
            borderRadius: '10px',
            padding: '10px',
            minHeight: '230px',
            display: 'flex',
            alignItems: 'center',
            justifyContent: 'center',
          }}
        >
          {loading ? (
            <div style={{ display: 'flex', alignItems: 'center', gap: '8px', color: '#94a3b8', fontSize: '12px' }}>
              <Loader2 style={{ width: '16px', height: '16px', animation: 'spin 1s linear infinite', color: '#38bdf8' }} />
              <span>Sampling weather series from ShaktiDB...</span>
            </div>
          ) : coords.length === 0 ? (
            <div style={{ color: '#64748b', fontSize: '12px' }}>No data available for the selected date range.</div>
          ) : (
            <svg
              viewBox={`0 0 ${W} ${H}`}
              style={{ width: '100%', height: 'auto', overflow: 'visible' }}
              onMouseLeave={() => setHoverIdx(null)}
            >
              <defs>
                <linearGradient id="chartGrad" x1="0" y1="0" x2="0" y2="1">
                  <stop offset="0%" stopColor={varMeta.color} stopOpacity="0.35" />
                  <stop offset="100%" stopColor={varMeta.color} stopOpacity="0.02" />
                </linearGradient>
              </defs>

              {/* Y Gridlines */}
              {[0, 0.25, 0.5, 0.75, 1].map((t) => {
                const y = PAD_T + plotH - t * plotH;
                const labelVal = (minVal + t * span).toFixed(1);
                return (
                  <g key={t}>
                    <line x1={PAD_L} y1={y} x2={W - PAD_R} y2={y} stroke="rgba(255,255,255,0.07)" strokeDasharray="3 3" />
                    <text x={PAD_L - 6} y={y + 3} textAnchor="end" fill="#64748b" fontSize="10" fontFamily="monospace">
                      {labelVal}
                    </text>
                  </g>
                );
              })}

              {/* Area + Line */}
              {areaPath && <path d={areaPath} fill="url(#chartGrad)" />}
              <path d={linePath} fill="none" stroke={varMeta.color} strokeWidth="2.2" strokeLinejoin="round" />

              {/* X Axis Labels */}
              {coords
                .filter((_, idx) => idx === 0 || idx === coords.length - 1 || idx % Math.max(1, Math.floor(coords.length / 5)) === 0)
                .map((c) => (
                  <text key={c.idx} x={c.x} y={H - 8} textAnchor="middle" fill="#64748b" fontSize="9.5" fontFamily="monospace">
                    {c.time.slice(5, 10)} {c.time.slice(11, 16)}
                  </text>
                ))}

              {/* Hover Targets */}
              {coords.map((c, i) => (
                <circle
                  key={c.idx}
                  cx={c.x}
                  cy={c.y}
                  r={hoverIdx === i ? 5 : 3}
                  fill={hoverIdx === i ? '#fff' : varMeta.color}
                  stroke={varMeta.color}
                  strokeWidth="1.5"
                  style={{ cursor: 'pointer' }}
                  onMouseEnter={() => setHoverIdx(i)}
                />
              ))}

              {/* Tooltip */}
              {hovered && (
                <g>
                  <line x1={hovered.x} y1={PAD_T} x2={hovered.x} y2={PAD_T + plotH} stroke="rgba(255,255,255,0.25)" />
                  <rect
                    x={Math.min(hovered.x + 8, W - 155)}
                    y={Math.max(PAD_T, hovered.y - 36)}
                    width="148"
                    height="32"
                    rx="6"
                    fill="rgba(11, 18, 33, 0.95)"
                    stroke={varMeta.color}
                  />
                  <text
                    x={Math.min(hovered.x + 16, W - 147)}
                    y={Math.max(PAD_T + 13, hovered.y - 22)}
                    fill="#94a3b8"
                    fontSize="9.5"
                    fontFamily="monospace"
                  >
                    {new Date(hovered.time).toLocaleString('en-GB', {
                      month: 'short',
                      day: 'numeric',
                      hour: '2-digit',
                      minute: '2-digit',
                      hour12: false,
                      timeZone: 'Asia/Kolkata',
                    })} IST
                  </text>
                  <text
                    x={Math.min(hovered.x + 16, W - 147)}
                    y={Math.max(PAD_T + 26, hovered.y - 9)}
                    fill="#f8fafc"
                    fontSize="11"
                    fontWeight="bold"
                    fontFamily="monospace"
                  >
                    {hovered.val} {varMeta.unit}
                  </text>
                </g>
              )}
            </svg>
          )}
        </div>
      </div>
    </div>
  );
};
