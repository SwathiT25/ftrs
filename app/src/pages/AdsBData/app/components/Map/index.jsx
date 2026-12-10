import { useCallback, useMemo, useRef, useState } from 'react';
import { ZoneLayerButton, EMPTY_ZONE_SEL } from './ZoneLayers';
import { borderDistanceKm } from '../../lib/displayFormat';
import { createHoverStore } from './hoverStore';
import WorldMap from './WorldMap';
import { useFlight } from '../../context/FlightContext';
import { SYMBOL_LABELS, symbolSvg, symbolClassOf } from '../../lib/aircraftSymbols';
import { useTheme } from '../../context/ThemeContext';

// ─── Rich animated hover card ─────────────────────────────────────────────────
function Tooltip({ x, y, flight, isDark }) {
  const alt  = flight.altitude > 0 ? `${flight.altitude.toLocaleString()} ft` : 'GND';
  const spd  = flight.speed   ? `${Math.round(flight.speed)} kts` : '—';
  const vspd = flight.verticalRate
    ? (flight.verticalRate > 50 ? `▲ ${Math.round(flight.verticalRate)} fpm` :
       flight.verticalRate < -50 ? `▼ ${Math.abs(Math.round(flight.verticalRate))} fpm` : '→ level')
    : null;

  // Classify icon
  const typeIcon = flight.type === 'Military' ? '✈ MIL'
                 : flight.type === 'UAV'       ? '⬡ UAV'
                 : flight.type === 'Private'   ? '✈ PVT'
                 : '✈';

  return (
    <div
      className="absolute pointer-events-none z-[2000]"
      style={{
        left: x + 18,
        top:  y - 60,
        animation: 'tooltipFadeIn 0.15s ease-out forwards',
      }}
    >
      {/* Arrow */}
      <div style={{
        position: 'absolute', left: -6, top: 20,
        width: 0, height: 0,
        borderTop: '6px solid transparent',
        borderBottom: '6px solid transparent',
        borderRight: `6px solid ${isDark ? '#1e1e24' : '#ffffff'}`,
      }} />

      <div style={{
        minWidth: 190,
        backgroundColor: isDark ? '#1e1e24' : '#ffffff',
        border: `1px solid ${isDark ? '#333' : '#e4e4e7'}`,
        borderLeft: `3px solid ${flight.color}`,
        borderRadius: 10,
        boxShadow: isDark
          ? '0 8px 32px rgba(0,0,0,0.6), 0 0 0 1px rgba(255,255,255,0.04)'
          : '0 8px 24px rgba(0,0,0,0.14)',
        padding: '10px 12px',
        fontFamily: 'monospace',
      }}>
        {/* Header: callsign + type badge */}
        <div style={{ display:'flex', alignItems:'center', justifyContent:'space-between', marginBottom: 6 }}>
          <span style={{ fontSize: 13, fontWeight: 900, letterSpacing: '0.04em', color: flight.color }}>
            {flight.callsign || '—'}
          </span>
          <span style={{
            fontSize: 8, fontWeight: 800, letterSpacing: '0.1em',
            padding: '2px 6px', borderRadius: 4,
            backgroundColor: `${flight.color}22`,
            color: flight.color,
            border: `1px solid ${flight.color}44`,
          }}>
            {typeIcon}
          </span>
        </div>

        {/* Divider */}
        <div style={{ height: 1, backgroundColor: isDark ? '#2a2a32' : '#f0f0f0', margin: '6px 0' }} />

        {/* Altitude + Speed row */}
        <div style={{ display:'flex', gap: 14, marginBottom: 4 }}>
          <div>
            <div style={{ fontSize: 8, color: isDark ? '#555' : '#aaa', letterSpacing: '0.08em', textTransform:'uppercase' }}>Altitude</div>
            <div style={{ fontSize: 11, fontWeight: 700, color: isDark ? '#e4e4e7' : '#1e293b', marginTop: 1 }}>{alt}</div>
          </div>
          <div>
            <div style={{ fontSize: 8, color: isDark ? '#555' : '#aaa', letterSpacing: '0.08em', textTransform:'uppercase' }}>Speed</div>
            <div style={{ fontSize: 11, fontWeight: 700, color: isDark ? '#e4e4e7' : '#1e293b', marginTop: 1 }}>{spd}</div>
          </div>
          {vspd && (
            <div>
              <div style={{ fontSize: 8, color: isDark ? '#555' : '#aaa', letterSpacing: '0.08em', textTransform:'uppercase' }}>V/S</div>
              <div style={{ fontSize: 11, fontWeight: 700, color: isDark ? '#e4e4e7' : '#1e293b', marginTop: 1 }}>{vspd}</div>
            </div>
          )}
        </div>

        {/* Aircraft type */}
        {flight.aircraft && (
          <div style={{ fontSize: 9, color: isDark ? '#666' : '#999', marginTop: 4 }}>
            {flight.aircraft}
          </div>
        )}

        {/* Registration */}
        {flight.registration && (() => {
          const rawCountry = flight.reg_country ? flight.reg_country.replace(/\(predicted\)/gi, '').trim() : '';
          return (
            <div style={{ fontSize: 9, color: isDark ? '#444' : '#bbb', marginTop: 2 }}>
              Reg: {flight.registration} {rawCountry ? (flight.is_country_predicted ? `(${rawCountry} (predicted))` : `(${rawCountry})`) : ''}
            </div>
          );
        })()}
        
        {/* Current Position */}
        {flight.latLon && (
          <div style={{ fontSize: 9, color: isDark ? '#444' : '#bbb', marginTop: 2 }}>
            Pos: {flight.latLon[0].toFixed(4)}, {flight.latLon[1].toFixed(4)}
          </div>
        )}

        {/* REG COUNTRY fallback if no registration */}
        {!flight.registration && flight.reg_country && (() => {
          const rawCountry = flight.reg_country ? flight.reg_country.replace(/\(predicted\)/gi, '').trim() : '';
          return (
            <div style={{ fontSize: 9, color: isDark ? '#444' : '#bbb', marginTop: 2 }}>
              Country: {flight.is_country_predicted ? `${rawCountry} (predicted)` : rawCountry}
            </div>
          );
        })()}

        {/* Border Distance & Direction */}
        {(() => {
           const distance = borderDistanceKm(flight.raw?.border_proximity_km ?? flight.border_proximity_km);
           if (distance == null) return null;
           const dir = Number(flight.border_closing_speed) > 5 ? ' (Towards)' : Number(flight.border_closing_speed) < -5 ? ' (Away)' : '';
           return (
              <div style={{ fontSize: 9, color: isDark ? '#8b5cf6' : '#7c3aed', marginTop: 4, fontWeight: 600 }}>
                Border distance: {Math.round(Number(distance))} km / {(Number(distance) / 1.852).toFixed(1)} NM{dir}
              </div>
           );
        })()}

        {/* Squawk if anomaly */}
        {flight.status === 'anomaly' && (
          <div style={{
            marginTop: 6, padding: '3px 6px', borderRadius: 4,
            backgroundColor: 'rgba(239,68,68,0.1)', border: '1px solid rgba(239,68,68,0.3)',
            fontSize: 8, fontWeight: 800, letterSpacing: '0.08em', color: '#ef4444',
          }}>
            ⚠ ANOMALY DETECTED
          </div>
        )}
      </div>
    </div>
  );
}

