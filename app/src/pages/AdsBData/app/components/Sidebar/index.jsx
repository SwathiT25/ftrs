import { useState, useMemo, useRef, useEffect } from 'react';
import VirtualizedFlightList from './VirtualizedFlightList';
import { useFlight } from '../../context/FlightContext';
import { useTheme } from '../../context/ThemeContext';
import { api } from '../../lib/api';
import { mapRowToFlight, MIN_DB_DATE, getTodayDateStr } from '../../lib/flightUtils';
import SidebarCaseStudyView from './SidebarCaseStudyView';
import VipWatchPanel from './VipWatchPanel';
import BorderWatchPanel from './BorderWatchPanel';
import AreaSearchPanel from './AreaSearchPanel';
import DateInput from '../../../../../components/DateInput'

const FILTER_TABS = ['all', 'military', 'uav', 'other'];

// ISO-2 → full country name (covers all codes seen in the DB)
const ISO2_NAMES = {
  AE: 'United Arab Emirates', AF: 'Afghanistan', AL: 'Albania',
  AM: 'Armenia',    AO: 'Angola',      AR: 'Argentina',
  AT: 'Austria',    AU: 'Australia',   AZ: 'Azerbaijan',
  BA: 'Bosnia',     BD: 'Bangladesh',  BE: 'Belgium',
  BG: 'Bulgaria',   BH: 'Bahrain',     BR: 'Brazil',
  BY: 'Belarus',    CA: 'Canada',      CH: 'Switzerland',
  CN: 'China',      CY: 'Cyprus',      CZ: 'Czech Republic',
  DE: 'Germany',    DZ: 'Algeria',     EG: 'Egypt',
  ES: 'Spain',      ET: 'Ethiopia',    FI: 'Finland',
  FR: 'France',     GB: 'United Kingdom', GE: 'Georgia',
  GI: 'Gibraltar',  GR: 'Greece',      HR: 'Croatia',
  HU: 'Hungary',    ID: 'Indonesia',   IL: 'Israel',
  IN: 'India',      IQ: 'Iraq',        IR: 'Iran',
  IT: 'Italy',      JO: 'Jordan',      JP: 'Japan',
  KE: 'Kenya',      KG: 'Kyrgyzstan',  KW: 'Kuwait',
  KZ: 'Kazakhstan', LB: 'Lebanon',     LY: 'Libya',
  MA: 'Morocco',    MD: 'Moldova',     MR: 'Mauritania',
  MT: 'Malta',      MV: 'Maldives',    MX: 'Mexico',
  MY: 'Malaysia',   NG: 'Nigeria',     NL: 'Netherlands',
  NO: 'Norway',     NP: 'Nepal',       OM: 'Oman',
  PK: 'Pakistan',   PL: 'Poland',      PT: 'Portugal',
  QA: 'Qatar',      RO: 'Romania',     RU: 'Russia',
  SA: 'Saudi Arabia', SE: 'Sweden',    SG: 'Singapore',
  SI: 'Slovenia',   SK: 'Slovakia',    SO: 'Somalia',
  SY: 'Syria',      TH: 'Thailand',    TN: 'Tunisia',
  TR: 'Turkey',     TW: 'Taiwan',      TZ: 'Tanzania',
  UA: 'Ukraine',    US: 'United States', UZ: 'Uzbekistan',
  VN: 'Vietnam',    YE: 'Yemen',       ZA: 'South Africa',
};

/** Normalise any country value (ISO-2 code or already a full name) to a display name. */
function countryName(raw) {
  if (!raw) return null;
  const trimmed = raw.trim();
  if (/^[A-Z]{2}$/.test(trimmed)) return ISO2_NAMES[trimmed] || trimmed;
  return trimmed;
}

function SearchIcon() {
  return (
    <svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2.5" strokeLinecap="round" strokeLinejoin="round">
      <circle cx="11" cy="11" r="8" /><line x1="21" y1="21" x2="16.65" y2="16.65" />
    </svg>
  );
}

