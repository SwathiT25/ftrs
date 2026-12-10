import React, { useState, useEffect, useMemo, useRef } from 'react';
import VirtualizedFlightList from './VirtualizedFlightList';
import { useFlight } from '../../context/FlightContext';
import { api } from '../../lib/api';
import { MIN_DB_DATE, getTodayDateStr } from '../../lib/flightUtils';
import DateInput from '../../../../../components/DateInput'

export default function BorderWatchPanel({ isDark, borderFlights, search, setSearch, countryFilter }) {
  const { selectedId, selectFlight, isWatchlisted, toggleWatchlist } = useFlight();

  const [historicalIncidents, setHistoricalIncidents] = useState([]);
  const [loading, setLoading] = useState(false);
  const [incidentsError, setIncidentsError] = useState(null);
  const incidentsSeq = useRef(0);
  const [selectedPresetDate, setSelectedPresetDate] = useState('');
  const [startDate, setStartDate] = useState('');
  const [endDate, setEndDate] = useState('');
  const [showDatePicker, setShowDatePicker] = useState(false);
  const [dynamicDates, setDynamicDates] = useState([]);

  // Fetch unique dates with real border incidents from database
  useEffect(() => {
    api.border.getDates()
      .then(data => setDynamicDates(Array.isArray(data) ? data : []))
      .catch(() => setDynamicDates([]));
  }, []);

  // Dropdown options populated strictly from database real occurrence dates
  const dropdownOptions = useMemo(() => {
    const opts = [{ label: 'Live Border Incidents', value: '' }];
    dynamicDates.forEach(d => {
      opts.push({ label: `${d} (Perimeter Incursions)`, value: d });
    });
    return opts;
  }, [dynamicDates]);

  useEffect(() => {
    if (selectedPresetDate || startDate || endDate) {
      fetchBorderIncidents();
    } else {
      incidentsSeq.current += 1;
      setHistoricalIncidents([]);
      setIncidentsError(null);
      setLoading(false);
    }
    return () => { incidentsSeq.current += 1; };
  }, [startDate, endDate, selectedPresetDate]);

  const fetchBorderIncidents = async () => {
    const seq = ++incidentsSeq.current;
    setLoading(true);
    setIncidentsError(null);
    try {
      const queryParams = new URLSearchParams();
      if (startDate) queryParams.append('start_date', startDate);
      if (endDate) queryParams.append('end_date', endDate);
      if (selectedPresetDate) queryParams.append('preset_date', selectedPresetDate);

      const data = await api.border.getIncidents(queryParams.toString());
      if (seq !== incidentsSeq.current) return;
      if (!Array.isArray(data)) {
        setHistoricalIncidents([]);
        setIncidentsError('Unexpected response while loading border incidents');
      } else {
        const formatted = data.map((r, index) => {
          const hasPosition = r.lat != null && r.lon != null && Number.isFinite(Number(r.lat)) && Number.isFinite(Number(r.lon));
          const latVal = hasPosition ? Number(r.lat) : null;
          const lonVal = hasPosition ? Number(r.lon) : null;
          return {
            id: String(r.hex || r.registration || `incident-${index}`).toLowerCase(),
            hex: String(r.hex || 'N/A').toLowerCase(),
            callsign: r.callsign || r.registration || r.hex || 'Border Track',
            aircraft: r.aircraft_type || r.aircraft_model || 'Unknown aircraft',
            type: (r.aircraft_type || 'unknown').toLowerCase(),
            category: r.border_zone ? `Zone ${r.border_zone}` : 'Border Watch',
            reg_country: r.nearest_border_country || 'UNKNOWN',
            lat: latVal,
            lon: lonVal,
            latLon: hasPosition ? [latVal, lonVal] : null,
            altitude: r.alt_baro ?? r.alt_geom ?? null,
            speed: r.ground_speed ?? null,
            heading: r.heading ?? null,
            timestamp: r.timestamp || r.updated_at,
            raw: r
          };
        });
        setHistoricalIncidents(formatted);
      }
    } catch (err) {
      if (seq !== incidentsSeq.current) return;
      console.error('Failed to fetch border incidents:', err);
      setHistoricalIncidents([]);
      setIncidentsError(err?.message || 'Failed to load border incidents');
    } finally {
      if (seq === incidentsSeq.current) setLoading(false);
    }
  };

  const isBorderIncident = (f) => {
    if (!f) return false;

    const zoneStr = typeof f.raw?.border_zone === 'string' ? f.raw.border_zone
      : (typeof f.border_zone === 'string' ? f.border_zone
      : (typeof f.category === 'string' ? f.category.replace('Zone ', '') : 'NONE'));
    const zone = zoneStr.toUpperCase().trim();

    const isZoneMatch = ['BREACH', 'INNER', 'MIDDLE', 'ZONE 1', 'ZONE 2'].includes(zone);
    const prox = f.raw?.border_proximity_km ?? f.border_proximity_km;

    if (!isZoneMatch && (prox == null || !Number.isFinite(Number(prox)) || Number(prox) > 300.0)) return false;

    const lat = f.latLon?.[0] ?? f.lat;
    const lon = f.latLon?.[1] ?? f.lon;
    if (lat != null && lon != null) {
      if (lat < 0 || lat > 38 || lon < 60 || lon > 98) return false;
    }

    return true;
  };

  const isFilterActive = Boolean(startDate || endDate || selectedPresetDate);
  const displayList = isFilterActive ? historicalIncidents : borderFlights;

  const filteredList = useMemo(() => {
    const q = (search || '').toLowerCase().trim();
    return displayList.filter(f => {
      if (!isBorderIncident(f)) return false;

      if (selectedPresetDate && f.timestamp) {
        const flightDate = String(f.timestamp).substring(0, 10);
        if (flightDate !== selectedPresetDate) return false;
      }

      if (countryFilter && countryFilter !== 'all') {
        const c = (f.reg_country || f.raw?.nearest_border_country || '').toLowerCase();
        if (!c.includes(countryFilter.toLowerCase())) return false;
      }

      if (!q) return true;
      const cs = (f.callsign || '').toLowerCase();
      const h = (f.hex || '').toLowerCase();
      const reg = (f.raw?.registration || '').toLowerCase();
      const country = (f.reg_country || '').toLowerCase();
      return cs.includes(q) || h.includes(q) || reg.includes(q) || country.includes(q);
    });
  }, [displayList, search, countryFilter, selectedPresetDate]);

  useEffect(() => {
    if (selectedPresetDate && filteredList.length > 0) {
      const firstFlight = filteredList[0];
      handleSelectFlight(firstFlight.id, firstFlight);
    }
  }, [selectedPresetDate, filteredList]);

  const handleSelectFlight = (id, flight) => {
    const targetId = String(id).toLowerCase();
    if (flight) {
      selectFlight(targetId, flight);
    }
  };

  return (
    <div className="flex-1 flex flex-col min-h-0 space-y-3 font-mono">
      {/* ── Border Watch Filter Card ── */}
      <div className="adsb-card p-2.5 space-y-2">
        <div className="flex items-center gap-2">
          {/* Preset Border Incident Dates Dropdown */}
          <div className="relative flex-1">
            <select
              value={selectedPresetDate}
              onChange={(e) => {
                setSelectedPresetDate(e.target.value);
                if (e.target.value) {
                  setStartDate('');
                  setEndDate('');
                }
              }}
              className={`w-full px-3 py-1.5 rounded-lg border text-[11px] font-mono font-bold outline-none focus:border-amber-500/60 cursor-pointer appearance-none pr-7 transition-all ${
                isDark ? 'border-[#182744] bg-[#060B18] text-slate-200' : 'border-slate-300 bg-white text-slate-800'
              }`}
            >
              {dropdownOptions.map(option => (
                <option key={`${option.value}-${option.label}`} value={option.value} className={isDark ? 'bg-[#0A112B] text-white' : 'bg-white text-slate-800'}>
                  {option.label}
                </option>
              ))}
            </select>
            <div className={`absolute right-2.5 top-2 pointer-events-none ${isDark ? 'text-slate-400' : 'text-slate-500'}`}>
              <svg width="10" height="10" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2.5">
                <polyline points="6 9 12 15 18 9" />
              </svg>
            </div>
          </div>

          <button
            onClick={() => setShowDatePicker(!showDatePicker)}
            className={`px-2.5 py-1.5 rounded-lg border text-[10px] font-mono font-bold flex items-center gap-1.5 transition-all cursor-pointer ${
              showDatePicker || startDate || endDate
                ? 'bg-amber-500/15 border-amber-500/50 text-amber-300 shadow-sm'
                : isDark
                  ? 'bg-[#060B18] border-[#182744] text-slate-400 hover:text-slate-200 hover:border-[#1E3154]'
                  : 'bg-white border-slate-300 text-slate-500 hover:text-slate-700 hover:border-slate-400'
            }`}
            title="Custom Border Date Range Filter"
          >
            <span>📅</span>
            <span>DATE</span>
          </button>
        </div>

        {/* Custom Date Range Picker */}
        {showDatePicker && (
          <div className="adsb-subcard p-2.5 space-y-2">
            <div className="flex items-center justify-between text-[9px] font-mono font-bold text-slate-400 uppercase">
              <span className="text-amber-400">CUSTOM DATE RANGE</span>
              {(startDate || endDate) && (
                <button
                  onClick={() => { setStartDate(''); setEndDate(''); }}
                  className="text-amber-400 hover:text-amber-300 underline cursor-pointer"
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
                  style={{ colorScheme: isDark ? 'dark' : 'light' }}
                  className={`w-full px-2 py-1 rounded-lg border text-[10px] font-mono outline-none focus:border-amber-500/50 ${
                    isDark ? 'border-[#182744] bg-[#060914] text-slate-200' : 'border-slate-300 bg-white text-slate-800'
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
                  style={{ colorScheme: isDark ? 'dark' : 'light' }}
                  className={`w-full px-2 py-1 rounded-lg border text-[10px] font-mono outline-none focus:border-amber-500/50 ${
                    isDark ? 'border-[#182744] bg-[#060914] text-slate-200' : 'border-slate-300 bg-white text-slate-800'
                  }`}
                />
              </div>
            </div>
          </div>
        )}
      </div>

      {/* ── Interactive Incident Cards List ── */}
      <div className="flex-1 min-h-0">
        {loading ? (
          <div className="py-12 flex flex-col items-center justify-center space-y-3 text-slate-500">
            <div className="w-6 h-6 rounded-full border-2 border-amber-500 border-t-transparent animate-spin" />
            <span className="text-[10px] font-mono font-bold uppercase tracking-wider text-amber-400/80">Querying Incidents Archive...</span>
          </div>
        ) : isFilterActive && incidentsError ? (
          <div className={`p-3 rounded-lg border text-[10px] font-mono ${isDark ? 'border-red-500/30 bg-red-500/10 text-red-400' : 'border-red-300 bg-red-50 text-red-700'}`}>
            ⚠ {incidentsError}
          </div>
        ) : filteredList.length === 0 ? (
          <div className="adsb-card p-6 flex flex-col items-center justify-center space-y-2 text-center text-slate-400">
            <div className="w-10 h-10 rounded-xl bg-amber-500/10 border border-amber-500/20 flex items-center justify-center text-amber-400 text-lg shadow-sm">
              🛡️
            </div>
            <span className="text-[11px] font-mono font-bold uppercase tracking-wider text-slate-300">
              NO BORDER INCIDENTS FOUND
            </span>
            <span className="text-[9.5px] text-slate-500 max-w-[220px]">
              Try selecting a different date from the dropdown above or check live feed.
            </span>
          </div>
        ) : (
          <VirtualizedFlightList
            items={filteredList}
            selectedId={selectedId}
            selectFlight={selectFlight}
            isWatchlisted={isWatchlisted}
            toggleWatchlist={toggleWatchlist}
            label="Border incident aircraft"
            className="h-full overflow-y-auto pr-0.5 space-y-2 custom-scrollbar"
          />
        )}
      </div>
    </div>
  );
}
