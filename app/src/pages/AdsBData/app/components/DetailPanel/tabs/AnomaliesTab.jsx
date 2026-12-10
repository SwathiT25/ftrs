import { useEffect, useState, useCallback, useMemo } from 'react';
import { highInterestReason } from '../../../lib/highInterest';
import { useTheme } from '../../../context/ThemeContext';
import { useFlight } from '../../../context/FlightContext';
import { api } from '../../../lib/api';
import { serverNow, serverNowMs } from '../../../lib/serverClock';
import { MIN_DB_DATE } from '../../../lib/flightUtils';
import CustomDateRangePicker from '../../CustomDateRangePicker';
import DateInput from '../../../../../../components/DateInput'
import { formatDate, formatDateTime } from '../../../../../../lib/dateFormat'

const SEVERITY_STYLES = {
  critical: { bg: 'rgba(239,68,68,0.12)',  text: '#f87171', border: 'rgba(239,68,68,0.3)',  dot: '#ef4444' },
  high:     { bg: 'rgba(239,68,68,0.12)',  text: '#f87171', border: 'rgba(239,68,68,0.3)',  dot: '#ef4444' },
  medium:   { bg: 'rgba(245,158,11,0.12)', text: '#fbbf24', border: 'rgba(245,158,11,0.3)', dot: '#f59e0b' },
  low:      { bg: 'rgba(59,130,246,0.12)', text: '#60a5fa', border: 'rgba(59,130,246,0.3)', dot: '#3b82f6' },
};

function toYMD(d) { return d.toISOString().slice(0, 10); }

function SkeletonCard({ isDark }) {
  return (
    <div className="p-3 rounded border mb-2 space-y-2"
      style={{ backgroundColor: isDark ? '#1c1c1c' : '#fff', borderColor: isDark ? '#333' : '#e4e4e7' }}>
      <div className="h-2.5 rounded bg-current opacity-10 w-1/3" style={{ color: isDark ? '#fff' : '#000' }} />
      <div className="h-2   rounded bg-current opacity-5  w-full" style={{ color: isDark ? '#fff' : '#000' }} />
    </div>
  );
}

const RULE_KIND_LABEL = { core: 'Core rule', custom_admin: 'Custom rule (set by admin)', custom_private: 'Custom rule (private)', zone: 'Zone alert', watchlist: 'Watchlist', vip: 'VIP fleet' };