function GlobeIcon() {
  return (
    <svg width="12" height="12" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round">
      <circle cx="12" cy="12" r="10" />
      <line x1="2" y1="12" x2="22" y2="12" />
      <path d="M12 2a15.3 15.3 0 0 1 4 10 15.3 15.3 0 0 1-4 10 15.3 15.3 0 0 1-4-10 15.3 15.3 0 0 1 4-10z" />
    </svg>
  );
}

/** Return a normalised full-name country string for a flight. */
function getFlightCountry(flight) {
  const raw =
    flight.reg_country ||
    flight.raw?.reg_country ||
    flight.raw?.origin_country_code ||
    null;
  return countryName(raw);
}

const DENSITY_KEY = 'adsb_list_density';

function readDensity() {
  try {
    return localStorage.getItem(DENSITY_KEY) === 'compact' ? 'compact' : 'cards';
  } catch {
    return 'cards';
  }
}

function DensityToggle({ density, onChange, isDark }) {
  const btn = (value, title, icon) => (
    <button
      type="button"
      onClick={() => onChange(value)}
      aria-pressed={density === value}
      title={title}
      aria-label={title}
      className={`p-1 rounded transition-colors cursor-pointer ${
        density === value
          ? (isDark ? 'bg-[#3B82F6]/25 text-sky-300' : 'bg-sky-100 text-sky-700')
          : (isDark ? 'text-slate-500 hover:text-slate-300' : 'text-slate-400 hover:text-slate-600')
      }`}
    >
      <svg width="13" height="13" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round">
        {icon}
      </svg>
    </button>
  );
  return (
    <div role="group" aria-label="List density" className="flex items-center gap-0.5">
      {btn('cards', 'Cards', <><rect x="3" y="4" width="18" height="7" rx="1.5" /><rect x="3" y="13" width="18" height="7" rx="1.5" /></>)}
      {btn('compact', 'Rows', <><line x1="4" y1="6" x2="20" y2="6" /><line x1="4" y1="12" x2="20" y2="12" /><line x1="4" y1="18" x2="20" y2="18" /></>)}
    </div>
  );
}