function LoadingOverlay({ isDark }) {
  return (
    <div className="absolute inset-0 flex items-center justify-center z-[2000] pointer-events-none">
      <div
        className="flex items-center gap-3 px-4 py-3 rounded-lg border"
        style={{
          backgroundColor: isDark ? 'rgba(28,28,28,0.92)' : 'rgba(255,255,255,0.92)',
          borderColor: isDark ? '#333' : '#e4e4e7',
          backdropFilter: 'blur(8px)',
        }}
      >
        <div
          className="w-4 h-4 rounded-full border-2 border-t-transparent animate-spin"
          style={{ borderColor: '#3b82f6', borderTopColor: 'transparent' }}
        />
        <span className="font-display text-[9px] tracking-widest" style={{ color: isDark ? '#a1a1aa' : '#71717a' }}>
          FETCHING FLIGHTS
        </span>
      </div>
    </div>
  );
}

function ErrorOverlay({ message, isDark }) {
  return (
    <div className="absolute inset-0 flex items-center justify-center z-[2000] pointer-events-none">
      <div
        className="px-4 py-3 rounded-lg border text-center max-w-xs"
        style={{
          backgroundColor: isDark ? 'rgba(28,28,28,0.92)' : 'rgba(255,255,255,0.92)',
          borderColor: 'rgba(239,68,68,0.4)',
          backdropFilter: 'blur(8px)',
        }}
      >
        <div className="font-display text-[10px] tracking-wider text-red-400 mb-1">CONNECTION ERROR</div>
        <div className="text-[10px]" style={{ color: isDark ? '#a1a1aa' : '#71717a' }}>{message}</div>
      </div>
    </div>
  );
}

