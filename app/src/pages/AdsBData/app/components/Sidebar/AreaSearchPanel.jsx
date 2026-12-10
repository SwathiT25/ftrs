import { useEffect, useMemo, useRef, useState } from 'react';
import { useFlight } from '../../context/FlightContext';
import { useTheme } from '../../context/ThemeContext';
import { useAuth } from '../../../../../auth/AuthContext';
import { ADSB_API_BASE, adsbAuthHeaders } from '../../apiBase';
import DateInput from '../../../../../components/DateInput';
import { formatDateTime } from '../../../../../lib/dateFormat';

const ROLE_LABELS = {
  inside: 'Flew in the area',
  landed: 'Landed in it',
  took_off: 'Took off in it',
  departed_from: 'Departed from it',
  arrived_at: 'Arrived at it',
  passed_through: 'Passed through',
  near: 'Came near it (24 h windows only)',
};
const DEFAULT_ROLES = ['inside', 'landed', 'took_off', 'departed_from', 'arrived_at', 'passed_through'];
const PRESETS = [
  ['6', 'Last 6 hours'],
  ['12', 'Last 12 hours'],
  ['24', 'Last 24 hours'],
  ['48', 'Last 2 days'],
  ['72', 'Last 3 days'],
  ['168', 'Last 7 days'],
  ['720', 'Last 30 days'],
  ['custom', 'Custom range'],
];
const CATEGORIES = [['any', 'Any aircraft'], ['military', 'Military'], ['uav', 'UAV'], ['helicopter', 'Helicopter']];

const toIso = (date, time) => (date ? `${date}T${/^\d{1,2}:\d{2}$/.test(time || '') ? time.padStart(5, '0') : '00:00'}:00Z` : '');

/**
 * Search by where aircraft actually flew: a country or region (its EEZ and ADIZ count as the country), with roles such as landed in /
 * took off from / departed from / arrived at, over a time window you choose. Works from sightings, not registration.
 */
