import { memo } from 'react';
import { motion } from 'framer-motion';
import StatusDot from '../ui/StatusDot';
import { useTheme } from '../../context/ThemeContext';
import { isPlaceholder, formatType, prettyValue, normalizeKey, borderDistanceKm } from '../../lib/displayFormat';

const TYPE_COLORS = {
  military: { text: '#fb923c', border: 'rgba(249,115,22,0.3)', bg: 'rgba(249,115,22,0.1)' },
  private:  { text: '#60a5fa', border: 'rgba(59,130,246,0.3)', bg: 'rgba(59,130,246,0.1)' },
  uav:      { text: '#c084fc', border: 'rgba(168,85,247,0.3)', bg: 'rgba(168,85,247,0.1)' },
  other:    { text: '#94a3af', border: 'rgba(148,163,184,0.25)', bg: 'rgba(148,163,184,0.08)' },
};

function ChevronRight() {
  return (
    <svg width="13" height="13" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2.5" strokeLinecap="round" strokeLinejoin="round">
      <polyline points="9 18 15 12 9 6" />
    </svg>
  );
}

const cardFlightFields = ['id', 'hex', 'callsign', 'registration', 'aircraft', 'status', 'is_country_predicted', 'altitude', 'speed', 'type', 'aircraft_subcategory'];
const areFlightCardPropsEqual = (prev, next) => prev.selected === next.selected && prev.index === next.index &&
  prev.starred === next.starred && prev.density === next.density && prev.selectFlight === next.selectFlight && prev.toggleWatchlist === next.toggleWatchlist &&
  prev.id === next.id && prev['aria-setsize'] === next['aria-setsize'] && prev['aria-posinset'] === next['aria-posinset'] &&
  cardFlightFields.every(key => prev.flight?.[key] === next.flight?.[key]) &&
  prev.flight?.raw?.border_zone === next.flight?.raw?.border_zone &&
  prev.flight?.raw?.border_proximity_km === next.flight?.raw?.border_proximity_km &&
  prev.flight?.raw?.border_closing_speed === next.flight?.raw?.border_closing_speed &&
  prev.flight?.raw?.registration === next.flight?.raw?.registration;