function FlightCategoryLegend({ isDark, hasSelectedFlight, hiddenSymbols, toggleSymbol, showAllSymbols }) {
  // Closed by default: a small button opens the legend, a × closes it again. Not remembered between visits.
  const [open, setOpen] = useState(false);
  const categories = [
    { label: 'Alert & Anomaly Aircraft', color: '#ef4444' },
    { label: 'Military Aircraft & UAVs',  color: '#f59e0b' },
    { label: 'Other / Civilian Aircraft', color: '#10b981' },
  ];
  const place = {
    bottom: '16px',
    right: hasSelectedFlight ? 'calc(var(--adsb-detail-panel-offset, 420px) + 16px)' : '16px',
  };
  const surface = {
    backgroundColor: isDark ? 'rgba(10, 17, 43, 0.92)' : 'rgba(255, 255, 255, 0.92)',
    borderColor: isDark ? '#16223A' : '#e4e4e7',
    backdropFilter: 'blur(12px)',
  };

  if (!open) {
    return (
      <button
        type="button"
        onClick={() => setOpen(true)}
        title="Show legend (colours and symbols)"
        aria-label="Show legend"
        className="absolute z-[1000] w-8 h-8 rounded-lg border flex items-center justify-center shadow-2xl cursor-pointer hover:brightness-125 transition"
        style={{ ...place, ...surface, color: isDark ? '#8492D3' : '#64748b' }}
      >
        <svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round">
          <circle cx="5" cy="6" r="1.5" fill="currentColor" /><circle cx="5" cy="12" r="1.5" fill="currentColor" /><circle cx="5" cy="18" r="1.5" fill="currentColor" />
          <path d="M10 6h10M10 12h10M10 18h10" />
        </svg>
      </button>
    );
  }

  return (
    <div
      className="absolute z-[1000] p-3 rounded-xl border text-[9px] font-mono select-none pointer-events-none shadow-2xl"
      style={{ ...place, ...surface }}
    >
      <div className="flex items-center justify-between mb-2">
        <div className="font-bold tracking-wider uppercase text-[9px] text-[#8492D3]">FLIGHT COLOR CODE</div>
        <button
          type="button"
          onClick={() => setOpen(false)}
          title="Hide legend"
          aria-label="Hide legend"
          className="pointer-events-auto ml-4 w-5 h-5 rounded flex items-center justify-center cursor-pointer hover:brightness-150 text-[13px] leading-none"
          style={{ color: isDark ? '#8492D3' : '#64748b' }}
        >
          ×
        </button>
      </div>
      <div className="flex flex-col gap-1.5">
        {categories.map((c, i) => (
          <div key={i} className="flex items-center gap-2">
            <span className="w-2 h-2 rounded-full flex-shrink-0" style={{ backgroundColor: c.color }} />
            <span className="font-semibold text-[10px]" style={{ color: isDark ? '#EEEEF5' : '#0f172a' }}>{c.label}</span>
          </div>
        ))}
      </div>
      {/* Shapes only: colours above keep their meaning for every symbol. */}
      <div className="font-bold tracking-wider mt-2.5 mb-1.5 uppercase text-[9px] text-[#8492D3]" style={{ borderTop: `1px solid ${isDark ? '#16223A' : '#e4e4e7'}`, paddingTop: 8 }}>
        SYMBOLS
      </div>
      <div className="grid grid-cols-2 gap-x-3 gap-y-1 pointer-events-auto">
        {Object.entries(SYMBOL_LABELS).map(([cls, label]) => (
          <label key={cls} className="flex items-center gap-1.5 cursor-pointer" title={hiddenSymbols.has(cls) ? `Show ${label}` : `Hide ${label}`}>
            <input type="checkbox" className="w-3 h-3 flex-shrink-0 cursor-pointer" checked={!hiddenSymbols.has(cls)} onChange={() => toggleSymbol(cls)} />
            <span className="flex-shrink-0" style={{ lineHeight: 0, opacity: hiddenSymbols.has(cls) ? 0.35 : 1 }} dangerouslySetInnerHTML={{ __html: symbolSvg(cls, isDark ? '#94a3b8' : '#64748b', 13) }} />
            <span className="text-[9px]" style={{ color: isDark ? '#EEEEF5' : '#0f172a', opacity: hiddenSymbols.has(cls) ? 0.5 : 1 }}>{label}</span>
          </label>
        ))}
      </div>
      {hiddenSymbols.size > 0 && (
        <button type="button" onClick={showAllSymbols} className="pointer-events-auto mt-2 text-[9px] font-bold cursor-pointer text-[#3B82F6] hover:underline">
          Show all symbols ({hiddenSymbols.size} hidden)
        </button>
      )}
    </div>
  );
}