export default function AnomaliesTab() {
  const { isDark } = useTheme();
  const { selectedFlight: flight, focusOnMap } = useFlight();

  const [anomalies,   setAnomalies]   = useState([]);
  const [activeDates, setActiveDates] = useState([]);
  const [loading,     setLoading]     = useState(false);
  const [loadingDates,setLoadingDates]= useState(false);
  const [error,       setError]       = useState(null);
  const [selDate,     setSelDate]     = useState(null);
  const [isCustom,     setIsCustom]     = useState(false);
  const [startDate,    setStartDate]    = useState(null);
  const [endDate,      setEndDate]      = useState(null);

  // ── Fetch active dates for this flight ─────────────────────────────────────
  useEffect(() => {
    if (!flight?.hex) {
      setActiveDates([]);
      setSelDate(null);
      setIsCustom(false);
      setStartDate(null);
      setEndDate(null);
      return;
    }
    let active = true;
    setActiveDates([]);
    setSelDate(null);
    setIsCustom(false);
    setStartDate(null);
    setEndDate(null);
    setLoadingDates(true);
    api.flights.getActiveDates(flight.hex)
      .then(res => {
        if (!active) return;
        const dates = Array.isArray(res?.dates) ? res.dates : [];
        setActiveDates(dates);
        setSelDate(null);               // ALL by default: every stored alert, so the reason an aircraft is red is always visible
      })
      .catch(() => { if (active) setActiveDates([]); })
      .finally(() => { if (active) setLoadingDates(false); });
    return () => { active = false; };
  }, [flight?.hex]); // eslint-disable-line react-hooks/exhaustive-deps

  // ── Fetch anomalies when selection or date/range changes ─────────────────────────
  const load = useCallback((hex, date, startRange = null, endRange = null) => {
    if (!hex) { setAnomalies([]); return; }
    let active = true;
    setLoading(true);
    setError(null);
    api.anomalies.getForHex(hex, date, startRange, endRange)
      .then(data => {
        if (!active) return;
        const list = Array.isArray(data) ? data : [];
        setAnomalies(list.filter(Boolean));
        setLoading(false);
      })
      .catch(err => { if (!active) return; setError(err.message || 'Failed to load anomalies'); setAnomalies([]); setLoading(false); });
    return () => { active = false; };
  }, []);

  useEffect(() => {
    if (isCustom && (!startDate || !endDate)) {
      setAnomalies([]);
      return;
    }
    return load(flight?.hex, isCustom ? null : selDate, isCustom ? startDate : null, isCustom ? endDate : null);
  }, [flight?.hex, selDate, isCustom, startDate, endDate, load]);

  const dateSet = useMemo(() => new Set(activeDates), [activeDates]);
  const rangeHasData = useMemo(() => {
    if (!startDate || !endDate) return false;
    return activeDates.some(d => d >= startDate && d <= endDate);
  }, [activeDates, startDate, endDate]);
  const today = toYMD(serverNow());

  // Quick days are the subset of the last 7 calendar days that ACTUALLY have flight data
  const quickDays = useMemo(() => {
    return [...activeDates].slice(0, 7).map(ymd => {
      const d = new Date(ymd + 'T00:00:00Z');
      const todayD = toYMD(serverNow());
      const yesterD = toYMD(new Date(serverNowMs() - 86400000));
      return {
        ymd,
        label: ymd === todayD ? 'Today'
             : ymd === yesterD ? 'Yesterday'
             : formatDate(ymd), // a UTC calendar day: reformatted, never shifted
      };
    });
  }, [activeDates]);

  const surface    = isDark ? '#1c1c1c' : '#ffffff';
  const border     = isDark ? '#333333' : '#e4e4e7';
  const textMuted  = isDark ? '#555555' : '#aaaaaa';
  const textSec    = isDark ? '#a1a1aa' : '#71717a';
  const textPri    = isDark ? '#ffffff' : '#18181b';
  const surfaceBtn = isDark ? '#1e1e1e' : '#f1f1f1';
  const surfaceInp = isDark ? '#161616' : '#f9f9f9';
  const accentColor = '#ef4444'; // Red accent for anomalies tab

  const handleDownloadAnomalies = () => {
    if (!anomalies || !anomalies.length) return;
    const headers = ['Detected At', 'HEX', 'Callsign', 'Anomaly Type', 'Severity', 'Rule Triggered', 'Description'];
    const rows = anomalies.map(a => [
      a.detected_at || a.time || '',
      flight?.hex || a.hex || '',
      flight?.callsign || a.callsign || '',
      a.anomaly_type || '',
      a.severity_level || a.severity || '',
      a.rule_triggered || a.rule_code || '',
      `"${(a.desc || a.description || '').replace(/"/g, '""')}"`
    ]);
    const csvContent = [headers.join(','), ...rows.map(r => r.join(','))].join('\n');
    const blob = new Blob([csvContent], { type: 'text/csv;charset=utf-8;' });
    const url = URL.createObjectURL(blob);
    const link = document.createElement('a');
    link.href = url;
    const callsignStr = flight?.callsign || flight?.hex || 'aircraft';
    link.download = `anomalies_${callsignStr}_${selDate || 'all'}.csv`;
    link.click();
    URL.revokeObjectURL(url);
  };

  return (
    <div className="p-4 flex flex-col gap-3">
      {/* Date Picker */}
      <div>
        <div className="text-[8px] font-display tracking-[0.2em] mb-2" style={{ color: textMuted }}>
          FILTER BY DATE — ANOMALY LOG {activeDates.length > 0 && <span>({activeDates.length} flight days)</span>}
        </div>

        {/* Quick Date Buttons (real activity dates only) */}
        <div className="flex flex-wrap gap-1.5 mb-2">
          <button
            onClick={() => { setSelDate(null); setIsCustom(false); }}
            className="text-[9px] font-display px-2 py-1 rounded border transition-all cursor-pointer"
            style={{
              backgroundColor: (selDate === null && !isCustom) ? accentColor : surfaceBtn,
              borderColor:     (selDate === null && !isCustom) ? accentColor : border,
              color:           (selDate === null && !isCustom) ? '#fff' : textSec,
            }}
          >ALL</button>
          {quickDays.map(d => (
            <button
              key={d.ymd}
              onClick={() => { setSelDate(d.ymd); setIsCustom(false); }}
              className="text-[9px] font-display px-2 py-1 rounded border transition-all cursor-pointer"
              style={{
                backgroundColor: (selDate === d.ymd && !isCustom) ? accentColor : surfaceBtn,
                borderColor:     (selDate === d.ymd && !isCustom) ? accentColor : border,
                color:           (selDate === d.ymd && !isCustom) ? '#fff' : textSec,
              }}
            >{d.label}</button>
          ))}
          <button
            onClick={() => { setSelDate(null); setIsCustom(true); }}
            className="text-[9px] font-display px-2 py-1 rounded border transition-all cursor-pointer"
            style={{
              backgroundColor: isCustom ? accentColor : surfaceBtn,
              borderColor:     isCustom ? accentColor : border,
              color:           isCustom ? '#fff' : textSec,
            }}
          >Custom</button>
        </div>

        {isCustom && (
          <div className="flex items-center gap-2 w-full mt-1.5">
            <div className="flex flex-col gap-1 flex-1">
              <span className="text-[7.5px] uppercase font-bold" style={{ color: textMuted }}>Start Date</span>
              <DateInput
                type="date"
                min={MIN_DB_DATE}
                value={startDate || ''}
                max={today}
                onChange={e => setStartDate(e.target.value || null)}
                className="text-[10px] px-2 py-1 rounded border outline-none cursor-pointer"
                style={{
                  backgroundColor: surfaceInp,
                  borderColor: startDate ? accentColor : border,
                  color: textPri,
                  colorScheme: isDark ? 'dark' : 'light',
                }}
              />
            </div>
            <div className="flex flex-col gap-1 flex-1">
              <span className="text-[7.5px] uppercase font-bold" style={{ color: textMuted }}>End Date</span>
              <DateInput
                type="date"
                min={MIN_DB_DATE}
                value={endDate || ''}
                max={today}
                onChange={e => setEndDate(e.target.value || null)}
                className="text-[10px] px-2 py-1 rounded border outline-none cursor-pointer"
                style={{
                  backgroundColor: surfaceInp,
                  borderColor: endDate ? accentColor : border,
                  color: textPri,
                  colorScheme: isDark ? 'dark' : 'light',
                }}
              />
            </div>
            {(startDate || endDate) && (
              <button
                onClick={() => { setStartDate(null); setEndDate(null); }}
                className="text-[9px] px-2 py-1 rounded border mt-3 cursor-pointer"
                style={{ borderColor: border, color: textMuted, backgroundColor: surfaceBtn }}
              >✕ Clear</button>
            )}
          </div>
        )}

        {/* Active/Inactive warning badge */}
        {!isCustom && selDate && (
          <div
            className="mt-2 text-[9px] font-display px-2 py-1 rounded border inline-flex items-center gap-1"
            style={{
              backgroundColor: dateSet.has(selDate) ? 'rgba(239,68,68,0.1)' : 'rgba(156,163,175,0.1)',
              borderColor:     dateSet.has(selDate) ? 'rgba(239,68,68,0.3)' : 'rgba(156,163,175,0.3)',
              color:           dateSet.has(selDate) ? '#f87171' : '#9ca3af',
            }}
          >
            {dateSet.has(selDate) ? `🔍 Anomalies on ${formatDate(selDate)}` : `⚠ No flight records on ${formatDate(selDate)}`}
          </div>
        )}

        {isCustom && startDate && endDate && (
          <div
            className="mt-2 text-[9px] font-display px-2 py-1 rounded border inline-flex items-center gap-1"
            style={{
              backgroundColor: rangeHasData ? 'rgba(239,68,68,0.1)' : 'rgba(156,163,175,0.1)',
              borderColor:     rangeHasData ? 'rgba(239,68,68,0.3)' : 'rgba(156,163,175,0.3)',
              color:           rangeHasData ? '#f87171' : '#9ca3af',
            }}
          >
            {rangeHasData ? `🔍 Anomalies from ${formatDate(startDate)} to ${formatDate(endDate)}` : `⚠ No flight records from ${formatDate(startDate)} to ${formatDate(endDate)}`}
          </div>
        )}
      </div>

      {highInterestReason(flight) && (
        <div className="mb-3 p-3 rounded border text-[11px]" style={{ backgroundColor: 'rgba(239,68,68,0.08)', borderColor: 'rgba(239,68,68,0.45)', color: textPri }}>
          <div className="text-[9px] font-display tracking-[0.15em] font-bold mb-1" style={{ color: '#f87171' }}>WHY THIS AIRCRAFT IS RED</div>
          {highInterestReason(flight)}
        </div>
      )}

      {/* Content */}
      {loading ? (
        <div>{Array.from({ length: 3 }).map((_, i) => <SkeletonCard key={i} isDark={isDark} />)}</div>
      ) : error ? (
        <div className="text-[10px] p-2 rounded border"
          style={{ backgroundColor: 'rgba(239,68,68,0.08)', borderColor: 'rgba(239,68,68,0.3)', color: '#f87171' }}>
          ⚠ {error}
        </div>
      ) : anomalies.length === 0 ? (
        <div className="flex flex-col items-center justify-center h-40 gap-3">
          <div className="w-10 h-10 rounded-full border flex items-center justify-center text-lg"
            style={{ borderColor: '#22c55e', backgroundColor: 'rgba(34,197,94,0.1)', color: '#22c55e' }}>✓</div>
          <div className="font-display text-[10px] tracking-widest" style={{ color: textMuted }}>
            {selDate ? `NO ANOMALIES ON ${formatDate(selDate)}` : 'NO ANOMALIES DETECTED'}
          </div>
        </div>
      ) : (
        <>
          <div className="flex items-center justify-between gap-2">
            <div className="text-[8px] font-display tracking-[0.2em]" style={{ color: textMuted }}>
              DETECTED ANOMALIES
            </div>
            <div className="flex items-center gap-2">
              <span className="text-[9px] font-display px-1.5 py-0.5 rounded"
                style={{ backgroundColor: 'rgba(239,68,68,0.12)', color: '#f87171' }}>
                {anomalies.length} EVENT{anomalies.length !== 1 ? 'S' : ''}
              </span>
              <button
                onClick={handleDownloadAnomalies}
                className="text-[9px] font-display px-2 py-1 rounded border flex items-center gap-1 transition-all cursor-pointer"
                style={{ backgroundColor: surfaceBtn, borderColor: border, color: textPri }}
                title="Download all anomalies for this aircraft to CSV file"
              >
                📥 Download CSV
              </button>
            </div>
          </div>

          {(() => {
            const cutoff = serverNowMs() - 24 * 3600 * 1000;
            const recent = anomalies.filter(a => { const t = Date.parse(a.detected_at || ''); return Number.isFinite(t) && t >= cutoff; });
            if (!recent.length) return null;
            return (
              <div className="p-3 rounded border text-[11px]" style={{ backgroundColor: 'rgba(239,68,68,0.08)', borderColor: 'rgba(239,68,68,0.45)', color: textPri }}>
                <div className="text-[9px] font-display tracking-[0.15em] font-bold mb-1" style={{ color: '#f87171' }}>WHY THIS AIRCRAFT IS RED (LAST 24 H)</div>
                {recent.slice(0, 5).map((a, i) => (
                  <div key={i} className="font-mono leading-snug">
                    • <b>{a.rule_name || a.rule_code || a.anomaly_type}</b>{a.rule_code ? ` (${a.rule_code})` : ''} · {RULE_KIND_LABEL[a.rule_kind] || 'Rule engine'} · {formatDateTime(a.detected_at)}
                  </div>
                ))}
                {recent.length > 5 && <div className="font-mono opacity-70">and {recent.length - 5} more below</div>}
              </div>
            );
          })()}

          {anomalies.map((a, i) => {
            const severity = (a.severity || a.severity_level || 'medium').toLowerCase();
            const sev = SEVERITY_STYLES[severity] || SEVERITY_STYLES.medium;
            const ruleCode = a.rule_code || a.rule_triggered || '';
            const descriptionText = a.desc || a.description || 'Anomaly detected';
            const aLat = a.detected_lat ?? a.lat;
            const aLon = a.detected_lon ?? a.lon;
            const hasPos = aLat != null && aLon != null && Number.isFinite(Number(aLat)) && Number.isFinite(Number(aLon));

            return (
              <div
                key={i}
                className={`p-3 rounded border flex flex-col gap-2 ${hasPos ? 'cursor-pointer hover:border-red-500/50' : ''}`}
                style={{ backgroundColor: surface, borderColor: border }}
                title={hasPos ? 'Show on map' : undefined}
                onClick={hasPos ? () => focusOnMap?.({ lat: Number(aLat), lon: Number(aLon) }) : undefined}
              >
                <div className="flex items-center gap-2 flex-wrap">
                  <span
                    className={`w-1.5 h-1.5 rounded-full flex-shrink-0 ${severity === 'high' || severity === 'critical' ? 'anomaly-blink' : ''}`}
                    style={{ backgroundColor: sev.dot }}
                  />
                  <span className="text-[8px] font-display px-1.5 py-0.5 rounded border uppercase tracking-wider font-bold"
                    style={{ backgroundColor: sev.bg, color: sev.text, borderColor: sev.border }}>
                    {severity}
                  </span>
                  {ruleCode && (
                    <span className="text-[8px] font-display px-1.5 py-0.5 rounded border font-mono font-bold"
                      style={{ backgroundColor: 'rgba(59,130,246,0.12)', color: '#60a5fa', borderColor: 'rgba(59,130,246,0.3)' }}>
                      {ruleCode}
                    </span>
                  )}
                  {a.anomaly_type && (
                    <span className="text-[8px] font-display uppercase tracking-wider font-semibold" style={{ color: textSec }}>
                      {a.anomaly_type.replace(/_/g, ' ')}
                    </span>
                  )}
                  <span className="text-[9px] font-display ml-auto" style={{ color: textMuted }}>
                    {a.detected_at || a.time ? formatDateTime(a.detected_at || `${a.time}`.replace(' ', 'T') + (/(Z|[+-]\d{2}:?\d{2})$/i.test(`${a.time}`) ? '' : 'Z')) : '—'}
                  </span>
                </div>

                <div className="text-[11px] leading-relaxed font-sans" style={{ color: textPri }}>
                  {descriptionText}
                </div>
                {(a.rule_name || a.rule_kind) && (
                  <div className="text-[10px] font-mono" style={{ color: textSec }}>
                    Rule: <b style={{ color: textPri }}>{a.rule_name || ruleCode}</b> · {RULE_KIND_LABEL[a.rule_kind] || 'Rule engine'}
                  </div>
                )}

                {(a.squawk || a.altitude_ft || a.ground_speed || a.heading) && (
                  <div className="flex flex-wrap items-center gap-3 pt-1 border-t text-[9px] font-mono" style={{ borderColor: border, color: textMuted }}>
                    {a.squawk && (
                      <span className="font-bold text-amber-400">
                        SQUAWK: <span className="underline">{a.squawk}</span>
                      </span>
                    )}
                    {a.altitude_ft !== undefined && a.altitude_ft !== null && (
                      <span>ALT: {a.altitude_ft} ft</span>
                    )}
                    {a.ground_speed !== undefined && a.ground_speed !== null && (
                      <span>SPD: {Math.round(a.ground_speed)} kts</span>
                    )}
                    {a.heading !== undefined && a.heading !== null && (
                      <span>HDG: {Math.round(a.heading)}°</span>
                    )}
                  </div>
                )}
              </div>
            );
          })}
        </>
      )}
    </div>
  );
}