export default function Sidebar({ onClose }) {
  const { isDark } = useTheme();
  const { flights, visibleFlights, selectedId, selectFlight, isWatchlisted, toggleWatchlist, classificationFilter, setClassificationFilter, bounds, isLive, loading, error, setViewTime, viewDate, selectedCategories, toggleCategory, categoryCounts, sidebarMode, setSidebarMode, setSearchQuery, setHistorySearchResults, areaSearchResults } = useFlight();

  // Live filter states
  const [search,        setSearch]        = useState('');
  const [countryFilter, setCountryFilter] = useState('');   // '' = all countries
  const [dropdownOpen,  setDropdownOpen]  = useState(false);
  const [countrySearch, setCountrySearch] = useState('');
  const dropdownRef = useRef(null);
  const [listDensity, setListDensity] = useState(readDensity);
  const changeDensity = (value) => {
    setListDensity(value);
    try { localStorage.setItem(DENSITY_KEY, value); } catch { /* storage unavailable */ }
  };

  // History search states
  const [historySearch, setHistorySearch] = useState('');
  const [historyStartDate, setHistoryStartDate] = useState('');
  const [historyEndDate, setHistoryEndDate] = useState('');
  const [historyRaw,    setHistoryRaw]    = useState([]);
  const [loadingHistory, setLoadingHistory] = useState(false);
  const [historyError, setHistoryError] = useState('');
  // Only the newest search may update the list: responses arrive out of order (a slow "GRDN1"
  // could land after "GRDN2" and overwrite it), and an older one finishing must not end the spinner.
  const historySearchSeq = useRef(0);

  // Sync active search query to FlightContext for map marker filtering
  useEffect(() => {
    const q = (sidebarMode === 'history' ? historySearch : search).trim();
    setSearchQuery(q);
  }, [search, historySearch, sidebarMode, setSearchQuery]);

  // Auto-search (with debounce) for historical aircraft matching query and date range
  useEffect(() => {
    // Bump first so leaving history mode invalidates any in-flight search.
    const seq = ++historySearchSeq.current;
    if (sidebarMode !== 'history') { setLoadingHistory(false); return; }
    const q = historySearch.trim();
    // The archive search is indexed by 3-character trigrams; shorter text is not sent.
    if (q.length > 0 && q.length < 3) {
      setLoadingHistory(false);
      setHistoryRaw([]);
      setHistoryError('Type at least 3 characters to search the archive');
      return;
    }
    const delay = setTimeout(() => {
      setLoadingHistory(true);
      setHistoryError('');
      api.flights.searchHistory(q, historyStartDate, historyEndDate)
        .then(res => {
          if (seq !== historySearchSeq.current) return;
          setHistoryRaw(Array.isArray(res) ? res : []);
        })
        .catch(err => {
          if (seq !== historySearchSeq.current) return;
          console.error('[Sidebar history search]', err);
          setHistoryRaw([]);
          setHistorySearchResults([]);
          setHistoryError(err?.message || 'Archive search failed');
        })
        .finally(() => {
          if (seq === historySearchSeq.current) setLoadingHistory(false);
        });
    }, 350);
    return () => clearTimeout(delay);
  }, [historySearch, historyStartDate, historyEndDate, sidebarMode, setHistorySearchResults]);

  // Map database rows to UI flight objects for historical search results
  const historyFlights = useMemo(() => {
    return historyRaw.map(row => mapRowToFlight(row, bounds));
  }, [historyRaw, bounds]);

  useEffect(() => {
    setHistorySearchResults(historyFlights);
  }, [historyFlights, setHistorySearchResults]);

  // Filter historical flights currently loaded from context for selected date and time
  const activeHistoryFiltered = useMemo(() => {
    const q = historySearch.toLowerCase().trim();
    if (isLive) return [];
    return flights.filter(f => {
      if (!f || !q) return true;
      const country  = String(getFlightCountry(f) || '').toLowerCase();
      const reg      = String(f.registration || f.raw?.registration || '').toLowerCase();
      const hex      = String(f.hex || f.id || '').toLowerCase();
      const acType   = String(f.raw?.aircraft_type || '').toLowerCase();
      const icaoType = String(f.raw?.icao_type_code || '').toLowerCase();
      const call     = String(f.callsign || f.raw?.callsign || '').toLowerCase();
      const ac       = String(f.aircraft || f.raw?.aircraft || '').toLowerCase();
      const model    = String(f.aircraft_model || f.raw?.aircraft_model || '').toLowerCase();
      const mfr      = String(f.manufacturer || f.raw?.manufacturer || '').toLowerCase();
      return (
        call.includes(q) ||
        ac.includes(q) ||
        hex.includes(q) ||
        reg.includes(q) ||
        country.includes(q) ||
        acType.includes(q) ||
        icaoType.includes(q) ||
        model.includes(q) ||
        mfr.includes(q)
      );
    });
  }, [flights, historySearch, isLive]);

  // Close dropdown when clicking outside
  useEffect(() => {
    function handle(e) {
      if (dropdownRef.current && !dropdownRef.current.contains(e.target))
        setDropdownOpen(false);
    }
    document.addEventListener('mousedown', handle);
    return () => document.removeEventListener('mousedown', handle);
  }, []);

  // Build sorted unique country list from current flights
  const countries = useMemo(() => {
    const set = new Set();
    for (const f of flights) {
      const c = getFlightCountry(f);
      if (c) set.add(c);
    }
    return [...set].sort();
  }, [flights]);

  // Build the list of border incidents (MIDDLE, INNER, BREACH, Military, Border Proximity) excluding Indian domestic civilian aircraft
  const borderFlights = useMemo(() => {
    const list = flights.filter(f => {
      const catStr = typeof f.category === 'string' ? f.category : '';
      const rawCatStr = typeof f.raw?.category === 'string' ? f.raw.category : '';
      const rawZone = (
        (typeof f.raw?.border_zone === 'string' ? f.raw.border_zone : '') ||
        (typeof f.border_zone === 'string' ? f.border_zone : '') ||
        catStr.replace('Zone ', '') ||
        rawCatStr.replace('Zone ', '') ||
        'UNKNOWN'
      ).toUpperCase().trim();
      const isZoneMatch = ['BREACH', 'INNER', 'MIDDLE', 'ZONE 1', 'ZONE 2'].includes(rawZone);
      const prox = f.raw?.border_proximity_km ?? f.border_proximity_km;

      // Coordinate boundary check for Indian border perimeter region (lat 0..38, lon 60..98)
      const lat = f.latLon?.[0] ?? f.lat;
      const lon = f.latLon?.[1] ?? f.lon;
      if (lat != null && lon != null) {
        if (lat < 0 || lat > 38 || lon < 60 || lon > 98) return false;
      }

      // Must be inside an active border zone OR within 300 km of the Indian border
      return isZoneMatch || (prox != null && Number.isFinite(Number(prox)) && Number(prox) <= 300.0);
    });
    
    const zoneWeight = { BREACH: 3, INNER: 2, MIDDLE: 1, NONE: 0 };
    return list.sort((a, b) => {
      const zA = (a.raw?.border_zone || a.border_zone || 'NONE').toUpperCase();
      const zB = (b.raw?.border_zone || b.border_zone || 'NONE').toUpperCase();
      const wA = zoneWeight[zA] || (a.type === 'military' ? 2 : 1);
      const wB = zoneWeight[zB] || (b.type === 'military' ? 2 : 1);
      if (wA !== wB) return wB - wA;
      
      const cA = a.raw?.border_closing_speed || 0.0;
      const cB = b.raw?.border_closing_speed || 0.0;
      return cB - cA;
    });
  }, [flights]);

  const filtered = useMemo(() => {
    // Stable order so the list does not reshuffle on every poll: alerts, watchlisted, callsign A-Z, hex.
    const isAlert = (f) => {
      const st = String(f.status || '').toLowerCase();
      const sq = String(f.squawk ?? f.raw?.squawk ?? '');
      return st === 'anomaly' || st === 'critical' || !!f.raw?.has_anomaly || sq === '7500' || sq === '7600' || sq === '7700';
    };
    const rank = (f) => (isAlert(f) ? 0 : isWatchlisted(f.hex || f.id) ? 1 : 2);
    const cs = (f) => String(f.callsign || f.raw?.callsign || '').trim().toLowerCase();
    return (visibleFlights || []).filter(Boolean).sort((a, b) => {
      const r = rank(a) - rank(b);
      if (r) return r;
      const ca = cs(a), cb = cs(b);
      if (ca !== cb) return !ca ? 1 : !cb ? -1 : ca < cb ? -1 : 1;
      const ha = String(a.hex || a.id || '').toLowerCase(), hb = String(b.hex || b.id || '').toLowerCase();
      return ha < hb ? -1 : ha > hb ? 1 : 0;
    });
  }, [visibleFlights, isWatchlisted]);

  const displayHistoryFlights = useMemo(() => {
    if (areaSearchResults && areaSearchResults.length > 0) {
      return filtered;
    }
    return historyFlights;
  }, [areaSearchResults, filtered, historyFlights]);

  return (
    <div className={`w-[400px] h-full flex-shrink-0 flex flex-col z-10 transition-all duration-300 border-r ${
      isDark ? 'bg-[#050814] border-[#1A2C4D] shadow-2xl' : 'bg-slate-50 border-slate-200'
    }`}>

      {/* ── Mode Switcher Tabs & Minimize Button ── */}
      <div className="p-3 border-b border-[#1A2C4D]">
        <div className="flex items-center gap-2">
          <div className={`flex-1 grid grid-cols-3 p-1.5 rounded-xl gap-1.5 border ${isDark ? 'bg-[#060B18] border-[#182744]' : 'bg-slate-200/60 border-slate-300/60'}`}>
            <button
              onClick={() => setSidebarMode('live')}
              className={`h-9 px-1 text-[10px] font-mono font-bold tracking-wider rounded-lg transition-all uppercase flex items-center justify-center gap-1.5 whitespace-nowrap overflow-hidden cursor-pointer ${
                sidebarMode === 'live'
                  ? 'bg-emerald-500/15 text-emerald-400 border border-emerald-500/50 shadow-[0_0_10px_rgba(16,185,129,0.2)]'
                  : 'text-slate-400 hover:text-slate-200 hover:bg-white/5 border border-transparent'
              }`}
            >
              <span className="w-1.5 h-1.5 rounded-full bg-emerald-400 animate-pulse flex-shrink-0" />
              <span className="truncate">LIVE</span>
            </button>
            <button
              onClick={() => setSidebarMode('history')}
              className={`h-9 px-1 text-[10px] font-mono font-bold tracking-wider rounded-lg transition-all uppercase flex items-center justify-center gap-1.5 whitespace-nowrap overflow-hidden cursor-pointer ${
                sidebarMode === 'history'
                  ? 'bg-sky-500/15 text-sky-400 border border-sky-500/50 shadow-[0_0_10px_rgba(14,165,233,0.2)]'
                  : 'text-slate-400 hover:text-slate-200 hover:bg-white/5 border border-transparent'
              }`}
            >
              <svg width="11" height="11" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2.5" className="flex-shrink-0">
                <circle cx="12" cy="12" r="10" />
                <polyline points="12 6 12 12 16 14" />
              </svg>
              <span className="truncate">HIST</span>
            </button>
            <button
              onClick={() => setSidebarMode('incidents')}
              className={`h-9 px-1 text-[10px] font-mono font-bold tracking-wider rounded-lg transition-all uppercase flex items-center justify-center gap-1.5 whitespace-nowrap overflow-hidden cursor-pointer ${
                sidebarMode === 'incidents'
                  ? 'bg-purple-500/15 text-purple-400 border border-purple-500/50 shadow-[0_0_10px_rgba(168,85,247,0.2)]'
                  : 'text-slate-400 hover:text-slate-200 hover:bg-white/5 border border-transparent'
              }`}
            >
              <span className="flex-shrink-0 text-[10px]">🎯</span>
              <span className="truncate">CASES</span>
            </button>
          </div>

          {/* Minimize button (<<) matching Image 2 */}
          {onClose && (
            <button
              onClick={onClose}
              className={`w-10 h-10 rounded-xl border flex items-center justify-center transition-all cursor-pointer shadow-lg hover:scale-105 active:scale-95 flex-shrink-0 ${
                isDark
                  ? 'bg-[#0A112B] border-[#1E3A8A] hover:border-[#3B82F6] text-[#3B82F6] hover:text-white'
                  : 'bg-white border-slate-300 hover:border-sky-400 text-sky-600 hover:text-sky-700'
              }`}
              title="Minimize Filter Options"
            >
              <svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2.5" strokeLinecap="round" strokeLinejoin="round">
                <polyline points="11 17 6 12 11 7" />
                <polyline points="18 17 13 12 18 7" />
              </svg>
            </button>
          )}
        </div>
      </div>

      {/* ── Header / Controls ── */}
      <div className="px-3.5 pt-3.5 pb-1.5 space-y-2.5">
        <div className="flex items-center justify-between">
          <div className="text-[11.5px] font-mono font-bold tracking-wider text-slate-300">
            {sidebarMode === 'live' ? 'TRACKED FLIGHTS' : sidebarMode === 'incidents' ? 'REAL-WORLD CASE STUDIES' : 'ARCHIVED AIRCRAFT'}
          </div>
          {sidebarMode !== 'incidents' && (
            <div className="flex items-center gap-2">
              {(sidebarMode === 'live' || sidebarMode === 'history') && (
                <DensityToggle density={listDensity} onChange={changeDensity} isDark={isDark} />
              )}
              <div className="adsb-chip">
                <span className="text-[10px] font-mono font-bold text-slate-200">
                  {sidebarMode === 'live' 
                    ? filtered.length 
                    : displayHistoryFlights.length}
                </span>
              </div>
            </div>
          )}
        </div>

        {/* Search Box (for LIVE, HISTORY) */}
        {sidebarMode !== 'incidents' && (
          <div className={`flex items-center gap-2.5 px-3.5 py-2.5 rounded-xl border transition-all ${
            isDark
              ? 'border-[#1A2D4E] bg-[#070D1E] focus-within:border-[#3B82F6]/60 focus-within:shadow-[0_0_10px_rgba(59,130,246,0.15)]'
              : 'border-slate-300 bg-white focus-within:border-sky-400 focus-within:shadow-[0_0_10px_rgba(14,165,233,0.15)]'
          }`}>
            <span className={isDark ? 'text-slate-400' : 'text-slate-500'}><SearchIcon /></span>
            <input
              value={sidebarMode === 'live' ? search : historySearch}
              onChange={e => sidebarMode === 'live' ? setSearch(e.target.value) : setHistorySearch(e.target.value)}
              onKeyDown={e => { if (e.key === 'Enter') e.preventDefault(); }}
              placeholder={sidebarMode === 'live' ? "Callsign, hex, reg, country…" : "Enter hex, callsign, reg prefix…"}
              className={`bg-transparent text-[11.5px] outline-none w-full font-mono ${
                isDark ? 'placeholder:text-slate-600 text-slate-100' : 'placeholder:text-slate-400 text-slate-800'
              }`}
            />
            {((sidebarMode === 'live' && search) || (sidebarMode === 'history' && historySearch)) && (
              <button onClick={() => sidebarMode === 'live' ? setSearch('') : setHistorySearch('')}
                className={`text-[11px] flex-shrink-0 cursor-pointer ${isDark ? 'text-slate-400 hover:text-slate-200' : 'text-slate-500 hover:text-slate-700'}`}>✕</button>
            )}
          </div>
        )}
        {(sidebarMode === 'live' || sidebarMode === 'history') && (
          <AreaSearchPanel
            historyStartDate={historyStartDate}
            setHistoryStartDate={setHistoryStartDate}
            historyEndDate={historyEndDate}
            setHistoryEndDate={setHistoryEndDate}
          />
        )}
      </div>

      {/* ── History-only date controls ── */}
      {sidebarMode === 'history' && (
        <div className="px-3 pb-2 pt-1">
          <div className="adsb-card p-3 space-y-2">
            <div className="grid grid-cols-2 gap-2 w-full">
              <div className="flex flex-col gap-1">
                <span className="text-[9px] font-mono font-bold text-sky-400 tracking-wider uppercase">START DATE</span>
                <DateInput
                  type="date"
                  min={MIN_DB_DATE}
                  max={getTodayDateStr()}
                  value={historyStartDate}
                  onChange={(e) => {
                    const val = e.target.value;
                    setHistoryStartDate(val);
                    if (val) {
                      const [y, m, d] = val.split('-').map(Number);
                      setViewTime(new Date(Date.UTC(y, m - 1, d)), 720);
                    }
                  }}
                  style={{ colorScheme: isDark ? 'dark' : 'light' }}
                  className={`w-full px-2.5 py-1.5 rounded-lg text-[11px] font-mono border outline-none focus:border-sky-500/50 cursor-pointer transition-all ${
                    isDark ? 'border-[#182744] bg-[#060B18] text-slate-200' : 'border-slate-300 bg-white text-slate-800'
                  }`}
                />
              </div>
              <div className="flex flex-col gap-1">
                <span className="text-[9px] font-mono font-bold text-sky-400 tracking-wider uppercase">END DATE</span>
                <DateInput
                  type="date"
                  min={MIN_DB_DATE}
                  max={getTodayDateStr()}
                  value={historyEndDate}
                  onChange={(e) => {
                    const val = e.target.value;
                    setHistoryEndDate(val);
                    if (val) {
                      const [y, m, d] = val.split('-').map(Number);
                      setViewTime(new Date(Date.UTC(y, m - 1, d)), 720);
                    }
                  }}
                  style={{ colorScheme: isDark ? 'dark' : 'light' }}
                  className={`w-full px-2.5 py-1.5 rounded-lg text-[11px] font-mono border outline-none focus:border-sky-500/50 cursor-pointer transition-all ${
                    isDark ? 'border-[#182744] bg-[#060B18] text-slate-200' : 'border-slate-300 bg-white text-slate-800'
                  }`}
                />
              </div>
            </div>
          </div>
        </div>
      )}

      {/* ── Live-only controls ── */}
      {sidebarMode === 'live' && (
        <div className="px-3 pb-2.5 pt-1.5">
          <div className="adsb-card p-3.5 space-y-2.5">
            <div className="text-[9.5px] font-mono font-bold tracking-wider text-[#3B82F6] uppercase flex justify-between items-center">
              <span>FLIGHT CATEGORIES</span>
              <span className="text-[9px] text-[#3B82F6] font-mono font-bold">
                {visibleFlights.length} / {flights.length} VISIBLE
              </span>
            </div>
            <div className="grid grid-cols-2 gap-2">
              {[
                { key: 'military', label: 'Military', color: '#ef4444' },
                { key: 'uav',      label: 'UAV',      color: '#a855f7' },
                { key: 'other',    label: 'Other',    color: '#f59e0b' },
                { key: 'unknown',  label: 'Unknown',  color: '#6b7280' },
              ].map(({ key, label, color }) => {
                const isChecked = selectedCategories ? !!selectedCategories[key] : true;
                const count = categoryCounts ? (categoryCounts[key] || 0) : 0;
                return (
                  <button
                    key={key}
                    onClick={() => toggleCategory && toggleCategory(key)}
                    className={`flex items-center justify-between px-2.5 py-2 rounded-lg border text-[11px] font-mono font-bold transition-all duration-150 cursor-pointer ${
                      isChecked
                        ? isDark
                          ? 'bg-[#0E1A36] border-[#3B82F6]/40 text-[#EEEEF5] shadow-sm'
                          : 'bg-sky-50 border-sky-400/50 text-slate-800 shadow-sm'
                        : isDark
                          ? 'bg-[#060B18] border-[#182744] text-slate-500 hover:text-slate-300'
                          : 'bg-slate-100 border-slate-200 text-slate-400 hover:text-slate-600'
                    }`}
                  >
                    <div className="flex items-center gap-1.5 min-w-0 flex-1 mr-1">
                      <span aria-hidden="true" className={`w-3.5 h-3.5 rounded border flex-shrink-0 flex items-center justify-center ${isChecked ? 'border-blue-400 bg-blue-500/20 text-blue-300' : 'border-slate-600'}`}>
                        {isChecked ? '✓' : ''}
                      </span>
                      <span className="truncate text-[11px]">{label}</span>
                    </div>
                    <span
                      className="text-[9px] px-1.5 py-0.5 rounded font-mono font-bold flex-shrink-0"
                      style={{
                        backgroundColor: isChecked ? `${color}25` : 'transparent',
                        color: isChecked ? color : '#64748b',
                        border: `1px solid ${isChecked ? `${color}40` : 'transparent'}`,
                      }}
                    >
                      {count}
                    </span>
                  </button>
                );
              })}
            </div>
          </div>


        </div>
      )}

      {/* ── Flight list ── */}
      <div className="flex-1 min-h-0">
          {sidebarMode === 'incidents' ? (
            <div className="h-full overflow-y-auto px-3.5 pb-3.5 py-1 custom-scrollbar">
              <SidebarCaseStudyView />
            </div>
          ) : sidebarMode === 'live' ? (
          // Live listing
          <>
            {filtered.length > 0 && <VirtualizedFlightList
              items={filtered}
              selectedId={selectedId}
              selectFlight={selectFlight}
              isWatchlisted={isWatchlisted}
              toggleWatchlist={toggleWatchlist}
              label="Live aircraft"
              density={listDensity}
              className="h-full overflow-y-auto px-3.5 pb-3.5 space-y-2.5 custom-scrollbar"
            />}
            {filtered.length === 0 && (
              <div className="adsb-card p-8 flex flex-col items-center justify-center text-center space-y-2 text-slate-400">
                <div className="text-2xl mb-1">🔭</div>
                <div className="text-[11px] font-mono font-bold tracking-wider text-slate-300">
                  NO LIVE FLIGHTS DETECTED
                </div>
                <div className="text-[9.5px] text-slate-500 max-w-[200px]">
                  No flights match the current category filter or search keyword.
                </div>
              </div>
            )}
          </>
        ) : (
          // History mode listing
          <>
            {loadingHistory && (
              <div className="adsb-card py-12 flex flex-col items-center justify-center space-y-3">
                <div className="w-5 h-5 rounded-full border-2 border-sky-500 border-t-transparent animate-spin" />
                <span className="text-[9.5px] font-mono font-bold tracking-widest text-sky-400">SEARCHING DATABASE...</span>
              </div>
            )}

            {/* Display historical flights from database for selected date range and search filter */}
            {!loadingHistory && displayHistoryFlights.length > 0 && <VirtualizedFlightList
              items={displayHistoryFlights}
              selectedId={selectedId}
              selectFlight={selectFlight}
              isWatchlisted={isWatchlisted}
              toggleWatchlist={toggleWatchlist}
              label="Historical aircraft"
              density={listDensity}
              className="h-full overflow-y-auto px-3.5 pb-3.5 space-y-2.5 custom-scrollbar"
            />}

            {/* Empty state: Historical mode active, but no flights found or matching search */}
            {!loadingHistory && displayHistoryFlights.length === 0 && (
              <div className="adsb-card p-8 flex flex-col items-center justify-center text-center space-y-2 text-slate-400">
                <div className="text-2xl mb-1">📜</div>
                <div className="text-[11px] font-mono font-bold tracking-wider text-slate-300">
                  {historyError ? 'SEARCH NOT RUN' : 'NO MATCHING HISTORICAL FLIGHTS'}
                </div>
                <div className="text-[9.5px] text-slate-500 max-w-[220px]">
                  {historyError || 'No archived flights found for the selected date range or search keyword.'}
                </div>
              </div>
            )}
          </>
        )}
      </div>

      {/* ── Footer ── */}
      <div className={`px-4 py-2.5 border-t text-[10px] font-mono font-semibold flex justify-between items-center ${
        isDark ? 'border-[#1A2C4D] bg-[#070D1E] text-slate-400' : 'border-slate-200 text-slate-500'
      }`}>
        <div className="flex items-center gap-2">
          <span className={`w-2 h-2 rounded-full ${loading ? 'bg-amber-400' : error ? 'bg-red-500' : isLive ? 'bg-emerald-400' : 'bg-blue-400'}`} />
          <span className="tracking-wide">
            {loading ? (isLive ? 'LOADING LIVE DATA' : 'LOADING HISTORY') : error ? (isLive ? 'LIVE DATA ERROR' : 'HISTORY ERROR') : isLive ? 'LIVE DATA LOADED' : 'HISTORICAL VIEW'}
          </span>
        </div>
        <div className="font-mono opacity-60 text-[9px]">v1.0.0</div>
      </div>
    </div>
  );
}