const CATEGORY_LABELS = { military: 'Military', uav: 'UAV', other: 'Other', unknown: 'Unknown' };

// Shown only while some category is switched off, so a mostly-empty map is never mistaken for a quiet sky.
function HiddenFlightsChip({ isDark, shown, total, selectedCategories, onShowAll }) {
  const keys = Object.keys(CATEGORY_LABELS);
  if (keys.every(k => selectedCategories[k])) return null;
  const on = keys.filter(k => selectedCategories[k]).map(k => CATEGORY_LABELS[k]);
  const hidden = Math.max(0, total - shown);
  return (
    <div
      className="absolute z-[1001] flex items-center gap-2 px-3 py-1.5 rounded-xl border text-[10px] font-mono font-bold shadow-xl backdrop-blur-md"
      style={{
        bottom: '56px', left: '60px', maxWidth: 'calc(100% - 300px)',   // above the lat/lon readout (bottom 14px), never over it
        backgroundColor: isDark ? 'rgba(10, 17, 43, 0.92)' : 'rgba(255,255,255,0.95)',
        borderColor: isDark ? '#16223A' : '#e4e4e7',
        color: isDark ? '#EEEEF5' : '#0f172a',
      }}
    >
      <span className="truncate">
        Showing {on.length ? on.join(' · ') : 'none'} — {hidden.toLocaleString('en-US')} hidden
      </span>
      <button
        onClick={onShowAll}
        className="flex-shrink-0 px-2 py-0.5 rounded-md border border-[#3B82F6]/50 bg-[#3B82F6]/15 text-[#3B82F6] cursor-pointer hover:bg-[#3B82F6]/25"
      >
        Show all
      </button>
    </div>
  );
}

export default function MapArea() {
  const { isDark } = useTheme();
  const { flights, selectedCategories, selectAllCategories, visibleFlights, selectedId, selectFlight, loading, error, predictions, isLive } = useFlight();
  // Hovering an aircraft only hides the coordinate readout. Held in a small store that just the
  // readout subscribes to: as state here it re-rendered the whole map on every mouse-over/out.
  const [hoverStore] = useState(createHoverStore);
  const containerRef = useRef(null);
  // Symbol legend checkboxes: every symbol is shown by default; unticking one hides those aircraft on the map
  const [hiddenSymbols, setHiddenSymbols] = useState(() => new Set());
  const toggleSymbol = useCallback((cls) => setHiddenSymbols((cur) => { const n = new Set(cur); if (n.has(cls)) n.delete(cls); else n.add(cls); return n; }), []);
  const showAllSymbols = useCallback(() => setHiddenSymbols(new Set()), []);
  const mapFlights = useMemo(
    () => (hiddenSymbols.size ? visibleFlights.filter((f) => f.id === selectedId || !hiddenSymbols.has(symbolClassOf(f))) : visibleFlights),
    [visibleFlights, hiddenSymbols, selectedId],
  );
  const [zoneSel, setZoneSel] = useState(EMPTY_ZONE_SEL);   // map zone layers (ADIZ / EEZ), closed button by default

  const handleMouseEnter = useCallback(() => hoverStore.set(true), [hoverStore]);
  const handleMouseLeave = useCallback(() => hoverStore.set(false), [hoverStore]);

  return (
    <div ref={containerRef} className="flex-1 relative overflow-hidden">
      <WorldMap
        flights={mapFlights}
        selectedId={selectedId}
        selectFlight={selectFlight}
        isDark={isDark}
        isLive={isLive}
        onMouseEnter={handleMouseEnter}
        onMouseLeave={handleMouseLeave}
        predictions={predictions}
        hoverStore={hoverStore}
        zoneSelection={zoneSel}
      />

      {loading && isLive && <LoadingOverlay isDark={isDark} />}
      {error && !loading && <ErrorOverlay message={error} isDark={isDark} />}
      {isLive && (
        <HiddenFlightsChip isDark={isDark} shown={visibleFlights.length} total={flights.length}
          selectedCategories={selectedCategories} onShowAll={selectAllCategories} />
      )}
      <ZoneLayerButton isDark={isDark} selection={zoneSel} setSelection={setZoneSel} right={selectedId ? 'calc(var(--adsb-detail-panel-offset, 420px) + 16px)' : 16} />
      <FlightCategoryLegend isDark={isDark} hasSelectedFlight={Boolean(selectedId)} hiddenSymbols={hiddenSymbols} toggleSymbol={toggleSymbol} showAllSymbols={showAllSymbols} />
    </div>
  );
}
