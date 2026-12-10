import { useState, useEffect } from 'react';
import { useFlight } from '../../../context/FlightContext';
import { useTheme } from '../../../context/ThemeContext';
import { api } from '../../../lib/api';
import { serverNowMs } from '../../../lib/serverClock';
import { formatDateTime } from '../../../../../../lib/dateFormat';

export default function PolTab({ flight }) {
  const { isDark } = useTheme();
  const { setPolCorridor, polCorridorVisible, setPolCorridorVisible, focusPolCorridor } = useFlight();
  const [profile, setProfile] = useState(null);
  const [anomalies, setAnomalies] = useState([]);
  const [notFoundReason, setNotFoundReason] = useState('');
  const [loading, setLoading] = useState(true);

  useEffect(() => {
    let cancelled = false;
    setLoading(true);
    
    // Fetch profile and anomalies in parallel
    Promise.all([
      api.pol.getProfile(flight.hex),
      api.anomalies.getForHex(flight.hex)
    ])
      .then(([profData, anomData]) => {
        if (cancelled) return;
        if (profData.found) {
          setProfile(profData);
          setNotFoundReason('');
        } else {
          setProfile(null);
          setNotFoundReason(profData?.reason || '');
        }
        setAnomalies(anomData || []);
        setLoading(false);
      })
      .catch((err) => {
        console.error('[PolTab] error fetching PoL data:', err);
        if (!cancelled) setLoading(false);
      });

    return () => {
      cancelled = true;
    };
  }, [flight.hex]);

  // Set/unset map overlay corridor grids
  useEffect(() => {
    if (profile?.spatial_corridors) {
      setPolCorridor(profile.spatial_corridors);
    } else {
      setPolCorridor(null);
    }
    return () => {
      setPolCorridor(null);
    };
  }, [profile, setPolCorridor]);

  const corridorCount = profile?.spatial_corridors?.length || 0;
  const altRaw = flight.altitude ?? flight.alt ?? flight.alt_baro;
  const altFt = altRaw != null && altRaw !== '' && Number.isFinite(Number(altRaw)) ? Number(altRaw) : null;
  const inCruiseBand = altFt != null && profile?.min_cruise_altitude != null && profile?.max_cruise_altitude != null
    ? altFt >= profile.min_cruise_altitude && altFt <= profile.max_cruise_altitude
    : null;

  if (loading) {
    return (
      <div className="flex-1 flex flex-col items-center justify-center p-8 text-slate-400">
        <div className="w-6 h-6 border-2 border-emerald-500 border-t-transparent rounded-full animate-spin mb-3" />
        <p className="text-sm">Retrieving Pattern-of-Life profile...</p>
      </div>
    );
  }

  if (!profile) {
    return (
      <div className="flex-1 flex flex-col items-center justify-center p-8 text-center">
        <span className="text-3xl mb-3">🛡️</span>
        <h4 className="font-semibold text-sm mb-1 text-slate-300">No Profile Established</h4>
        <p className="text-xs text-slate-500 max-w-[280px]">
          {notFoundReason || 'Pattern-of-Life models require at least 30 historical flight observations to establish baseline profiles.'}
        </p>
      </div>
    );
  }

  // Check for active PoL deviations
  const polDeviations = anomalies.filter(a => 
    a.anomaly_type === 'temporal_deviation' || 
    a.anomaly_type === 'kinematic_deviation' || 
    a.anomaly_type === 'spatial_deviation'
  );

  const isDeviated = polDeviations.length > 0;

  // Profile age / evaluation state (old backends may omit the new keys)
  const profiledMs = profile.last_profiled_at ? Date.parse(profile.last_profiled_at) : NaN;
  const hasProfiledAt = Number.isFinite(profiledMs);
  const ageDays = typeof profile.age_days === 'number'
    ? profile.age_days
    : hasProfiledAt ? Math.max(0, Math.floor((serverNowMs() - profiledMs) / 86400000)) : null;
  const isStale = typeof profile.stale === 'boolean'
    ? profile.stale
    : ageDays != null && ageDays > 14;
  const evaluated = typeof profile.evaluated === 'boolean' ? profile.evaluated : !isStale;
  const notEvalReason = profile.reason
    || (isStale && ageDays != null ? `Profile ${Math.round(ageDays)} days old` : 'Profile could not be evaluated');
  const hasBand = profile.min_cruise_altitude != null && profile.max_cruise_altitude != null;
  const cardBg = isDark ? 'bg-[#18181b] border-[#27272a]' : 'bg-white border-slate-200';
  const textLabel = isDark ? 'text-slate-400' : 'text-slate-500';
  const textVal = isDark ? 'text-slate-200' : 'text-slate-800';

  const formatWeekday = (w) => {
    const days = ['Mon', 'Tue', 'Wed', 'Thu', 'Fri', 'Sat', 'Sun'];
    return days[w] || '';
  };

  return (
    <div className="flex-1 flex flex-col p-4 overflow-y-auto space-y-4">
      {/* Profiling status banner */}
      <div className={`p-3 rounded-lg border flex items-center justify-between ${
        isDeviated
          ? 'bg-rose-500/10 border-rose-500/30 text-rose-400'
          : evaluated
            ? 'bg-emerald-500/10 border-emerald-500/30 text-emerald-400'
            : 'bg-amber-500/10 border-amber-500/30 text-amber-500'
      }`}>
        <div>
          <h4 className="font-semibold text-xs uppercase tracking-wider">
            {isDeviated ? 'Baseline Deviation Alert' : evaluated ? 'Profile Matching' : 'Not evaluated'}
          </h4>
          <p className="text-[10px] opacity-80 mt-0.5">
            {isDeviated
              ? `${polDeviations.length} anomalies detected relative to baseline`
              : evaluated
                ? 'Aircraft operations conform to normal learned corridors'
                : notEvalReason}
          </p>
        </div>
        <span className="text-xl">{isDeviated ? '⚠️' : evaluated ? '✅' : 'ℹ️'}</span>
      </div>

      {/* Profile age */}
      {(hasProfiledAt || ageDays != null) && (
        <div className={`text-[11px] flex items-center gap-2 flex-wrap ${textLabel}`}>
          <span>
            {hasProfiledAt ? `Profile built ${formatDateTime(profile.last_profiled_at)}` : 'Profile age'}
            {ageDays != null ? ` · ${Math.round(ageDays)} day${Math.round(ageDays) === 1 ? '' : 's'} ago` : ''}
          </span>
          {isStale && (
            <span className="text-[10px] px-1.5 py-0.5 bg-amber-500/10 text-amber-500 rounded uppercase font-semibold">stale</span>
          )}
        </div>
      )}

      {/* Active deviations list */}
      {isDeviated && (
        <div className="space-y-2">
          <h5 className={`text-xs font-semibold ${textLabel}`}>ACTIVE BASELINE DEVIATIONS</h5>
          {polDeviations.map((dev, idx) => (
            <div key={idx} className="p-2.5 rounded-md border border-rose-500/20 bg-rose-500/5 text-xs text-rose-300">
              <div className="font-semibold capitalize">{dev.anomaly_type.replace('_', ' ')}</div>
              <p className="opacity-90 mt-1">{dev.desc || dev.description}</p>
            </div>
          ))}
        </div>
      )}

      {/* Temporal baselines */}
      <div className={`p-4 rounded-lg border ${cardBg} space-y-3`}>
        <div className="flex items-center gap-2 text-xs font-semibold text-emerald-500">
          <span>🕒</span>
          <span>TEMPORAL BASELINE PROFILE</span>
        </div>
        
        <div className="grid grid-cols-2 gap-4 text-xs">
          <div>
            <div className={textLabel}>Standard weekdays</div>
            <div className={`font-semibold mt-1 flex flex-wrap gap-1 ${textVal}`}>
              {profile.standard_weekdays.length > 0 
                ? profile.standard_weekdays.sort((a,b)=>a-b).map(w => (
                    <span key={w} className="px-1.5 py-0.5 bg-emerald-500/10 text-emerald-400 rounded text-[10px]">
                      {formatWeekday(w)}
                    </span>
                  ))
                : 'Any'
              }
            </div>
          </div>
          <div>
            <div className={textLabel}>Typical active hours (UTC)</div>
            <div className={`font-semibold mt-1 flex flex-wrap gap-1 max-h-[60px] overflow-y-auto ${textVal}`}>
              {profile.typical_departure_hours.length > 0 
                ? profile.typical_departure_hours.sort((a,b)=>a-b).map(h => (
                    <span key={h} className="px-1 py-0.5 bg-slate-500/10 rounded text-[9px]">
                      {String(h).padStart(2, '0')}:00
                    </span>
                  ))
                : 'Any'
              }
            </div>
          </div>
        </div>
      </div>

      {/* Kinematic envelope */}
      <div className={`p-4 rounded-lg border ${cardBg} space-y-3`}>
        <div className="flex items-center gap-2 text-xs font-semibold text-emerald-500">
          <span>📈</span>
          <span>KINEMATIC ENVELOPE</span>
        </div>

        <div className="grid grid-cols-2 gap-4 text-xs">
          <div>
            <div className={textLabel}>Level-flight cruise band</div>
            <div className={`font-semibold mt-1 text-sm ${textVal}`}>
              {hasBand
                ? `${profile.min_cruise_altitude.toLocaleString('en-US')} - ${profile.max_cruise_altitude.toLocaleString('en-US')} ft`
                : <span className="text-xs font-normal text-slate-500">Not enough level-flight data</span>}
            </div>
          </div>
          <div>
            <div className={textLabel}>Current Cruising Level</div>
            <div className={`font-semibold mt-1 text-sm flex items-center gap-1 ${
              altFt != null ? 'text-slate-200' : 'text-slate-500'
            }`}>
              {altFt != null ? `${altFt.toLocaleString('en-US')} ft` : 'N/A'}
              {inCruiseBand === true && (
                <span className="text-[10px] px-1 bg-emerald-500/10 text-emerald-400 rounded">Within cruise band</span>
              )}
              {inCruiseBand === false && (
                <span className="text-[10px] px-1 bg-rose-500/10 text-rose-400 rounded">{altFt < profile.min_cruise_altitude ? 'Below cruise band' : 'Above cruise band'}</span>
              )}
            </div>
          </div>
        </div>
      </div>

      {/* Spatial Routing corridors */}
      <div
        className={`p-4 rounded-lg border ${cardBg} space-y-3 ${corridorCount ? 'cursor-pointer' : ''}`}
        onClick={corridorCount ? () => { setPolCorridorVisible(true); focusPolCorridor(); } : undefined}
        title={corridorCount ? 'Show corridors on the map and zoom to them' : undefined}
      >
        <div className="flex items-center gap-2 text-xs font-semibold text-emerald-500">
          <span>🗺️</span>
          <span>SPATIAL ROUTING CORRIDORS</span>
        </div>

        <div className="text-xs space-y-2">
          <div className="flex items-center justify-between">
            <span className={textLabel}>Corridor Sectors Mapped</span>
            <span className={`font-bold ${textVal}`}>
              {profile.spatial_corridors?.length || 0} grid sectors (~5km² each)
            </span>
          </div>
          <p className="text-[10px] text-slate-500 leading-normal">
            {profile.spatial_corridors?.length
              ? 'These corridors are drawn on the main map as green cells while this tab is open and shown.'
              : 'No corridors are mapped for this aircraft yet, so nothing is drawn on the map.'}
          </p>
          <div className="flex gap-2 pt-1" onClick={e => e.stopPropagation()}>
            <button type="button" disabled={!corridorCount}
              onClick={() => setPolCorridorVisible(v => !v)}
              className={`flex-1 px-2 py-1.5 rounded-md border text-[10px] font-bold tracking-wide disabled:opacity-40 disabled:cursor-not-allowed ${
                polCorridorVisible && corridorCount
                  ? 'bg-emerald-500/15 border-emerald-500/60 text-emerald-500 hover:bg-emerald-500/25'
                  : (isDark ? 'border-[#27272a] text-slate-300 hover:bg-white/5' : 'border-slate-300 text-slate-700 hover:bg-slate-100')
              }`}>
              {polCorridorVisible ? 'HIDE FROM MAP' : 'SHOW ON MAP'}
            </button>
            <button type="button" disabled={!corridorCount}
              onClick={() => { setPolCorridorVisible(true); focusPolCorridor(); }}
              className={`flex-1 px-2 py-1.5 rounded-md border text-[10px] font-bold tracking-wide disabled:opacity-40 disabled:cursor-not-allowed ${
                isDark ? 'border-[#27272a] text-slate-300 hover:bg-white/5' : 'border-slate-300 text-slate-700 hover:bg-slate-100'
              }`}>
              ZOOM TO CORRIDORS
            </button>
          </div>
        </div>
      </div>
    </div>
  );
}