export default function AreaSearchPanel({
  historyStartDate = '',
  setHistoryStartDate = () => {},
  historyEndDate = '',
  setHistoryEndDate = () => {},
} = {}) {
  const { isDark } = useTheme();
  const { selectFlight, setAreaSearchResults, sidebarMode } = useFlight();
  const { user } = useAuth();
  const [open, setOpen] = useState(false);
  const [catalog, setCatalog] = useState(null);
  const [userAreas, setUserAreas] = useState([]);
  const [picked, setPicked] = useState([]);
  const [filter, setFilter] = useState('');
  const [showRoles, setShowRoles] = useState(false);
  const [roles, setRoles] = useState(DEFAULT_ROLES);
  const [nearKm, setNearKm] = useState(100);
  const [preset, setPreset] = useState('24');
  const [sd, setSd] = useState(historyStartDate || ''); const [st, setSt] = useState('00:00');
  const [ed, setEd] = useState(historyEndDate || ''); const [et, setEt] = useState('23:59');
  const [category, setCategory] = useState('any');
  const [regCountry, setRegCountry] = useState('');
  const [busy, setBusy] = useState(false);
  const [err, setErr] = useState('');
  const [res, setRes] = useState(null);

  // Sync with outer history dates
  useEffect(() => {
    if (historyStartDate && !sd) setSd(historyStartDate);
  }, [historyStartDate]);

  useEffect(() => {
    if (historyEndDate && !ed) setEd(historyEndDate);
  }, [historyEndDate]);

  // Tab change detection: reset filter and close panel when moving to another tab (e.g. LIVE -> HIST)
  const prevModeRef = useRef(sidebarMode);
  useEffect(() => {
    if (prevModeRef.current !== sidebarMode) {
      prevModeRef.current = sidebarMode;
      handleReset();
    }
  }, [sidebarMode]);

  const handleStartDateChange = (val) => {
    setSd(val);
    setHistoryStartDate(val);
  };

  const handleEndDateChange = (val) => {
    setEd(val);
    setHistoryEndDate(val);
  };

  const handleReset = () => {
    setRes(null);
    setAreaSearchResults(null);
    setPicked([]);
    setFilter('');
    setErr('');
  };

  const handleClear = () => {
    setRes(null);
    setAreaSearchResults(null);
  };

  useEffect(() => {
    if (!open) return;
    if (!catalog) {
      fetch(`${ADSB_API_BASE}/areas`, { headers: adsbAuthHeaders() })
        .then(r => (r.ok ? r.json() : Promise.reject(new Error('Could not load the area list'))))
        .then(setCatalog)
        .catch(e => setErr(e.message));
    }
    // Fetch user geofences
    const allParam = user?.role === 'admin' ? '?all=true' : '';
    fetch(`${ADSB_API_BASE}/user-areas${allParam}`, { headers: adsbAuthHeaders() })
      .then(r => (r.ok ? r.json() : Promise.reject(new Error('Could not load user areas'))))
      .then(data => {
        if (data && Array.isArray(data.areas)) {
          setUserAreas(data.areas);
        }
      })
      .catch(() => {});
  }, [open, catalog, user?.role]);

  const options = useMemo(() => {
    const q = filter.trim().toLowerCase();
    const geofenceOptions = (userAreas || []).map(a => {
      const isCircle = a.shape === 'circle';
      const shapeDesc = isCircle ? `${a.radius_km || 0}km circle` : 'polygon';
      const isAdminView = user?.role === 'admin' && a.owner_email && a.owner_email !== user?.email;
      const ownerLabel = isAdminView ? ` · User: ${a.owner_email}` : '';
      return {
        id: `geofence:${a.id}`,
        name: a.name,
        isGeofence: true,
        label: `📍 [Geofence] ${a.name} (${shapeDesc}${ownerLabel})`,
      };
    });

    const regionOptions = (catalog?.regions || []).map(r => ({
      id: r.id,
      name: r.name,
      label: `🌍 ${r.name} (region, ${r.countries?.length || 0} countries)`,
    }));

    const countryOptions = (catalog?.countries || []).map(c => ({
      id: c.id,
      name: c.name,
      label: `🌍 ${c.name}${c.eez || c.adiz ? ` · incl. ${[c.eez && 'EEZ', c.adiz && 'ADIZ'].filter(Boolean).join(' + ')}` : ''}`,
    }));

    const all = [...geofenceOptions, ...regionOptions, ...countryOptions];
    return all.filter(o => !picked.includes(o.id) && (!q || o.label.toLowerCase().includes(q))).slice(0, 50);
  }, [catalog, userAreas, filter, picked, user]);

  const getPickedLabel = (id) => {
    if (id.startsWith('geofence:')) {
      const gid = parseInt(id.replace('geofence:', ''), 10);
      const ua = userAreas.find(u => u.id === gid);
      return `📍 ${ua?.name || 'Geofence ' + gid}`;
    }
    if (id.startsWith('region:')) return `🌍 ${id.replace('region:', '')}`;
    return `🌍 ${id}`;
  };

  const toggleRole = (r) => setRoles(cur => (cur.includes(r) ? cur.filter(x => x !== r) : [...cur, r]));

  const run = async () => {
    setErr(''); setRes(null);
    if (!picked.length) return setErr('Pick at least one country, region, or geofence.');
    if (!roles.length) return setErr('Pick at least one thing to look for.');
    const p = new URLSearchParams({ areas: picked.join(','), roles: roles.join(',') });
    if (sidebarMode === 'live') {
      p.set('hours', '6');
    } else if (preset === 'custom') {
      const activeStart = sd || historyStartDate;
      const activeEnd = ed || historyEndDate;
      if (!activeStart) return setErr('Choose a start date.');
      p.set('start', toIso(activeStart, st));
      if (activeEnd) p.set('end', toIso(activeEnd, et));
    } else {
      p.set('hours', preset);
    }
    if (roles.includes('near')) p.set('near_km', String(nearKm || 100));
    if (category !== 'any') p.set('category', category);
    if (regCountry.trim()) p.set('reg_country', regCountry.trim());
    setBusy(true);
    try {
      const r = await fetch(`${ADSB_API_BASE}/flights/area-search?${p.toString()}`, { headers: adsbAuthHeaders() });
      const j = await r.json().catch(() => ({}));
      if (!r.ok) throw new Error(typeof j.detail === 'string' ? j.detail : 'The search failed.');
      setRes(j);
      setAreaSearchResults(j.aircraft || []);
      // Auto-minimize the box immediately on search so below items and flight list are clearly visible
      setOpen(false);
    } catch (e) {
      setErr(e.message);
    } finally {
      setBusy(false);
    }
  };

  const openOnMap = (a) => {
    const hasPos = Number.isFinite(a.lat) && Number.isFinite(a.lon);
    selectFlight(a.hex, {
      id: a.hex, hex: a.hex, callsign: a.callsign || a.hex.toUpperCase(), registration: a.registration, reg_country: a.reg_country,
      lat: hasPos ? a.lat : null, lon: hasPos ? a.lon : null, latLon: hasPos ? [a.lat, a.lon] : null, last_seen: a.last_seen_in_area,
      raw: { hex: a.hex, callsign: a.callsign, registration: a.registration, reg_country: a.reg_country, aircraft_category: a.category },
    });
  };

  const box = isDark ? 'border-[#1A2D4E] bg-[#070D1E] text-slate-200' : 'border-slate-300 bg-white text-slate-800';
  const muted = isDark ? 'text-slate-400' : 'text-slate-500';
  const input = `rounded-lg border px-2 py-1 text-[11px] font-mono bg-transparent ${isDark ? 'border-[#1A2D4E]' : 'border-slate-300'}`;

  const hasActiveFilter = Boolean(res || picked.length > 0);

  return (
    <div className="mt-2">
      <div className="flex items-center gap-1.5 w-full">
        <button
          type="button"
          onClick={() => setOpen(o => !o)}
          className={`flex-1 flex items-center justify-between rounded-lg border px-3 py-1.5 text-[10px] font-mono font-bold tracking-wider cursor-pointer transition-all ${
            hasActiveFilter ? 'border-sky-500/60 bg-sky-500/10 text-sky-300 shadow-[0_0_8px_rgba(56,189,248,0.15)]' : box
          }`}
        >
          <span className="truncate">
            {hasActiveFilter && picked.length > 0
              ? `${picked.map(getPickedLabel).join(', ')} (${res?.aircraft?.length ?? res?.total ?? 'active'})`
              : '🌍 SEARCH BY AREA / GEOFENCE'}
          </span>
          <span className="ml-1 text-[9px] opacity-70">{open ? '▲' : '▼'}</span>
        </button>

        {hasActiveFilter && (
          <button
            type="button"
            onClick={(e) => {
              e.stopPropagation();
              handleReset();
            }}
            title="Reset area search filter"
            className="px-2 py-1.5 rounded-lg border border-red-500/40 bg-red-500/10 hover:bg-red-500/20 text-red-400 hover:text-red-300 text-[10px] font-mono font-bold cursor-pointer transition-colors whitespace-nowrap"
          >
            ✕ Reset
          </button>
        )}
      </div>

      {open && (
        <div className={`mt-2 rounded-xl border p-3 space-y-3 text-[11px] ${box}`} style={{ maxHeight: '380px', overflowY: 'auto' }}>
          <div>
            <div className={`text-[9px] font-mono font-bold tracking-wider uppercase mb-1 ${muted}`}>Area (Country, Region, or Custom Geofence)</div>
            <div className="flex flex-wrap gap-1 mb-1">
              {picked.map(id => (
                <span key={id} className="px-2 py-0.5 rounded-full border border-sky-500/50 text-sky-400 text-[10px] font-mono">
                  {getPickedLabel(id)} <button type="button" className="ml-1 cursor-pointer" onClick={() => {
                    setPicked(p => {
                      const next = p.filter(x => x !== id);
                      if (!next.length) {
                        handleClear();
                      }
                      return next;
                    });
                  }} aria-label="Remove">×</button>
                </span>
              ))}
            </div>
            <input className={`${input} w-full`} placeholder="Type a country, region, or custom geofence..." value={filter} onChange={e => setFilter(e.target.value)} />
            {filter.trim() && (
              <div className={`mt-1 max-h-32 overflow-y-auto rounded-lg border ${isDark ? 'border-[#1A2D4E]' : 'border-slate-300'}`}>
                {options.map(o => (
                  <button key={o.id} type="button" className="block w-full text-left px-2 py-1 text-[10.5px] font-mono hover:bg-sky-500/10 cursor-pointer"
                    onClick={() => { setPicked(p => [...p, o.id]); setFilter(''); }}>{o.label}</button>
                ))}
                {!options.length && <div className={`px-2 py-1 ${muted}`}>No match.</div>}
              </div>
            )}
          </div>

          <div>
            <button
              type="button"
              onClick={() => setShowRoles(s => !s)}
              className={`w-full flex items-center justify-between text-[9px] font-mono font-bold tracking-wider uppercase py-1 px-1.5 rounded hover:bg-white/5 cursor-pointer ${muted}`}
            >
              <span>Look for aircraft that ({roles.length} active)</span>
              <span>{showRoles ? '▲' : '▼'}</span>
            </button>
            {showRoles && (
              <div className="mt-1.5 p-2 rounded-lg border border-slate-700/50 bg-black/20 space-y-1.5">
                <div className="grid grid-cols-2 gap-x-2 gap-y-1">
                  {Object.entries(ROLE_LABELS).map(([k, label]) => (
                    <label key={k} className="flex items-center gap-1.5 cursor-pointer">
                      <input type="checkbox" checked={roles.includes(k)} onChange={() => toggleRole(k)} />
                      {label}
                    </label>
                  ))}
                </div>
                {roles.includes('near') && (
                  <label className="flex items-center gap-2 mt-1">
                    within <input type="number" min="10" max="500" value={nearKm} onChange={e => setNearKm(Number(e.target.value))} className={`${input} w-20`} /> km of its edge
                  </label>
                )}
              </div>
            )}
          </div>

          {sidebarMode !== 'live' && (
            <div>
              <div className={`text-[9px] font-mono font-bold tracking-wider uppercase mb-1 ${muted}`}>Time window (UTC)</div>
              <select className={`${input} w-full`} value={preset} onChange={e => setPreset(e.target.value)}>
                {PRESETS.map(([v, l]) => <option key={v} value={v} className="text-black">{l}</option>)}
              </select>
              {preset === 'custom' && (
                <div className="grid grid-cols-2 gap-2 mt-2">
                  <div>
                    <div className={`text-[9px] ${muted}`}>From</div>
                    <DateInput type="date" value={sd || historyStartDate} onChange={e => handleStartDateChange(e.target.value)} />
                    <input className={`${input} w-full mt-1`} value={st} onChange={e => setSt(e.target.value)} placeholder="HH:MM" />
                  </div>
                  <div>
                    <div className={`text-[9px] ${muted}`}>To (blank = now)</div>
                    <DateInput type="date" value={ed || historyEndDate} onChange={e => handleEndDateChange(e.target.value)} />
                    <input className={`${input} w-full mt-1`} value={et} onChange={e => setEt(e.target.value)} placeholder="HH:MM" />
                  </div>
                </div>
              )}
            </div>
          )}

          <div className="grid grid-cols-2 gap-2">
            <select className={input} value={category} onChange={e => setCategory(e.target.value)}>{CATEGORIES.map(([v, l]) => <option key={v} value={v} className="text-black">{l}</option>)}</select>
            <input className={input} placeholder="Registered in… (optional)" value={regCountry} onChange={e => setRegCountry(e.target.value)} />
          </div>

          <div className="flex items-center gap-2">
            <button type="button" disabled={busy} onClick={run}
              className="px-3 py-1.5 rounded-lg bg-[#3B82F6] hover:bg-[#2563EB] text-white font-mono font-bold text-[11px] cursor-pointer disabled:opacity-50 transition-colors">
              {busy ? 'Searching…' : 'Search'}
            </button>
            {hasActiveFilter && (
              <button type="button" onClick={handleReset}
                className="px-3 py-1.5 rounded-lg border border-red-500/40 bg-red-500/10 hover:bg-red-500/20 text-red-400 hover:text-red-300 font-mono text-[11px] cursor-pointer transition-colors">
                Reset
              </button>
            )}
          </div>
          {err && <div role="alert" className="text-red-400 text-[11px]">{err}</div>}

          {res && (
            <div className="p-2.5 rounded-lg border border-sky-500/30 bg-sky-500/10 space-y-1">
              <div className={`text-[10px] font-mono ${muted}`}>
                Found <b className="text-sky-300">{res.total ?? res.aircraft?.length ?? 0} aircraft</b> ({res.aircraft?.length || 0} loaded)
                {res.window?.start && res.window?.end ? ` · ${formatDateTime(res.window.start)} to ${formatDateTime(res.window.end)}` : ''}
              </div>
              {res.covers_from && res.window?.start && new Date(res.covers_from) > new Date(res.window.start) && (
                <div className="text-[9.5px] text-amber-400">Area history starts {formatDateTime(res.covers_from)}; earlier flights are not included.</div>
              )}
              <div className="flex items-center justify-between pt-1">
                <span className="text-[10px] font-mono text-slate-300">Displaying in flight list below ↓</span>
                <button
                  type="button"
                  onClick={() => setOpen(false)}
                  className="text-[10px] text-sky-400 hover:underline cursor-pointer"
                >
                  Minimize box ✕
                </button>
              </div>
            </div>
          )}
        </div>
      )}
    </div>
  );
}