const FlightCard = memo(({ flight, selected, selectFlight, index, starred, toggleWatchlist, ...accessibilityProps }) => {
  const { isDark } = useTheme();
  const { density = 'cards', ...rowProps } = accessibilityProps;
  if (!flight) return null;
  const typeStyle = TYPE_COLORS[flight.type?.toLowerCase()] ?? TYPE_COLORS.other;

  const rawCall = String(flight.callsign || '').trim();
  const rawReg = String(flight.registration || flight.raw?.registration || '').trim();
  const rawHex = String(flight.hex || flight.id || '').trim().toUpperCase();

  const isInvalid = (str) => !str || str.toUpperCase() === rawHex || str === '----' || str === 'N/A' || str === 'UNKNOWN';

  const typeKey = String(flight.type || '').trim().toLowerCase();
  const modelText = String(flight.aircraft || '').trim();
  const subtitle = (!isPlaceholder(modelText) && normalizeKey(modelText) !== normalizeKey(typeKey))
    ? prettyValue(modelText)
    : (isPlaceholder(flight.type) ? '' : formatType(flight.type));

  const displayTitle = !isInvalid(rawCall)
    ? rawCall
    : (!isInvalid(rawReg)
        ? rawReg
        : rawHex || 'N/A');

  if (density === 'compact') {
    return (
      <div
        onClick={() => selectFlight(flight.id, flight)}
        {...rowProps}
        className={`relative flex items-center gap-2 h-[38px] box-border px-2.5 rounded-lg cursor-pointer transition-colors duration-150 ${
          selected
            ? (isDark ? 'adsb-card-selected' : 'bg-blue-50 border border-blue-400 shadow-sm')
            : (isDark ? 'adsb-card' : 'bg-white border border-slate-200 hover:border-slate-300 hover:bg-slate-50')
        }`}
      >
        <StatusDot status={flight.status} size={8} />
        <span className={`font-mono font-bold text-[12.5px] tracking-wide flex-shrink-0 max-w-[96px] truncate ${isDark ? 'text-white' : 'text-slate-900'}`}>
          {displayTitle}
        </span>
        <span className="flex-1 min-w-0 truncate text-[10.5px] font-mono text-slate-400">{subtitle}</span>
        <span className="flex-shrink-0 text-[10px] font-mono text-slate-400 tabular-nums">
          <span className="text-[8px] font-bold text-slate-500 mr-0.5">ALT</span>{flight.altitude != null ? String(flight.altitude) : '0'}
        </span>
        <span className="flex-shrink-0 text-[10px] font-mono text-slate-400 tabular-nums">
          <span className="text-[8px] font-bold text-slate-500 mr-0.5">SPD</span>{flight.speed != null ? String(flight.speed) : '0'}
        </span>
        <button
          onClick={(e) => {
            e.stopPropagation();
            toggleWatchlist(flight);
          }}
          title={starred ? "Remove from Flights of Interest" : "Add to Flights of Interest"}
          className="p-0.5 rounded hover:bg-amber-400/15 flex items-center justify-center transition-colors cursor-pointer flex-shrink-0"
        >
          <svg width="13" height="13" viewBox="0 0 24 24" fill={starred ? "#fbbf24" : "none"} stroke={starred ? "#fbbf24" : (isDark ? "#64748b" : "#94a3b8")} strokeWidth="2" strokeLinecap="round" strokeLinejoin="round">
            <polygon points="12 2 15.09 8.26 22 9.27 17 14.14 18.18 21.02 12 17.77 5.82 21.02 7 14.14 2 9.27 8.91 8.26 12 2" />
          </svg>
        </button>
      </div>
    );
  }

  return (
    <motion.div
      initial={{ opacity: 0, y: 4 }}
      animate={{ opacity: 1, y: 0 }}
      transition={{ delay: Math.min(index * 0.02, 0.2), duration: 0.15 }}
      onClick={() => selectFlight(flight.id, flight)}
      {...rowProps}
      className={`relative rounded-xl cursor-pointer p-3.5 transition-all duration-150 group ${
        selected
          ? (isDark ? 'adsb-card-selected' : 'bg-blue-50 border border-blue-400 shadow-sm')
          : (isDark ? 'adsb-card' : 'bg-white border border-slate-200 hover:border-slate-300 hover:bg-slate-50')
      }`}
    >
      {/* Selected Indicator Pill */}
      {selected && (
        <motion.div
          layoutId="active-indicator"
          className="absolute left-0 top-2 bottom-2 w-1 rounded-r bg-[#3B82F6] shadow-[0_0_8px_#3B82F6]"
        />
      )}

      {/* Row 1: Status Dot + Title/Badges (Left) & Star + Chevron (Right) */}
      <div className="flex items-center justify-between gap-2">
        <div className="flex items-center gap-2 min-w-0">
          <StatusDot status={flight.status} size={8} />
          <span className={`font-mono font-bold text-[13.5px] tracking-wide truncate ${isDark ? 'text-white' : 'text-slate-900'}`}>
            {displayTitle}
          </span>
          {flight.status === 'anomaly' && (
            <span className="px-1.5 py-0.5 rounded text-[8px] font-mono font-bold bg-red-500 text-white flex-shrink-0 animate-pulse">
              ALERT
            </span>
          )}
          {flight.is_country_predicted && (
            <span className={`text-[7.5px] font-mono font-bold px-1.5 py-0.5 rounded border tracking-tight flex-shrink-0 ${isDark ? 'bg-blue-500/15 border-blue-500/30 text-blue-400' : 'bg-blue-50 border-blue-200 text-blue-600'}`}>
              PRED
            </span>
          )}
        </div>

        <div className="flex items-center gap-1 flex-shrink-0">
          <button
            onClick={(e) => {
              e.stopPropagation();
              toggleWatchlist(flight);
            }}
            title={starred ? "Remove from Flights of Interest" : "Add to Flights of Interest"}
            className="p-1 rounded hover:bg-amber-400/15 flex items-center justify-center transition-colors cursor-pointer"
          >
            <svg width="14" height="14" viewBox="0 0 24 24" fill={starred ? "#fbbf24" : "none"} stroke={starred ? "#fbbf24" : (isDark ? "#64748b" : "#94a3b8")} strokeWidth="2" strokeLinecap="round" strokeLinejoin="round">
              <polygon points="12 2 15.09 8.26 22 9.27 17 14.14 18.18 21.02 12 17.77 5.82 21.02 7 14.14 2 9.27 8.91 8.26 12 2" />
            </svg>
          </button>
          <span className={`transition-transform duration-200 group-hover:translate-x-0.5 ${selected ? 'text-[#3B82F6]' : (isDark ? 'text-slate-500' : 'text-slate-400')}`}>
            <ChevronRight />
          </span>
        </div>
      </div>

      {/* Row 2: Aircraft Model / Type (Left) & Hex ID (Right) */}
      <div className="flex items-center justify-between text-[11px] font-mono mt-1.5 text-slate-400">
        <span className="truncate max-w-[210px]">{subtitle}</span>
        <span className="text-[10px] text-slate-500 tracking-wider uppercase flex-shrink-0">
          {flight.hex ? `HEX: ${flight.hex}` : ''}
        </span>
      </div>

      {/* Row 3: Altitude & Speed Chips (Left) & Classification Badges (Right) */}
      <div className="flex items-center justify-between gap-1.5 mt-3 pt-2.5 border-t border-[#182744]">
        {/* Telemetry Chips */}
        <div className="flex items-center gap-1.5 flex-shrink-0">
          <div className="adsb-chip">
            <span className="text-[8px] font-bold text-slate-500">ALT</span>
            <span>{flight.altitude != null ? String(flight.altitude) : '0'} ft</span>
          </div>

          <div className="adsb-chip">
            <span className="text-[8px] font-bold text-slate-500">SPD</span>
            <span>{flight.speed != null ? String(flight.speed) : '0'} kts</span>
          </div>
        </div>

        {/* Badges */}
        <div className="flex items-center gap-1 flex-shrink-0">
          <span
            className="px-1.5 py-0.5 rounded text-[8.5px] font-mono font-bold uppercase tracking-wider border"
            style={{ backgroundColor: typeStyle.bg, color: typeStyle.text, borderColor: typeStyle.border }}
          >
            {flight.type || 'UNKNOWN'}
          </span>
          {flight.aircraft_subcategory && flight.aircraft_subcategory !== 'Unknown' && (
            <span className="px-1.5 py-0.5 rounded text-[8.5px] font-mono font-medium adsb-subcard text-slate-400">
              {flight.aircraft_subcategory}
            </span>
          )}
        </div>
      </div>

      {/* Row 4 (optional): Border Proximity alert */}
      {flight.raw?.border_zone && flight.raw.border_zone !== 'NONE' && (
        <div className="mt-2 flex items-center justify-between px-2 py-1 rounded border text-[9px] font-mono"
          style={{
            backgroundColor: flight.raw.border_zone === 'BREACH' ? 'rgba(255,0,0,0.12)' : 'rgba(245,158,11,0.08)',
            color: flight.raw.border_zone === 'BREACH' ? '#f87171' : '#fbbf24',
            borderColor: flight.raw.border_zone === 'BREACH' ? 'rgba(239,68,68,0.4)' : 'rgba(245,158,11,0.3)'
          }}>
          <div className="flex items-center gap-1.5 truncate">
            <span className="w-1.5 h-1.5 rounded-full bg-current animate-pulse flex-shrink-0" />
            <span className="font-bold uppercase flex-shrink-0">{String(flight.raw.border_zone)}</span>
            <span className="truncate">{borderDistanceKm(flight.raw.border_proximity_km) != null ? `${Math.round(borderDistanceKm(flight.raw.border_proximity_km))} km` : 'distance unknown'}</span>
          </div>
          <span className="font-bold flex-shrink-0 ml-1">
            {(Number(flight.raw.border_closing_speed) || 0) > 0 ? `▲ ${flight.raw.border_closing_speed}` : `▼ ${Math.abs(Number(flight.raw.border_closing_speed) || 0)}`}
          </span>
        </div>
      )}
    </motion.div>
  );
}, areFlightCardPropsEqual);

export default FlightCard;
