import React, { useState, useEffect, useMemo } from 'react';
import { useFlight } from '../../context/FlightContext';
import { api } from '../../lib/api';
import { MIN_DB_DATE, getTodayDateStr } from '../../lib/flightUtils';
import DateInput from '../../../../../components/DateInput'

export default function VipWatchPanel({ isDark, search, setSearch }) {
  const { flights, selectFlight } = useFlight();
  
  const [vipList, setVipList] = useState([]);
  const [loading, setLoading] = useState(true);
  
  // Selection states
  const [selectedPresetDate, setSelectedPresetDate] = useState('');
  const [startDate, setStartDate] = useState('');
  const [endDate, setEndDate] = useState('');
  const [showDatePicker, setShowDatePicker] = useState(false);

  useEffect(() => {
    fetchVipData();
  }, []);

  const fetchVipData = async () => {
    setLoading(true);
    try {
      const data = await api.vip.getFlights();
      setVipList(Array.isArray(data) ? data : []);
    } catch (err) {
      console.error('Failed to fetch VIP fleet data:', err);
    } finally {
      setLoading(false);
    }
  };

  // Cross-reference VIP registry with live ADSB feed ('flights' from FlightContext)
  const enhancedVipList = useMemo(() => {
    return vipList.map(item => {
      const hexes = new Set();
      if (item.primary_hex && item.primary_hex !== 'N/A') hexes.add(item.primary_hex.toLowerCase());
      if (item.icao24 && item.icao24 !== 'N/A') hexes.add(item.icao24.toLowerCase());
      (item.alternate_hexes || []).forEach(h => {
        if (h && h !== 'N/A') hexes.add(h.toLowerCase());
      });
      const regUpper = (item.registration || '').toUpperCase();

      // Find live telemetry match in active flights
      const liveMatch = flights.find(f => {
        const fHex = (f.hex || f.id || '').toLowerCase();
        const fReg = (f.raw?.registration || f.registration || f.callsign || '').toUpperCase();
        return hexes.has(fHex) || (regUpper && fReg === regUpper);
      });

      if (liveMatch) {
        const latVal = liveMatch.latLon?.[0] ?? liveMatch.lat;
        const lonVal = liveMatch.latLon?.[1] ?? liveMatch.lon;
        if (latVal != null && lonVal != null) {
          return {
            ...item,
            is_online: true,
            status_text: 'ONLINE (LIVE TELEM)',
            telemetry: {
              lat: Number(latVal),
              lon: Number(lonVal),
              callsign: liveMatch.callsign || item.registration,
              alt_baro: liveMatch.altitude || 0,
              ground_speed: liveMatch.speed || 0,
              heading: liveMatch.heading || 0,
              timestamp: liveMatch.timestamp || new Date().toISOString()
            }
          };
        }
      }

      // Check if DB telemetry has valid real coordinates
      const dbTelem = item.telemetry;
      const hasDbCoords = dbTelem && dbTelem.lat != null && dbTelem.lon != null;

      return {
        ...item,
        is_online: item.is_online || false,
        status_text: item.status_text || (hasDbCoords ? 'MONITORED (HISTORICAL PATH)' : 'MONITORED (DATABASE RECORD)'),
        telemetry: hasDbCoords ? {
          ...dbTelem,
          lat: Number(dbTelem.lat),
          lon: Number(dbTelem.lon)
        } : null
      };
    });
  }, [vipList, flights]);

  // Generate dropdown: all VIP aircraft arranged alphabetically
  const dynamicDropdownOptions = useMemo(() => {
    const options = [{ label: `All ${enhancedVipList.length} VIP Aircraft (Entire Fleet)`, value: '' }];

    // Sort all aircraft alphabetically by registration
    const sortedFleet = [...enhancedVipList].sort((a, b) => 
      (a.registration || '').localeCompare(b.registration || '')
    );

    sortedFleet.forEach(item => {
      const live  = item.is_online ? '🟢 ' : '⚫ ';
      const model = item.model ? ` (${item.model})` : '';
      const country = item.country ? ` [${item.country}]` : '';
      options.push({
        label: `${live}${item.registration}${model}${country}`,
        value: item.registration,
        item
      });
    });

    return options;
  }, [enhancedVipList]);

  // Filter VIP fleet based on search, selected registration dropdown, and custom date range
  const filteredFleet = useMemo(() => {
    const q = (search || '').toLowerCase().trim();

    return enhancedVipList.filter(item => {
      // 1. Keyword search match
      const matchSearch = !q || [
        item.registration,
        item.model,
        item.primary_hex,
        item.icao24,
        item.operator,
        item.category,
        item.country,
        ...(item.alternate_hexes || [])
      ].some(val => val && val.toLowerCase().includes(q));

      if (!matchSearch) return false;

      // 2. Individual aircraft dropdown filter (by registration)
      if (selectedPresetDate && !selectedPresetDate.startsWith('__hdr_') && item.registration !== selectedPresetDate) {
        return false;
      }

      // 3. Custom date range match
      if (startDate && item.last_seen_date && item.last_seen_date < startDate) return false;
      if (endDate && item.last_seen_date && item.last_seen_date > endDate) return false;

      return true;
    });
  }, [enhancedVipList, search, selectedPresetDate, startDate, endDate]);

  // Auto-select VIP flight when a specific aircraft is chosen from dropdown
  useEffect(() => {
    if (selectedPresetDate && !selectedPresetDate.startsWith('__hdr_') && filteredFleet.length > 0) {
      const targetItem = filteredFleet[0];
      handleSelectVip(targetItem);
    }
  }, [selectedPresetDate]);

  const handleSelectVip = (item) => {
    const targetHex = item.primary_hex !== 'N/A' ? item.primary_hex : (item.alternate_hexes?.[0] || item.registration);
    const hexLower = String(targetHex).toLowerCase();
    const telem = item.telemetry;
    const hasCoords = telem && telem.lat != null && telem.lon != null;

    if (hasCoords) {
      const latVal = Number(telem.lat);
      const lonVal = Number(telem.lon);

      const flightObj = {
        id: hexLower,
        hex: hexLower,
        callsign: telem.callsign || item.registration,
        registration: item.registration,
        aircraft: item.model || 'VIP Aircraft',
        type: (item.model || 'military').toLowerCase(),
        category: 'VIP',
        reg_country: item.country || (item.operator?.toLowerCase().includes('pakistan') ? 'Pakistan' : 'China'),
        lat: latVal,
        lon: lonVal,
        latLon: [latVal, lonVal],
        altitude: telem.alt_baro || telem.alt_geom || 5000,
        speed: telem.ground_speed || 0,
        heading: telem.heading || 0,
        raw: {
          ...telem,
          registered_owner: item.operator,
          aircraft_category: 'VIP',
          is_foreign_military: true
        }
      };

      selectFlight(hexLower, flightObj);
    } else {
      // Select metadata only without adding fake map coordinates
      selectFlight(hexLower, {
        id: hexLower,
        hex: hexLower,
        callsign: item.registration,
        registration: item.registration,
        aircraft: item.model || 'VIP Aircraft',
        type: (item.model || 'military').toLowerCase(),
        category: 'VIP',
        reg_country: item.country || (item.operator?.toLowerCase().includes('pakistan') ? 'Pakistan' : 'China'),
        lat: null,
        lon: null,
        latLon: null,
        altitude: 0,
        speed: 0,
        heading: 0,
        squawk: '----',
        lastSeen: item.last_seen_date || 'N/A',
        status: 'NORMAL',
        color: '#f59e0b',
        raw: {
          registered_owner: item.operator,
          aircraft_category: 'VIP',
          is_foreign_military: true
        }
      });
    }
  };

  return (
    <div className="flex-1 flex flex-col min-h-0 space-y-3">
      {/* ── Dropdown Controls & Filters ── */}
      <div className="space-y-2">
        <div className="flex items-center gap-2">
          <select
            value={selectedPresetDate}
            onChange={(e) => {
              setSelectedPresetDate(e.target.value);
              if (e.target.value) {
                setStartDate('');
                setEndDate('');
              }
            }}
            className={`flex-1 px-3 py-1.5 rounded-xl border text-[10px] font-display font-bold transition-all ${
              isDark 
                ? 'bg-[#0a0a0a] border-slate-800 text-slate-200 focus:border-amber-500/50' 
                : 'bg-white border-slate-200 text-slate-800 focus:border-amber-400'
            }`}
          >
            {dynamicDropdownOptions.map(option => (
              <option key={option.value || 'all'} value={option.value} disabled={option.disabled}>
                {option.label}
              </option>
            ))}
          </select>

          <button
            onClick={() => setShowDatePicker(!showDatePicker)}
            className={`px-2.5 py-1.5 rounded-xl border text-[10px] font-display font-bold flex items-center gap-1 transition-all ${
              showDatePicker || startDate || endDate
                ? (isDark ? 'bg-amber-500/10 border-amber-500/40 text-amber-400' : 'bg-amber-50 border-amber-300 text-amber-600')
                : (isDark ? 'bg-[#0a0a0a] border-slate-800 text-slate-400 hover:text-slate-200' : 'bg-white border-slate-200 text-slate-500 hover:text-slate-800')
            }`}
            title="Custom Date Range Filter"
          >
            <span>📅</span>
            <span>Date</span>
          </button>
        </div>

        {/* Custom Date Range Picker */}
        {showDatePicker && (
          <div className={`p-3 rounded-xl border space-y-2 animate-fadeIn ${isDark ? 'bg-[#0e0e0e] border-slate-800' : 'bg-slate-50 border-slate-200'}`}>
            <div className="flex items-center justify-between text-[9px] font-display font-bold text-slate-400 uppercase">
              <span>Filter VIP Flight Date Range</span>
              {(startDate || endDate) && (
                <button
                  onClick={() => { setStartDate(''); setEndDate(''); }}
                  className="text-amber-500 hover:underline"
                >
                  Clear
                </button>
              )}
            </div>
            <div className="grid grid-cols-2 gap-2 text-[10px]">
              <div>
                <label className="block text-[8px] text-slate-500 uppercase font-bold mb-1">From</label>
                <DateInput
                  type="date"
                  min={MIN_DB_DATE}
                  max={getTodayDateStr()}
                  value={startDate}
                  onChange={e => { setStartDate(e.target.value); setSelectedPresetDate(''); }}
                  className={`w-full px-2 py-1 rounded-lg border text-[10px] font-mono ${
                    isDark ? 'bg-[#181818] border-slate-700 text-slate-200' : 'bg-white border-slate-200 text-slate-800'
                  }`}
                />
              </div>
              <div>
                <label className="block text-[8px] text-slate-500 uppercase font-bold mb-1">To</label>
                <DateInput
                  type="date"
                  min={MIN_DB_DATE}
                  max={getTodayDateStr()}
                  value={endDate}
                  onChange={e => { setEndDate(e.target.value); setSelectedPresetDate(''); }}
                  className={`w-full px-2 py-1 rounded-lg border text-[10px] font-mono ${
                    isDark ? 'bg-[#181818] border-slate-700 text-slate-200' : 'bg-white border-slate-200 text-slate-800'
                  }`}
                />
              </div>
            </div>
          </div>
        )}
      </div>

      {/* ── Fleet List / Interactive Cards ── */}
      <div className="flex-1 overflow-y-auto pr-1 space-y-2.5 custom-scrollbar">
        {loading ? (
          <div className="py-12 flex flex-col items-center justify-center space-y-3 text-slate-500">
            <div className="w-6 h-6 rounded-full border-2 border-amber-500 border-t-transparent animate-spin" />
            <span className="text-[10px] font-display font-bold uppercase tracking-wider">Querying Database VIP Fleet...</span>
          </div>
        ) : filteredFleet.length === 0 ? (
          <div className="py-12 text-center space-y-2">
            <div className="text-2xl">👑</div>
            <div className="text-[11px] font-display font-bold text-slate-400 uppercase tracking-wider">No VIP Aircraft Match Criteria</div>
            <div className="text-[9px] text-slate-500">Try selecting a different date option from the dropdown above.</div>
          </div>
        ) : (
          filteredFleet.map(item => {
            const hasCoords = item.telemetry && item.telemetry.lat != null && item.telemetry.lon != null;

            return (
              <div
                key={item.registration}
                onClick={() => handleSelectVip(item)}
                className={`p-3.5 rounded-2xl border transition-all duration-200 cursor-pointer relative group ${
                  item.is_online
                    ? (isDark ? 'bg-amber-950/20 border-amber-500/50 shadow-amber-900/10 hover:border-amber-400' : 'bg-amber-50 border-amber-300 hover:border-amber-400')
                    : (isDark ? 'bg-[#0a0a0a] border-slate-800/80 hover:border-slate-700' : 'bg-white border-slate-200 hover:border-slate-300')
                }`}
              >
                {/* Header: Reg + Status Badge */}
                <div className="flex items-center justify-between mb-2">
                  <div className="flex items-center gap-2">
                    <span className="text-sm">{(item.country || '').toLowerCase().includes('pakistan') ? '🇵🇰' : '🇨🇳'}</span>
                    <span className="text-[13px] font-display font-extrabold text-white tracking-wide">
                      {item.registration}
                    </span>
                    <span className={`px-2 py-0.5 rounded-full text-[8px] font-display font-black uppercase tracking-wider ${
                      item.is_online
                        ? 'bg-green-500/20 text-green-400 border border-green-500/40 animate-pulse'
                        : item.icao24 === 'N/A'
                          ? 'bg-blue-500/10 text-blue-400 border border-blue-500/30'
                          : 'bg-amber-500/10 text-amber-400 border border-amber-500/30'
                    }`}>
                      {item.status_text}
                    </span>
                  </div>

                  {/* Track On Map Button (Enabled only if real coordinates exist) */}
                  <button
                    disabled={!hasCoords}
                    onClick={(e) => {
                      e.stopPropagation();
                      if (hasCoords) handleSelectVip(item);
                    }}
                    className={`px-2.5 py-1 rounded-lg text-[9px] font-display font-bold flex items-center gap-1 transition-all ${
                      hasCoords
                        ? (item.is_online
                            ? 'bg-green-600 hover:bg-green-500 text-white shadow-md shadow-green-900/30'
                            : 'bg-blue-600 hover:bg-blue-500 text-white shadow-md shadow-blue-900/30')
                        : 'bg-slate-800/60 text-slate-500 border border-slate-700/40 cursor-not-allowed'
                    }`}
                    title={hasCoords ? "Track flight position on map" : "No active live coordinates available. Will track on map when live signal is received."}
                  >
                    <span>{hasCoords ? '🎯' : '📡'}</span>
                    <span>{hasCoords ? 'Track On Map' : 'No Live Coords'}</span>
                  </button>
                </div>

                {/* Details Grid */}
                <div className="grid grid-cols-2 gap-y-1 text-[10px] font-mono text-slate-400">
                  <div>
                    <span className="text-[8px] text-slate-500 uppercase font-display block">Aircraft Type</span>
                    <span className="font-bold text-slate-200">{item.model}</span>
                  </div>
                  <div>
                    <span className="text-[8px] text-slate-500 uppercase font-display block">Operator</span>
                    <span className="font-bold text-amber-400">{item.operator}</span>
                  </div>
                  <div>
                    <span className="text-[8px] text-slate-500 uppercase font-display block">Primary Hex</span>
                    <span className="font-bold text-slate-300">{item.primary_hex}</span>
                  </div>
                  <div>
                    <span className="text-[8px] text-slate-500 uppercase font-display block">Last Seen DB Date</span>
                    <span className="font-bold text-slate-300">{item.last_seen_date || 'N/A'}</span>
                  </div>
                </div>

                {/* Telemetry Indicator */}
                {hasCoords ? (
                  <div className="mt-2 pt-2 border-t border-slate-800/60 flex items-center justify-between text-[9px] font-mono text-slate-400">
                    <span className="text-slate-500">DB Track Position:</span>
                    <span className="text-green-400 font-bold">
                      {item.telemetry.lat.toFixed(4)}, {item.telemetry.lon.toFixed(4)}
                    </span>
                  </div>
                ) : (
                  <div className="mt-2 pt-2 border-t border-slate-800/60 flex items-center justify-between text-[8px] font-mono text-slate-600">
                    <span>Awaiting Transponder Signal</span>
                    <span>Sweep Active</span>
                  </div>
                )}

                {/* Alternate Hexes if present */}
                {item.alternate_hexes && item.alternate_hexes.length > 0 && (
                  <div className="mt-1 flex items-center justify-between text-[8px] font-mono text-slate-500">
                    <span>Alt Hexes:</span>
                    <span className="text-slate-400 font-bold">{item.alternate_hexes.join(', ')}</span>
                  </div>
                )}
              </div>
            );
          })
        )}
      </div>
    </div>
  );
}
