import { useState, useEffect, useCallback, useMemo, useRef } from 'react';
import { useNavigate } from 'react-router-dom';
import { useTheme } from '../context/ThemeContext';
import { useFlight } from '../context/FlightContext';
import { api } from '../lib/api';
import { MIN_DB_DATE, getTodayDateStr } from '../lib/flightUtils';
import { adsbPath } from '../routes';
import CustomDateRangePicker from '../components/CustomDateRangePicker';
import { startVisiblePolling } from '../../../../lib/visiblePollingLoop';
import DateInput from '../../../../components/DateInput'
import { formatDateTime, formatTime } from '../../../../lib/dateFormat'
import { formatType, isPlaceholder } from '../lib/displayFormat';
import { downloadFlightDossierPdf, downloadCombinedReportPdf, downloadObservationsReportPdf } from '../lib/flightPdfReport';

const ALL_195_COUNTRIES = [
  "Afghanistan", "Albania", "Algeria", "Andorra", "Angola", "Antigua and Barbuda", "Argentina", "Armenia", "Australia", "Austria", "Azerbaijan",
  "Bahamas", "Bahrain", "Bangladesh", "Barbados", "Belarus", "Belgium", "Belize", "Benin", "Bhutan", "Bolivia", "Bosnia and Herzegovina", "Botswana", "Brazil", "Brunei", "Bulgaria", "Burkina Faso", "Burundi",
  "Cabo Verde", "Cambodia", "Cameroon", "Canada", "Central African Republic", "Chad", "Chile", "China", "Colombia", "Comoros", "Congo", "Costa Rica", "Croatia", "Cuba", "Cyprus", "Czech Republic",
  "Democratic Republic of the Congo", "Denmark", "Djibouti", "Dominica", "Dominican Republic", "East Timor", "Ecuador", "Egypt", "El Salvador", "Equatorial Guinea", "Eritrea", "Estonia", "Eswatini", "Ethiopia",
  "Fiji", "Finland", "France", "Gabon", "Gambia", "Georgia", "Germany", "Ghana", "Greece", "Grenada", "Guatemala", "Guinea", "Guinea-Bissau", "Guyana",
  "Haiti", "Honduras", "Hungary", "Iceland", "India", "Indonesia", "Iran", "Iraq", "Ireland", "Israel", "Italy", "Ivory Coast",
  "Jamaica", "Japan", "Jordan", "Kazakhstan", "Kenya", "Kiribati", "Kuwait", "Kyrgyzstan", "Laos", "Latvia", "Lebanon", "Lesotho", "Liberia", "Libya", "Liechtenstein", "Lithuania", "Luxembourg",
  "Madagascar", "Malawi", "Malaysia", "Maldives", "Mali", "Malta", "Marshall Islands", "Mauritania", "Mauritius", "Mexico", "Micronesia", "Moldova", "Monaco", "Mongolia", "Montenegro", "Morocco", "Mozambique", "Myanmar",
  "Namibia", "Nauru", "Nepal", "Netherlands", "New Zealand", "Nicaragua", "Niger", "Nigeria", "North Korea", "North Macedonia", "Norway", "Oman",
  "Pakistan", "Palau", "Palestine", "Panama", "Papua New Guinea", "Paraguay", "Peru", "Philippines", "Poland", "Portugal", "Qatar",
  "Romania", "Russia", "Rwanda", "Saint Kitts and Nevis", "Saint Lucia", "Saint Vincent and the Grenadines", "Samoa", "San Marino", "Sao Tome and Principe", "Saudi Arabia", "Senegal", "Serbia", "Seychelles", "Sierra Leone", "Singapore", "Slovakia", "Slovenia", "Solomon Islands", "Somalia", "South Africa", "South Korea", "South Sudan", "Spain", "Sri Lanka", "Sudan", "Suriname", "Sweden", "Switzerland", "Syria",
  "Tajikistan", "Tanzania", "Thailand", "Togo", "Tonga", "Trinidad and Tobago", "Tunisia", "Turkey", "Turkmenistan", "Tuvalu", "Uganda", "Ukraine", "United Arab Emirates", "United Kingdom", "United States", "Uruguay", "Uzbekistan",
  "Vanuatu", "Vatican City", "Venezuela", "Vietnam", "Yemen", "Zambia", "Zimbabwe"
];

// ─── Color Maps ───────────────────────────────────────────────────────────────
const CAT_COLORS = {
  Military: '#ef4444',
  Private: '#3b82f6',
  UAV: '#a855f7',
  Other: '#f59e0b',
  Unknown: '#6b7280',
};

const SOURCE_COLORS = {
  OPENSKY: '#3b82f6', // blue
  ADSB: '#22c55e', // green
  FR24: '#a855f7', // purple
};

const SEV_COLORS = {
  critical: '#ef4444',
  high: '#f97316',
  medium: '#f59e0b',
  low: '#22c55e',
  unknown: '#6b7280',
};

// ─── SVG Donut Chart ──────────────────────────────────────────────────────────
function DonutChart({ data, colorFn, size = 130, strokeW = 22 }) {
  const r = (size - strokeW) / 2;
  const circ = 2 * Math.PI * r;
  const total = data.reduce((s, d) => s + (d.value || 0), 0);
  const cx = size / 2, cy = size / 2;
  let offset = 0;

  if (!total) {
    return (
      <svg width={size} height={size}>
        <circle cx={cx} cy={cy} r={r} fill="none" stroke="#1a1a2e" strokeWidth={strokeW} />
        <text x={cx} y={cy + 4} textAnchor="middle" fill="#444" fontSize="11" fontFamily="monospace">No data</text>
      </svg>
    );
  }

  return (
    <svg width={size} height={size}>
      <circle cx={cx} cy={cy} r={r} fill="none" stroke="#1a1a2e" strokeWidth={strokeW} />
      {data.map((d, i) => {
        const pct = d.value / total;
        const dash = pct * circ;
        const gap = circ - dash;
        const ro = offset;
        offset += dash;
        return (
          <circle
            key={i} cx={cx} cy={cy} r={r}
            fill="none"
            stroke={colorFn(d.label, i)}
            strokeWidth={strokeW}
            strokeDasharray={`${dash} ${gap}`}
            strokeDashoffset={circ / 4 - ro}
            strokeLinecap="butt"
          />
        );
      })}
      <text x={cx} y={cy - 5} textAnchor="middle" fill="#888" fontSize="9" fontFamily="monospace" fontWeight="bold">TOTAL</text>
      <text x={cx} y={cy + 10} textAnchor="middle" fill="#ccc" fontSize="14" fontFamily="monospace" fontWeight="bold">{total.toLocaleString()}</text>
    </svg>
  );
}

// ─── Horizontal Bar Chart ─────────────────────────────────────────────────────
function HBarChart({ data, colorFn }) {
  const max = Math.max(...data.map(d => d.value), 1);
  return (
    <div className="space-y-2.5">
      {data.map((d, i) => (
        <div key={i} className="flex items-center gap-3">
          <span className="text-[10px] font-mono text-slate-500 w-32 truncate shrink-0" title={d.label}>{d.label}</span>
          <div className="flex-1 h-2 rounded-full bg-slate-900 overflow-hidden">
            <div className="h-full rounded-full transition-all duration-700"
              style={{ width: `${(d.value / max) * 100}%`, backgroundColor: colorFn(d.label, i) }} />
          </div>
          <span className="text-[10px] font-mono font-bold text-slate-400 w-10 text-right shrink-0">{d.value.toLocaleString()}</span>
        </div>
      ))}
    </div>
  );
}

// ─── Severity Bar ─────────────────────────────────────────────────────────────
function SeverityBar({ data }) {
  const { isDark } = useTheme();
  const total = data.reduce((s, d) => s + d.count, 0) || 1;
  const ordered = ['critical', 'high', 'medium', 'low', 'unknown'];
  const sorted = ordered
    .map(sev => data.find(d => d.severity?.toLowerCase() === sev) || { severity: sev, count: 0 })
    .filter(d => d.count > 0);

  return (
    <div className="space-y-3">
      <div className="flex h-4 rounded-full overflow-hidden gap-px">
        {sorted.map((d, i) => (
          <div key={i}
            style={{ width: `${(d.count / total) * 100}%`, backgroundColor: SEV_COLORS[d.severity?.toLowerCase()] || '#6b7280' }}
            title={`${d.severity}: ${d.count}`} />
        ))}
      </div>
      <div className="flex flex-wrap gap-3">
        {sorted.map((d, i) => (
          <div key={i} className="flex items-center gap-1.5">
            <span className="w-2 h-2 rounded-full" style={{ backgroundColor: SEV_COLORS[d.severity?.toLowerCase()] || '#6b7280' }} />
            <span className="text-[10px] font-mono text-slate-500 capitalize">{d.severity}</span>
            <span className={`text-[10px] font-mono font-bold ${isDark ? 'text-slate-300' : 'text-slate-700'}`}>{d.count}</span>
          </div>
        ))}
        {sorted.length === 0 && <span className="text-[10px] text-slate-600">No active anomalies</span>}
      </div>
    </div>
  );
}

// ─── Expandable Classification Row ───────────────────────────────────────────
function ClassificationRow({ cat, total, subtypes }) {
  const { isDark } = useTheme();
  const [expanded, setExpanded] = useState(false);
  const color = CAT_COLORS[cat] || '#6b7280';

  return (
    <div className="border border-[#16223A]/60 rounded-xl overflow-hidden">
      <button
        onClick={() => setExpanded(e => !e)}
        className="w-full flex items-center justify-between px-4 py-3 hover:bg-slate-800/30 transition-colors text-left"
      >
        <div className="flex items-center gap-3">
          <span className="w-2.5 h-2.5 rounded-full shrink-0" style={{ backgroundColor: color }} />
          <span className={`text-[13px] font-bold ${isDark ? 'text-slate-200' : 'text-slate-800'}`}>{cat}</span>
          {subtypes.length > 0 && (
            <span className="text-[9px] text-slate-600 font-mono">({subtypes.length} subtypes)</span>
          )}
        </div>
        <div className="flex items-center gap-3">
          <span className={`text-[14px] font-mono font-black ${isDark ? 'text-white' : 'text-slate-900'}`}>{total.toLocaleString()}</span>
          {subtypes.length > 0 && (
            <span className="text-slate-600 text-[11px]" style={{ display: 'inline-block', transition: 'transform 0.2s', transform: expanded ? 'rotate(180deg)' : 'none' }}>▼</span>
          )}
        </div>
      </button>
      {expanded && subtypes.length > 0 && (
        <div className="border-t border-[#16223A]/60 px-4 py-2 space-y-1.5 bg-slate-950/40">
          {subtypes.map((sub, i) => (
            <div key={i} className="flex items-center justify-between">
              <span className="text-[11px] text-slate-500 ml-5">{sub.name}</span>
              <div className="flex items-center gap-2">
                <div className="w-24 h-1 rounded-full bg-slate-800 overflow-hidden">
                  <div className="h-full rounded-full"
                    style={{ width: `${(sub.count / total) * 100}%`, backgroundColor: color, opacity: 0.7 }} />
                </div>
                <span className="text-[10px] font-mono font-bold text-slate-400 w-8 text-right">{sub.count}</span>
              </div>
            </div>
          ))}
        </div>
      )}
    </div>
  );
}

// ─── Expandable Source Row ────────────────────────────────────────────────────
function SourceRow({ source, total, subsources }) {
  const { isDark } = useTheme();
  const [expanded, setExpanded] = useState(false);
  const color = SOURCE_COLORS[source] || '#6b7280';
  const hasSub = subsources && subsources.length > 0;

  return (
    <div className="border border-[#16223A]/60 rounded-xl overflow-hidden">
      <button
        onClick={() => hasSub && setExpanded(e => !e)}
        className={`w-full flex items-center justify-between px-4 py-3 hover:bg-slate-800/30 transition-colors text-left ${hasSub ? 'cursor-pointer' : 'cursor-default'}`}
      >
        <div className="flex items-center gap-3">
          <span className="w-2.5 h-2.5 rounded-full shrink-0" style={{ backgroundColor: color }} />
          <span className={`text-[13px] font-bold ${isDark ? 'text-slate-200' : 'text-slate-800'}`}>{source}</span>
          {hasSub && (
            <span className="text-[9px] text-slate-600 font-mono">({subsources.length} sub-feeds)</span>
          )}
        </div>
        <div className="flex items-center gap-3">
          <span className={`text-[14px] font-mono font-black ${isDark ? 'text-white' : 'text-slate-900'}`}>{total.toLocaleString()}</span>
          {hasSub && (
            <span className="text-slate-600 text-[11px]" style={{ display: 'inline-block', transition: 'transform 0.2s', transform: expanded ? 'rotate(180deg)' : 'none' }}>▼</span>
          )}
        </div>
      </button>
      {expanded && hasSub && (
        <div className="border-t border-[#16223A]/60 px-4 py-2 space-y-1.5 bg-slate-950/40">
          {subsources.map((sub, i) => (
            <div key={i} className="flex items-center justify-between">
              <span className="text-[11px] text-slate-500 ml-5">{sub.name}</span>
              <div className="flex items-center gap-2">
                <div className="w-24 h-1 rounded-full bg-slate-800 overflow-hidden">
                  <div className="h-full rounded-full"
                    style={{ width: `${total > 0 ? (sub.count / total) * 100 : 0}%`, backgroundColor: color, opacity: 0.7 }} />
                </div>
                <span className="text-[10px] font-mono font-bold text-slate-400 w-8 text-right">{sub.count}</span>
              </div>
            </div>
          ))}
        </div>
      )}
    </div>
  );
}

// ─── Country Table ────────────────────────────────────────────────────────────
function CountryTable({ countries }) {
  const { isDark } = useTheme();
  if (!countries?.length) {
    return <p className="text-[11px] text-slate-600 py-4 text-center">No country data available</p>;
  }
  const max = countries[0]?.count || 1;
  return (
    <div className="space-y-1.5 max-h-52 overflow-y-auto pr-1">
      {countries.map((c, i) => (
        <div key={i} className="flex items-center gap-2">
          <span className="text-[9px] font-mono text-slate-600 w-4 text-right shrink-0">{i + 1}</span>
          <span className={`text-[11px] w-28 truncate shrink-0 ${isDark ? 'text-slate-300' : 'text-slate-700'}`} title={c.country}>{c.country}</span>
          <div className={`flex-1 h-1.5 rounded-full overflow-hidden ${isDark ? 'bg-slate-900' : 'bg-slate-200'}`}>
            <div className="h-full rounded-full bg-blue-500/70" style={{ width: `${(c.count / max) * 100}%` }} />
          </div>
          <span className="text-[10px] font-mono font-bold text-slate-400 w-8 text-right shrink-0">{c.count}</span>
        </div>
      ))}
    </div>
  );
}

// ─── Flight Movements Table ──────────────────────────────────────────────────
function FlightMovementsTable({ movements }) {
  const { isDark } = useTheme();
  if (!movements?.length) {
    return <p className="text-[11px] text-slate-600 py-4 text-center">No route movements available</p>;
  }
  const max = movements[0]?.count || 1;
  return (
    <div className="space-y-1.5 max-h-52 overflow-y-auto pr-1">
      {movements.map((m, i) => (
        <div key={i} className="flex items-center gap-2">
          <span className="text-[9px] font-mono text-slate-600 w-4 text-right shrink-0">{i + 1}</span>
          <div className="w-48 truncate shrink-0 flex items-center gap-1.5 text-[11px]">
            <span className={`truncate ${isDark ? 'text-slate-300' : 'text-slate-700'}`} title={m.origin}>{m.origin}</span>
            <span className="text-slate-500 font-mono text-[9px]">→</span>
            <span className={`truncate ${isDark ? 'text-slate-300' : 'text-slate-700'}`} title={m.destination}>{m.destination}</span>
          </div>
          <div className={`flex-1 h-1.5 rounded-full overflow-hidden ${isDark ? 'bg-slate-900' : 'bg-slate-200'}`}>
            <div className="h-full rounded-full bg-indigo-500/70" style={{ width: `${(m.count / max) * 100}%` }} />
          </div>
          <span className="text-[10px] font-mono font-bold text-slate-400 w-8 text-right shrink-0">{m.count}</span>
        </div>
      ))}
    </div>
  );
}

// ─── Card Wrapper ─────────────────────────────────────────────────────────────
function Card({ title, children }) {
  const { isDark } = useTheme();
  return (
    <div className={`rounded-2xl border p-5 space-y-4 ${isDark ? 'border-[#16223A]/60 bg-[#0d0d18]' : 'border-slate-200 bg-white'}`}>
      <p className={`text-[9px] font-black tracking-[0.22em] uppercase ${isDark ? 'text-slate-600' : 'text-slate-400'}`}>{title}</p>
      {children}
    </div>
  );
}

// ─── Stat Ticker ─────────────────────────────────────────────────────────────
function StatTicker({ label, value, color }) {
  const { isDark } = useTheme();
  return (
    <div className={`flex flex-col gap-1 p-4 rounded-2xl border ${isDark ? 'border-[#16223A]/60 bg-slate-950/40' : 'border-slate-200 bg-slate-50'}`}>
      <span className={`text-[9px] font-black tracking-widest uppercase ${isDark ? 'text-slate-500' : 'text-slate-400'}`}>{label}</span>
      <span className="text-3xl font-mono font-black" style={{ color: color || '#3b82f6' }}>
        {value?.toLocaleString() ?? '—'}
      </span>
    </div>
  );
}

// ─── Data Section (Live / History) ───────────────────────────────────────────
function DataSection({ title, dotColor, data, isLive }) {
  const { isDark } = useTheme();
  if (!data) {
    return <div className="flex items-center justify-center h-32 text-slate-600 text-[12px]">Loading…</div>;
  }

  const classDonut = (data.classifications || []).map(c => ({ label: c.category, value: c.total }));
  const sourceDonut = (data.sources || []).map(s => ({ label: s.source, value: s.count }));
  const anomTypeBar = (data.anomalies?.by_type || []).map(a => ({ label: a.type, value: a.count }));

  const milCount = (data.classifications || []).find(c => c.category === 'Military')?.total ?? '—';
  const privCount = (data.classifications || []).find(c => c.category === 'Private')?.total ?? '—';
  const totalAnomaly = (data.anomalies?.by_severity || []).reduce((s, a) => s + a.count, 0);

  return (
    <div className="space-y-5">
      {/* Section header */}
      <div className="flex items-center gap-3">
        <span className="w-3 h-3 rounded-full" style={{ backgroundColor: dotColor, boxShadow: `0 0 8px ${dotColor}` }} />
        <h2 className={`text-[11px] font-black tracking-[0.18em] uppercase ${isDark ? 'text-white' : 'text-slate-900'}`}>{title}</h2>
      </div>

      {/* KPI row */}
      <div className="grid grid-cols-2 sm:grid-cols-4 gap-3">
        {isLive ? (
          <>
            <StatTicker label="Total Live Flights" value={data.total_flights} color="#3b82f6" />
            <StatTicker label="Total Observations" value={data.total_observations} color="#a855f7" />
            <StatTicker label="Total Countries Tracked" value={data.total_countries} color="#22c55e" />
            <StatTicker label="Active Anomalies" value={data.total_anomalies} color="#f59e0b" />
          </>
        ) : (
          <>
            <StatTicker label="Unique Aircraft" value={data.unique_aircraft} color="#3b82f6" />
            <StatTicker label="Total Observations" value={data.total_observations} color="#a855f7" />
            <StatTicker label="Total Countries Tracked" value={data.total_countries} color="#22c55e" />
            <StatTicker label="Total Anomalies" value={data.total_anomalies} color="#f59e0b" />
          </>
        )}
      </div>

      {/* 3-column content grid */}
      <div className="grid grid-cols-1 lg:grid-cols-3 gap-4">

        {/* Col 1: Classification */}
        <Card title="Classification Breakdown">
          <div className="flex justify-center mb-2">
            <DonutChart data={classDonut} colorFn={(label) => CAT_COLORS[label] || '#6b7280'} />
          </div>
          <div className="flex flex-wrap justify-center gap-3 mb-4">
            {classDonut.map((d, i) => (
              <div key={i} className="flex items-center gap-1.5">
                <span className="w-2 h-2 rounded-full" style={{ backgroundColor: CAT_COLORS[d.label] || '#6b7280' }} />
                <span className="text-[9px] font-mono text-slate-500">{d.label}</span>
              </div>
            ))}
          </div>
          <div className="space-y-2">
            {(data.classifications || []).map((cat, i) => (
              <ClassificationRow key={i} cat={cat.category} total={cat.total} subtypes={cat.subtypes || []} />
            ))}
            {(!data.classifications || data.classifications.length === 0) && (
              <p className="text-[11px] text-slate-600 text-center py-2">No classification data</p>
            )}
          </div>
        </Card>

        {/* Col 2: Sources + Countries */}
        <div className="space-y-4">
          <Card title="Data Sources">
            <div className="flex justify-center mb-2">
              <DonutChart data={sourceDonut} colorFn={(label) => SOURCE_COLORS[label] || '#6b7280'} />
            </div>
            <div className="flex flex-wrap justify-center gap-3 mb-4">
              {sourceDonut.map((d, i) => (
                <div key={i} className="flex items-center gap-1.5">
                  <span className="w-2 h-2 rounded-full" style={{ backgroundColor: SOURCE_COLORS[d.label] || '#6b7280' }} />
                  <span className="text-[9px] font-mono text-slate-500">{d.label}</span>
                </div>
              ))}
            </div>
            <div className="space-y-2">
              {(data.sources || []).map((src, i) => (
                <SourceRow key={i} source={src.source} total={src.count} subsources={src.subsources || []} />
              ))}
              {(!data.sources || data.sources.length === 0) && (
                <p className="text-[11px] text-slate-600 text-center py-2">No source data</p>
              )}
            </div>
          </Card>
          <Card title="Geographic Coverage (Aircraft Origin)">
            <CountryTable countries={data.countries || []} />
          </Card>
          <Card title="Flight Movements (From / To Country)">
            <FlightMovementsTable movements={data.movements || []} />
          </Card>
        </div>

        {/* Col 3: Anomalies */}
        <Card title="Anomaly & Alert Counts">
          <div className="space-y-5">
            <div>
              <p className="text-[9px] font-bold text-slate-600 tracking-widest mb-3">BY SEVERITY</p>
              <SeverityBar data={data.anomalies?.by_severity || []} />
            </div>
            <div>
              <p className="text-[9px] font-bold text-slate-600 tracking-widest mb-3">BY RULE / TYPE</p>
              {anomTypeBar.length > 0 ? (
                <HBarChart data={anomTypeBar} colorFn={() => '#f59e0b'} />
              ) : (
                <p className="text-[11px] text-slate-600 text-center py-2">No anomaly data</p>
              )}
            </div>
          </div>
        </Card>
      </div>
    </div>
  );
}

// ─── Main Page ────────────────────────────────────────────────────────────────
// ─── Alerts Manager & Sent Logs (C1 Alerts Configuration) ────────────────────
function AlertsManager() {
  const { isDark } = useTheme();
  const [recipients, setRecipients] = useState([]);
  const [history, setHistory] = useState([]);
  const [name, setName] = useState('');
  const [email, setEmail] = useState('');
  const [phone, setPhone] = useState('');
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState(null);

  // Gateway Settings states
  const [smtpServer, setSmtpServer] = useState('');
  const [smtpPort, setSmtpPort] = useState(587);
  const [smtpUser, setSmtpUser] = useState('');
  const [smtpPassword, setSmtpPassword] = useState('');
  const [webhookUrl, setWebhookUrl] = useState('');
  const [twilioAccountSid, setTwilioAccountSid] = useState('');
  const [twilioAuthToken, setTwilioAuthToken] = useState('');
  const [twilioPhone, setTwilioPhone] = useState('');
  const [saveSuccess, setSaveSuccess] = useState(false);
  const dataRequestRef = useRef(0);
  const dataAliveRef = useRef(true);
  const settingsHydratedRef = useRef(false);

  const loadData = useCallback(async () => {
    if (!dataAliveRef.current) return;
    const requestId = ++dataRequestRef.current;
    const current = () => dataAliveRef.current && requestId === dataRequestRef.current;
    try {
      setError(null);
      const [recs, hist, settings] = await Promise.all([
        api.alerts.getRecipients(),
        api.alerts.getHistory(),
        api.alerts.getSettings()
      ]);
      if (!current()) return;
      setRecipients(recs);
      setHistory(hist);
      if (settings && !settingsHydratedRef.current) {
        settingsHydratedRef.current = true;
        setSmtpServer(settings.smtp_server || '');
        setSmtpPort(settings.smtp_port || 587);
        setSmtpUser(settings.smtp_user || '');
        setSmtpPassword(settings.smtp_password || '');
        setWebhookUrl(settings.webhook_url || '');
        setTwilioAccountSid(settings.twilio_account_sid || '');
        setTwilioAuthToken(settings.twilio_auth_token || '');
        setTwilioPhone(settings.twilio_phone || '');
      }
    } catch (e) {
      if (current()) setError(e.message);
    } finally {
      if (current()) setLoading(false);
    }
  }, []);

  useEffect(() => {
    dataAliveRef.current = true;
    const stopPolling = startVisiblePolling(loadData, { intervalMs: 10000 });
    return () => {
      dataAliveRef.current = false;
      dataRequestRef.current += 1;
      stopPolling();
    };
  }, [loadData]);

  const handleAdd = async (e) => {
    e.preventDefault();
    if (!name.trim()) return;
    try {
      setError(null);
      await api.alerts.addRecipient(name.trim(), email.trim() || null, phone.trim() || null);
      setName('');
      setEmail('');
      setPhone('');
      loadData();
    } catch (e) {
      setError(e.message);
    }
  };

  const handleDelete = async (id) => {
    try {
      setError(null);
      await api.alerts.deleteRecipient(id);
      loadData();
    } catch (e) {
      setError(e.message);
    }
  };

  const handleSaveSettings = async (e) => {
    e.preventDefault();
    try {
      setError(null);
      setSaveSuccess(false);
      await api.alerts.saveSettings({
        smtp_server: smtpServer || null,
        smtp_port: parseInt(smtpPort) || 587,
        smtp_user: smtpUser || null,
        smtp_password: smtpPassword || null,
        webhook_url: webhookUrl || null,
        twilio_account_sid: twilioAccountSid || null,
        twilio_auth_token: twilioAuthToken || null,
        twilio_phone: twilioPhone || null
      });
      setSaveSuccess(true);
      setTimeout(() => setSaveSuccess(false), 3000);
      loadData();
    } catch (e) {
      setError(e.message);
    }
  };

  const bgCard = isDark ? 'bg-slate-950/40 border-[#16223A]/80 shadow-2xl' : 'bg-white border-slate-200 shadow';

  return (
    <div className="space-y-6">
      {error && (
        <div className="p-4 rounded-xl border border-red-500/30 bg-red-500/10 text-red-400 text-[12px]">
          ⚠ Error: {error}
        </div>
      )}

      <div className="grid grid-cols-1 lg:grid-cols-3 gap-6">
        {/* Contact list manager and gateway settings */}
        <div className="lg:col-span-2 space-y-6">

          {/* Recipients profile card */}
          <div className={`p-6 rounded-2xl border ${bgCard}`}>
            <h3 className="text-[13px] font-black tracking-wider text-slate-400 uppercase mb-4">
              Alert Recipients Contact List
            </h3>
            <p className="text-[11px] text-slate-500 mb-6 leading-relaxed">
              Register contact profiles to automatically trigger high-priority SMS and email notifications.
              If the recipient list is empty, no notifications will be dispatched.
            </p>

            <form onSubmit={handleAdd} className="grid grid-cols-1 md:grid-cols-3 gap-4 mb-6">
              <div>
                <label className="block text-[9px] font-bold text-slate-500 tracking-wider uppercase mb-1.5">Recipient Name</label>
                <input
                  type="text"
                  value={name}
                  onChange={e => setName(e.target.value)}
                  required
                  placeholder="e.g. Commander Sharma"
                  className={`w-full px-3.5 py-2 rounded-xl text-[12px] border focus:outline-none focus:border-blue-500 transition-all ${isDark ? 'bg-slate-900 border-slate-850 text-white' : 'bg-white border-slate-300 text-slate-900'}`}
                />
              </div>
              <div>
                <label className="block text-[9px] font-bold text-slate-500 tracking-wider uppercase mb-1.5">Email Address</label>
                <input
                  type="email"
                  value={email}
                  onChange={e => setEmail(e.target.value)}
                  placeholder="e.g. officer@defense.in"
                  className={`w-full px-3.5 py-2 rounded-xl text-[12px] border focus:outline-none focus:border-blue-500 transition-all ${isDark ? 'bg-slate-900 border-slate-850 text-white' : 'bg-white border-slate-300 text-slate-900'}`}
                />
              </div>
              <div className="flex items-end gap-2">
                <div className="flex-1">
                  <label className="block text-[9px] font-bold text-slate-500 tracking-wider uppercase mb-1.5">Mobile Number</label>
                  <input
                    type="text"
                    value={phone}
                    onChange={e => setPhone(e.target.value)}
                    placeholder="e.g. +91XXXXXXXXXX"
                    className={`w-full px-3.5 py-2 rounded-xl text-[12px] border focus:outline-none focus:border-blue-500 transition-all ${isDark ? 'bg-slate-900 border-slate-850 text-white' : 'bg-white border-slate-300 text-slate-900'}`}
                  />
                </div>
                <button
                  type="submit"
                  className="px-4 py-2.5 rounded-xl bg-blue-600 hover:bg-blue-500 text-white font-bold text-[12px] shadow-lg shadow-blue-500/20 active:scale-95 transition-all h-[38px]"
                >
                  Add
                </button>
              </div>
            </form>

            <div className="overflow-x-auto">
              <table className="w-full text-left border-collapse text-[12px]">
                <thead>
                  <tr className="border-b border-slate-850 text-[9px] uppercase font-bold text-slate-500 tracking-widest">
                    <th className="py-2.5">Name</th>
                    <th className="py-2.5">Email Address</th>
                    <th className="py-2.5">Mobile Number</th>
                    <th className="py-2.5 text-right">Actions</th>
                  </tr>
                </thead>
                <tbody className="divide-y divide-slate-800/40 text-slate-300">
                  {recipients.map(r => (
                    <tr key={r.id} className="hover:bg-slate-900/10 transition-all">
                      <td className="py-3 font-semibold text-slate-200">{r.name}</td>
                      <td className="py-3 font-mono">{r.email || '—'}</td>
                      <td className="py-3 font-mono">{r.phone || '—'}</td>
                      <td className="py-3 text-right">
                        <button
                          onClick={() => handleDelete(r.id)}
                          className="px-2.5 py-1 text-[10px] rounded-lg border border-red-500/20 text-red-400 hover:bg-red-500/10 transition-all"
                        >
                          Remove
                        </button>
                      </td>
                    </tr>
                  ))}
                  {recipients.length === 0 && (
                    <tr>
                      <td colSpan={4} className="py-8 text-center text-slate-600 font-medium">
                        No contact recipients registered. Automatic notifications are currently disabled.
                      </td>
                    </tr>
                  )}
                </tbody>
              </table>
            </div>
          </div>

          {/* Gateway configurations card */}
          <div className={`p-6 rounded-2xl border ${bgCard}`}>
            <h3 className="text-[13px] font-black tracking-wider text-slate-400 uppercase mb-4">
              Alert Gateway Settings
            </h3>
            <p className="text-[11px] text-slate-500 mb-6 leading-relaxed">
              Configure SMTP credentials and webhooks to trigger real-world emails and mobile notifications when critical anomalies are detected.
            </p>

            <form onSubmit={handleSaveSettings} className="space-y-4">
              <div className="grid grid-cols-1 md:grid-cols-4 gap-4">
                <div className="md:col-span-2">
                  <label className="block text-[9px] font-bold text-slate-500 tracking-wider uppercase mb-1.5">SMTP Host</label>
                  <input
                    type="text"
                    value={smtpServer}
                    onChange={e => setSmtpServer(e.target.value)}
                    placeholder="e.g. smtp.gmail.com"
                    className={`w-full px-3.5 py-2 rounded-xl text-[12px] border focus:outline-none focus:border-blue-500 transition-all ${isDark ? 'bg-slate-900 border-slate-850 text-white' : 'bg-white border-slate-300 text-slate-900'}`}
                  />
                </div>
                <div>
                  <label className="block text-[9px] font-bold text-slate-500 tracking-wider uppercase mb-1.5">SMTP Port</label>
                  <input
                    type="number"
                    value={smtpPort}
                    onChange={e => setSmtpPort(e.target.value)}
                    placeholder="587"
                    className={`w-full px-3.5 py-2 rounded-xl text-[12px] border focus:outline-none focus:border-blue-500 transition-all ${isDark ? 'bg-slate-900 border-slate-850 text-white' : 'bg-white border-slate-300 text-slate-900'}`}
                  />
                </div>
                <div>
                  <label className="block text-[9px] font-bold text-slate-500 tracking-wider uppercase mb-1.5">SMTP TLS/SSL</label>
                  <div className="h-[38px] flex items-center text-[11px] text-slate-400 font-bold px-3.5 border border-dashed border-[#16223A] rounded-xl">
                    ✓ STARTTLS Active
                  </div>
                </div>
              </div>

              <div className="grid grid-cols-1 md:grid-cols-2 gap-4">
                <div>
                  <label className="block text-[9px] font-bold text-slate-500 tracking-wider uppercase mb-1.5">SMTP Username (Email)</label>
                  <input
                    type="email"
                    value={smtpUser}
                    onChange={e => setSmtpUser(e.target.value)}
                    placeholder="name@example.com"
                    className={`w-full px-3.5 py-2 rounded-xl text-[12px] border focus:outline-none focus:border-blue-500 transition-all ${isDark ? 'bg-slate-900 border-slate-850 text-white' : 'bg-white border-slate-300 text-slate-900'}`}
                  />
                </div>
                <div>
                  <label className="block text-[9px] font-bold text-slate-500 tracking-wider uppercase mb-1.5">SMTP Password / App Password</label>
                  <input
                    type="password"
                    value={smtpPassword}
                    onChange={e => setSmtpPassword(e.target.value)}
                    placeholder="Enter password or token"
                    className={`w-full px-3.5 py-2 rounded-xl text-[12px] border focus:outline-none focus:border-blue-500 transition-all ${isDark ? 'bg-slate-900 border-slate-850 text-white' : 'bg-white border-slate-300 text-slate-900'}`}
                  />
                </div>
              </div>

              {/* Twilio SMS Gateway Settings */}
              <div className="pt-3 border-t border-[#16223A]/80">
                <div className="text-[11px] font-bold text-purple-400 uppercase tracking-wider mb-2.5 flex items-center gap-2">
                  <span>📱</span> Twilio SMS Dispatch Gateway Configuration
                </div>
                <div className="grid grid-cols-1 md:grid-cols-3 gap-4">
                  <div>
                    <label className="block text-[9px] font-bold text-slate-500 tracking-wider uppercase mb-1.5">Twilio Account SID</label>
                    <input
                      type="text"
                      value={twilioAccountSid}
                      onChange={e => setTwilioAccountSid(e.target.value)}
                      placeholder="ACxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxx"
                      className={`w-full px-3.5 py-2 rounded-xl text-[12px] border focus:outline-none focus:border-purple-500 transition-all font-mono ${isDark ? 'bg-slate-900 border-slate-850 text-white' : 'bg-white border-slate-300 text-slate-900'}`}
                    />
                  </div>
                  <div>
                    <label className="block text-[9px] font-bold text-slate-500 tracking-wider uppercase mb-1.5">Twilio Auth Token</label>
                    <input
                      type="password"
                      value={twilioAuthToken}
                      onChange={e => setTwilioAuthToken(e.target.value)}
                      placeholder="Enter Auth Token"
                      className={`w-full px-3.5 py-2 rounded-xl text-[12px] border focus:outline-none focus:border-purple-500 transition-all ${isDark ? 'bg-slate-900 border-slate-850 text-white' : 'bg-white border-slate-300 text-slate-900'}`}
                    />
                  </div>
                  <div>
                    <label className="block text-[9px] font-bold text-slate-500 tracking-wider uppercase mb-1.5">Twilio Sender Phone Number</label>
                    <input
                      type="text"
                      value={twilioPhone}
                      onChange={e => setTwilioPhone(e.target.value)}
                      placeholder="+1XXXXXXXXXX"
                      className={`w-full px-3.5 py-2 rounded-xl text-[12px] border focus:outline-none focus:border-purple-500 transition-all font-mono ${isDark ? 'bg-slate-900 border-slate-850 text-white' : 'bg-white border-slate-300 text-slate-900'}`}
                    />
                  </div>
                </div>
              </div>

              <div>
                <label className="block text-[9px] font-bold text-slate-500 tracking-wider uppercase mb-1.5">Mobile Notification Webhook URL (Discord / Slack / Telegram)</label>
                <input
                  type="text"
                  value={webhookUrl}
                  onChange={e => setWebhookUrl(e.target.value)}
                  placeholder="https://discord.com/api/webhooks/..."
                  className={`w-full px-3.5 py-2 rounded-xl text-[12px] border focus:outline-none focus:border-blue-500 transition-all ${isDark ? 'bg-slate-900 border-slate-850 text-white' : 'bg-white border-slate-300 text-slate-900'}`}
                />
                <span className="text-[10px] text-slate-500 mt-1 block">
                  Tip: Discord and Telegram webhooks deliver instant native notifications directly to your phone.
                </span>
              </div>

              <div className="flex items-center justify-between pt-2">
                <div>
                  {saveSuccess && (
                    <span className="text-[11px] text-green-500 font-bold flex items-center gap-1 animate-pulse">
                      ✓ Gateway settings saved successfully
                    </span>
                  )}
                </div>
                <button
                  type="submit"
                  className="px-6 py-2 rounded-xl bg-blue-600 hover:bg-blue-500 text-white font-bold text-[12px] shadow-lg shadow-blue-500/20 active:scale-95 transition-all"
                >
                  Save Gateway Configuration
                </button>
              </div>
            </form>
          </div>
        </div>

        {/* Sentinel Logs */}
        <div className="space-y-6">
          <div className={`p-6 rounded-2xl border ${bgCard} flex flex-col h-[500px]`}>
            <h3 className="text-[13px] font-black tracking-wider text-slate-400 uppercase mb-4 flex items-center gap-2">
              <span className="w-2.5 h-2.5 rounded-full bg-red-500 animate-ping" />
              Sentinel Alert History
            </h3>
            <p className="text-[11px] text-slate-500 mb-4">
              Real-time feed of Critical and High-priority alerts pushed to active channels.
            </p>

            <div className="flex-1 overflow-y-auto pr-1 space-y-3.5">
              {history.map(h => (
                <div key={h.id} className="p-3 rounded-xl border border-[#16223A]/80 bg-slate-950/60 hover:border-slate-700 transition-all space-y-1.5">
                  <div className="flex items-center justify-between">
                    <span className="font-mono text-[10px] font-bold bg-slate-900 px-1.5 py-0.5 rounded text-blue-400">
                      {h.hex}
                    </span>
                    <span className={`text-[8px] font-black px-1.5 py-0.5 rounded uppercase ${h.severity_level === 'critical' ? 'bg-red-500/10 text-red-400 border border-red-500/20' : 'bg-amber-500/10 text-amber-400 border border-amber-500/20'
                      }`}>
                      {h.severity_level}
                    </span>
                  </div>
                  <div className="text-[11px] font-bold text-slate-300">
                    {h.anomaly_type ? h.anomaly_type.replace(/_/g, ' ').toUpperCase() : 'ANOMALY'}
                  </div>
                  <div className="text-[11px] text-slate-400 leading-normal">
                    {h.description}
                  </div>
                  <div className="flex items-center justify-between text-[9px] text-slate-600 font-mono pt-1">
                    <span>{h.detected_at ? formatTime(h.detected_at, undefined, { seconds: true }) : '—'}</span>
                    <span className="text-green-500 flex items-center gap-1 font-bold">
                      <svg width="10" height="10" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="3">
                        <polyline points="20 6 9 17 4 12" />
                      </svg>
                      Dispatched
                    </span>
                  </div>
                </div>
              ))}
              {history.length === 0 && (
                <div className="flex flex-col items-center justify-center h-full text-slate-600 text-[11px] gap-2 py-12">
                  <svg width="24" height="24" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" className="text-slate-700">
                    <circle cx="12" cy="12" r="10" /><line x1="12" y1="16" x2="12" y2="12" /><line x1="12" y1="8" x2="12.01" y2="8" />
                  </svg>
                  No critical or high sentinel alerts dispatched in window.
                </div>
              )}
            </div>
          </div>
        </div>
      </div>
    </div>
  );
}

// ─── Country & Route Surveillance Filter Component ─────────────────────────────
const COUNTRY_OPTIONS = ALL_195_COUNTRIES.map((c) => ({ value: c, label: c }));
const CATEGORY_OPTIONS = [
  { value: 'Military', label: 'Military' },
  { value: 'UAV', label: 'UAV / Drones' },
  { value: 'Other', label: 'Other (Police, Medevac, Govt)' },
  { value: 'Unknown', label: 'Unknown' },
];

/** Dropdown with a checkbox per option (several can be picked); an empty selection means "all". */
function MultiSelect({ label, value, onChange, options, allLabel, searchable, isDark }) {
  const [open, setOpen] = useState(false);
  const [q, setQ] = useState('');
  const shown = q.trim() ? options.filter((o) => o.label.toLowerCase().includes(q.trim().toLowerCase())) : options;
  const toggle = (v) => onChange(value.includes(v) ? value.filter((x) => x !== v) : [...value, v]);
  const text = value.length === 0 ? `${allLabel} (${options.length})`
    : value.length <= 2 ? value.map((v) => options.find((o) => o.value === v)?.label || v).join(', ') : `${value.length} selected`;
  const field = isDark ? 'bg-slate-900 border-[#16223A] text-white' : 'bg-white border-slate-300 text-slate-900';
  return (
    <div className="relative">
      <label className="block text-[9px] font-bold text-slate-500 tracking-wider uppercase mb-1">{label}</label>
      <button type="button" onClick={() => setOpen((o) => !o)}
        className={`w-full px-3 py-2 rounded-xl text-[12px] border text-left flex items-center justify-between gap-2 focus:outline-none focus:border-purple-500 ${field} ${value.length ? 'border-purple-500/60' : ''}`}>
        <span className="truncate">{text}</span><span className="text-[10px] text-slate-500">▾</span>
      </button>
      {open && (
        <>
          <div className="fixed inset-0 z-20" onClick={() => { setOpen(false); setQ(''); }} />
          <div className={`absolute left-0 right-0 top-full mt-1 z-30 rounded-xl border shadow-2xl overflow-hidden ${isDark ? 'bg-slate-900 border-[#16223A]' : 'bg-white border-slate-200'}`}>
            <div className="flex items-center gap-2 p-2 border-b border-[#16223A]/60">
              {searchable && (
                <input autoFocus value={q} onChange={(e) => setQ(e.target.value)} placeholder="Search…"
                  className={`flex-1 min-w-0 px-2 py-1 rounded-lg border text-[11px] focus:outline-none ${field}`} />
              )}
              <button type="button" onClick={() => onChange(options.map((o) => o.value))} className="text-[10px] font-bold text-purple-400 hover:text-purple-300">All</button>
              <button type="button" onClick={() => onChange([])} className="text-[10px] font-bold text-slate-400 hover:text-white">Clear</button>
            </div>
            <div className="max-h-56 overflow-y-auto py-1">
              {shown.map((o) => (
                <label key={o.value} className={`flex items-center gap-2 px-3 py-1 text-[12px] cursor-pointer ${isDark ? 'hover:bg-slate-800 text-slate-200' : 'hover:bg-slate-100 text-slate-700'}`}>
                  <input type="checkbox" checked={value.includes(o.value)} onChange={() => toggle(o.value)} className="accent-purple-500" />
                  <span>{o.label}</span>
                </label>
              ))}
              {shown.length === 0 && <div className="px-3 py-2 text-[11px] text-slate-500">No match</div>}
            </div>
          </div>
        </>
      )}
    </div>
  );
}

const STATS_STORAGE_KEY = 'adsb_statistics_filters_v1';
const loadSavedStatsFilters = () => {
  try {
    const raw = sessionStorage.getItem(STATS_STORAGE_KEY);
    return raw ? JSON.parse(raw) : null;
  } catch {
    return null;
  }
};

function CountryFilterSection() {
  const { isDark } = useTheme();
  const navigate = useNavigate();
  const { selectFlight, setSidebarMode, setSearchQuery } = useFlight();
  const [countriesList, setCountriesList] = useState([]);
  const [loading, setLoading] = useState(true);
  const [fetching, setFetching] = useState(false);
  const [error, setError] = useState(null);

  const savedFilters = useMemo(() => loadSavedStatsFilters(), []);

  // Filter States (initialized from sessionStorage when available)
  const [filterMode, setFilterMode] = useState(() => savedFilters?.filterMode || 'live'); // 'live' | 'history'
  const [fromCountry, setFromCountry] = useState(() => savedFilters?.fromCountry || []);
  const [toCountry, setToCountry] = useState(() => savedFilters?.toCountry || []);
  const [regCountry, setRegCountry] = useState(() => savedFilters?.regCountry || []);
  const [airspace, setAirspace] = useState(() => savedFilters?.airspace || 'All');
  const [category, setCategory] = useState(() => savedFilters?.category || []);
  const [subcategory, setSubcategory] = useState(() => savedFilters?.subcategory || 'All');
  const [search, setSearch] = useState(() => savedFilters?.search || '');
  const [debouncedSearch, setDebouncedSearch] = useState(() => savedFilters?.search || '');
  const [startDate, setStartDate] = useState(() => savedFilters?.startDate || '');
  const [endDate, setEndDate] = useState(() => savedFilters?.endDate || '');
  const [page, setPage] = useState(() => savedFilters?.page || 1);
  const [limit, setLimit] = useState(() => savedFilters?.limit || 50);
  const [pageInput, setPageInput] = useState(() => String(savedFilters?.page || 1));
  const [showExportMenu, setShowExportMenu] = useState(false);
  const [showExportPdfMenu, setShowExportPdfMenu] = useState(false);
  const [exporting, setExporting] = useState(false);
  const [exportingPdf, setExportingPdf] = useState(false);
  const [exportingStatus, setExportingStatus] = useState('');
  const [downloadingHex, setDownloadingHex] = useState(null);
  const [pdfNotice, setPdfNotice] = useState(null);

  // Filter Results State
  const [results, setResults] = useState(null);
  const totalPages = Math.max(1, results?.total_pages ?? Math.ceil((results?.total_rows ?? results?.total_count ?? 0) / limit));
  useEffect(() => { setPageInput(String(page)); }, [page]);
  const [openCats, setOpenCats] = useState(() => new Set());

  // Save filter state to sessionStorage whenever filters change
  useEffect(() => {
    try {
      sessionStorage.setItem(STATS_STORAGE_KEY, JSON.stringify({
        filterMode,
        fromCountry,
        toCountry,
        regCountry,
        airspace,
        category,
        subcategory,
        search,
        startDate,
        endDate,
        page,
        limit,
      }));
    } catch {}
  }, [filterMode, fromCountry, toCountry, regCountry, airspace, category, subcategory, search, startDate, endDate, page, limit]);
  // Alerts counted like the navbar bell (visible to you, one per aircraft + type): Live = today, History = the selected dates (all time when none)
  const [alertCounts, setAlertCounts] = useState(null);
  useEffect(() => {
    let alive = true;
    const load = async () => {
      try {
        const today = getTodayDateStr();
        const [t, r] = await Promise.all([api.anomalies.count(today, ''), api.anomalies.count(startDate || '', endDate || '')]);
        if (alive) setAlertCounts({ today: t, range: r });
      } catch { /* keep the last numbers */ }
    };
    load();
    const t = setInterval(load, 30000);
    return () => { alive = false; clearInterval(t); };
  }, [startDate, endDate]);

  // Debounce search input by 300ms
  useEffect(() => {
    const timer = setTimeout(() => {
      setDebouncedSearch(search);
    }, 300);
    return () => clearTimeout(timer);
  }, [search]);

  // Load distinct countries dropdown
  useEffect(() => {
    api.statistics.getCountries()
      .then(res => {
        if (res && res.countries) setCountriesList(res.countries);
      })
      .catch(() => { });
  }, []);


  // Shared with both the table fetch and the CSV export, which need the same
  // filters but different limit/offset (export can page past the table's
  // current "records per page" and the backend's 1000-row-per-request cap).
  const buildFilterParams = useCallback((limitVal, offsetVal) => ({
    mode: filterMode,
    from_country: fromCountry.length ? fromCountry.join('|') : undefined,
    to_country: toCountry.length ? toCountry.join('|') : undefined,
    reg_country: regCountry.length ? regCountry.join('|') : undefined,
    airspace: airspace !== 'All' ? airspace : undefined,
    category: category.length ? category.join('|') : undefined,
    subcategory: subcategory !== 'All' ? subcategory : undefined,
    search: debouncedSearch.trim() || undefined,
    start_date: startDate ? startDate : undefined,
    end_date: endDate ? endDate : undefined,
    limit: limitVal,
    offset: offsetVal,
  }), [filterMode, fromCountry, toCountry, regCountry, airspace, category, subcategory, debouncedSearch, startDate, endDate]);

  const filteredSeqRef = useRef(0);
  const fetchFilteredData = useCallback(async () => {
    const seq = ++filteredSeqRef.current;
    setFetching(true);
    setError(null);
    try {
      const params = buildFilterParams(limit, (page - 1) * limit);
      const res = await api.statistics.getFilteredFlights(params);
      if (seq !== filteredSeqRef.current) return;
      setResults(res);
    } catch (e) {
      if (seq !== filteredSeqRef.current) return;
      setError(e.message);
    } finally {
      if (seq === filteredSeqRef.current) {
        setFetching(false);
        setLoading(false);
      }
    }
  }, [buildFilterParams, page, limit]);

  // Debounced so rapid dropdown/date/page changes collapse into one request;
  // cleanup invalidates any in-flight request for the superseded filters.
  useEffect(() => {
    const t = setTimeout(() => { fetchFilteredData(); }, 300);
    return () => {
      clearTimeout(t);
      filteredSeqRef.current += 1;
    };
  }, [fetchFilteredData]);

  // Subcategory dropdown options, read off the Category & Subcategory Breakdown
  // card's own data so the list always matches what's actually in the current
  // result set (Helicopter, Transport, Trainer, UAV, ...) instead of a fixed list.
  const subcategoryOptions = useMemo(() => {
    const names = new Set();
    for (const cat of results?.classifications || []) {
      for (const sub of cat.subtypes || []) {
        if (sub.name) names.add(sub.name);
      }
    }
    return Array.from(names).sort((a, b) => a.localeCompare(b));
  }, [results?.classifications]);

  const handleApplyPreset = (fromC, toC) => {
    setFromCountry(fromC);
    setToCountry(toC);
    setPage(1);
  };

  const handleReset = () => {
    try { sessionStorage.removeItem(STATS_STORAGE_KEY); } catch {}
    setFilterMode('live');
    setFromCountry([]);
    setToCountry([]);
    setRegCountry([]);
    setAirspace('All');
    setCategory([]);
    setSubcategory('All');
    setSearch('');
    setStartDate('');
    setEndDate('');
    setPage(1);
    setLimit(50);
  };

  const csvCell = (value) => {
    if (value == null) return '""';
    const text = String(value);
    const safe = /^[=+@-]/.test(text) && !Number.isFinite(Number(text)) ? `'${text}` : text;
    return `"${safe.replace(/"/g, '""')}"`;
  };

  const downloadFlightsCSV = (flights, count) => {
    if (!flights || !flights.length) return;
    const headers = ['Hex', 'Callsign', 'Registration', 'Aircraft Type', 'Category', 'Subcategory', 'Origin Country', 'Destination Country', 'Reg Country', 'Airspace', 'Alt (ft)', 'Speed (kts)', 'Source', 'Timestamp'];
    const csvRows = [headers.map(csvCell).join(',')];
    flights.forEach(f => {
      const row = [f.hex, f.callsign, f.registration, f.aircraft_type, f.aircraft_category,
      f.aircraft_subcategory, f.origin_country, f.destination_country, f.reg_country,
      f.current_airspace, f.alt_ft, f.ground_speed_kts, f.source, f.timestamp];
      csvRows.push(row.map(csvCell).join(','));
    });
    const blob = new Blob([csvRows.join('\n')], { type: 'text/csv' });
    const url = URL.createObjectURL(blob);
    const a = document.createElement('a');
    a.href = url;
    const tag = count ? `last_${count}_flights` : 'flights';
    a.download = `${tag}_${new Date().toISOString().slice(0, 10)}.csv`;
    a.click();
    URL.revokeObjectURL(url);
  };

  // The backend caps a single request at 1000 rows (`limit: le=1000`), so
  // "All" pages through in 1000-row batches and concatenates before writing
  // one CSV -- the on-screen table's own page size never limits the export.
  const EXPORT_BATCH_MAX = 1000;
  const saveBlob = (blob, filename) => {
    const url = URL.createObjectURL(blob);
    const a = document.createElement('a');
    a.href = url;
    a.download = filename;
    a.click();
    URL.revokeObjectURL(url);
  };

  // A number = the first N flights (one request). 'all' = every matching flight, 'observations' = every stored position of them:
  // both are streamed by the server (no page or 1000-row limit), live and history alike.
  const handleExportCSV = async (count) => {
    setShowExportMenu(false);
    if (exporting) return;
    setExporting(true);
    setExportingStatus(count === 'all' || count === 'observations' ? 'Streaming data…' : 'Preparing CSV…');
    setError(null);
    try {
      if (count === 'all' || count === 'observations') {
        const { blob, filename } = await api.statistics.exportFilteredFlights(buildFilterParams(null, 0), count === 'all' ? 'flights' : 'observations');
        saveBlob(blob, filename);
      } else {
        const res = await api.statistics.getFilteredFlights(buildFilterParams(count, 0));
        downloadFlightsCSV(res?.flights || [], count);
      }
    } catch (e) {
      setError(e.message);
    } finally {
      setExporting(false);
      setExportingStatus('');
    }
  };

  const handleExportPDF = async (count) => {
    setShowExportPdfMenu(false);
    if (exportingPdf) return;
    setExportingPdf(true);
    setError(null);
    try {
      let exportFlights = [];
      let isObsMode = false;
      let obsRows = [];

      if (count === 'observations') {
        isObsMode = true;
        setExportingStatus('Fetching telemetry fixes (max 5,000)…');
        const { blob } = await api.statistics.exportFilteredFlights({ ...buildFilterParams(null, 0), limit: 5000 }, 'observations');
        setExportingStatus('Parsing telemetry fixes…');
        const text = await blob.text();
        const lines = text.split('\n').filter(l => l && l.trim());
        obsRows = lines.slice(1).map(line => {
          const parts = line.split(',');
          return {
            timestamp: parts[0]?.replace(/^"|"$/g, ''),
            hex: parts[1]?.replace(/^"|"$/g, ''),
            callsign: parts[2]?.replace(/^"|"$/g, ''),
            registration: parts[3]?.replace(/^"|"$/g, ''),
            aircraft_type: parts[4]?.replace(/^"|"$/g, ''),
            lat: parseFloat(parts[7]),
            lon: parseFloat(parts[8]),
            alt_baro: parts[9]?.replace(/^"|"$/g, ''),
            alt_geom: parts[10]?.replace(/^"|"$/g, ''),
            ground_speed: parts[11]?.replace(/^"|"$/g, ''),
            heading: parts[12]?.replace(/^"|"$/g, ''),
            squawk: parts[14]?.replace(/^"|"$/g, ''),
            reg_country: parts[16]?.replace(/^"|"$/g, ''),
          };
        });
      } else {
        setExportingStatus('Fetching flights (max 5,000)…');
        const limitVal = typeof count === 'number'
          ? Math.min(count, 5000)
          : Math.min(results?.total_rows ?? results?.total_count ?? 5000, 5000);
        const res = await api.statistics.getFilteredFlights(buildFilterParams(limitVal, 0));
        exportFlights = res?.flights || results?.flights || [];
      }

      if (!isObsMode && !exportFlights.length) return;

      // Fetch anomalies for the flights or observations in the report:
      // STRICT FILTER: Only include anomalies belonging to the exported target aircraft/fixes
      let reportAnomalies = [];
      try {
        const allAnoms = await api.anomalies.getAll(null, 72, 1000);
        if (Array.isArray(allAnoms)) {
          const targetHexes = isObsMode ? obsRows : exportFlights;
          const hexSet = new Set(targetHexes.map(f => (f.hex || '').toLowerCase()).filter(Boolean));
          reportAnomalies = allAnoms.filter(a => a.hex && hexSet.has(String(a.hex).toLowerCase()));
        }
      } catch (err) {
        console.warn('Could not fetch anomalies for combined PDF:', err);
      }

      if (isObsMode && obsRows.length > 0) {
        setExportingStatus(`Building PDF (${obsRows.length.toLocaleString()} fixes)…`);
        await downloadObservationsReportPdf(
          obsRows,
          `Filtered Observations Log (${filterMode.toUpperCase()} - ${obsRows.length.toLocaleString()} Fixes Sample)`,
          reportAnomalies,
          (pct) => setExportingStatus(`Building PDF (${pct}%)…`),
          results
        );
        setPdfNotice({
          type: 'info',
          message: 'Observations PDF report downloaded successfully (max 5,000 fixes). Note: PDF is designed for executive briefing & reports, so records are kept to maximum 5,000 rows. If you need all rows, please use "Export CSV" to download complete multi-part data, or apply additional filters to focus your report.'
        });
      } else if (exportFlights.length > 0) {
        setExportingStatus(`Building PDF (${exportFlights.length.toLocaleString()} targets)…`);
        await downloadCombinedReportPdf(
          exportFlights,
          `Filtered Flights (${filterMode.toUpperCase()} - ${exportFlights.length.toLocaleString()} Targets Report)`,
          reportAnomalies,
          results,
          (pct) => setExportingStatus(`Building PDF (${pct}%)…`)
        );
        setPdfNotice({
          type: 'info',
          message: `Flights PDF report downloaded successfully (${exportFlights.length.toLocaleString()} airframes). Note: PDF is designed for executive briefing & reports, so records are kept to maximum 5,000 rows. If you need all rows, please use "Export CSV" to download complete data, or apply additional filters to focus your report.`
        });
      }
    } catch (e) {
      setError(e.message || 'Failed to export PDF');
    } finally {
      setExportingPdf(false);
      setExportingStatus('');
    }
  };

  const handleDownloadSingleFlightPdf = async (f, e) => {
    e.stopPropagation();
    if (!f?.hex || downloadingHex === f.hex) return;
    setDownloadingHex(f.hex);
    try {
      const [telRes, anomsRes] = await Promise.allSettled([
        api.flights.getTelemetry(f.hex, null, 120),
        api.anomalies.getForHex(f.hex)
      ]);
      const telRows = telRes.status === 'fulfilled' && Array.isArray(telRes.value) ? telRes.value : (telRes.value?.telemetry || []);
      const anoms = anomsRes.status === 'fulfilled' && Array.isArray(anomsRes.value) ? anomsRes.value : [];

      downloadFlightDossierPdf(f, telRows.length > 0 ? telRows : [{
        timestamp: f.timestamp,
        lat: f.lat,
        lon: f.lon,
        alt_geom: f.alt_ft,
        alt_baro: f.alt_ft,
        ground_speed: f.ground_speed_kts,
        heading: f.heading,
        squawk: f.squawk,
        current_airspace: f.current_airspace,
      }], anoms);
    } catch (err) {
      console.error('Error generating PDF for flight:', err);
      downloadFlightDossierPdf(f, [{
        timestamp: f.timestamp,
        lat: f.lat,
        lon: f.lon,
        alt_geom: f.alt_ft,
        alt_baro: f.alt_ft,
        ground_speed: f.ground_speed_kts,
        heading: f.heading,
        squawk: f.squawk,
        current_airspace: f.current_airspace,
      }]);
    } finally {
      setDownloadingHex(null);
    }
  };

  const bgCard = isDark ? 'bg-[#0d0d18] border-[#16223A]/80' : 'bg-white border-slate-200';

  return (
    <div className="space-y-6">
      {/* ── FILTERS (left) + STATISTICS (right) ── */}
      <div className={`p-4 rounded-2xl border ${bgCard} shadow-2xl grid grid-cols-1 lg:grid-cols-2 gap-5`}>
        <div className="space-y-3 min-w-0">
          <div className="flex items-center justify-between flex-wrap gap-3">
            <h2 className="text-[13px] font-black tracking-wider text-white uppercase flex items-center gap-2">
              <span>🌍</span> Filters
            </h2>
            <div className="flex items-center gap-2 flex-wrap">
              <div className={`flex p-0.5 rounded-lg border ${isDark ? 'bg-slate-900 border-[#16223A]' : 'bg-slate-100 border-slate-200'}`}>
                <button
                  onClick={() => { setFilterMode('live'); setStartDate(''); setEndDate(''); setPage(1); }}
                  className={`px-3 py-1 rounded-md text-[11px] font-bold transition-all ${filterMode === 'live' ? 'bg-emerald-600 text-white shadow' : (isDark ? 'text-slate-400 hover:text-slate-200' : 'text-slate-500 hover:text-slate-800')}`}
                  title="Real-time airborne radar: active aircraft from the last 2 hours"
                >🔴 Live</button>
                <button
                  onClick={() => { setFilterMode('history'); setPage(1); }}
                  className={`px-3 py-1 rounded-md text-[11px] font-bold transition-all ${filterMode === 'history' ? 'bg-blue-600 text-white shadow' : (isDark ? 'text-slate-400 hover:text-slate-200' : 'text-slate-500 hover:text-slate-800')}`}
                  title="Complete historical archive: searchable from 28 Jul 2026 to present"
                >📜 History</button>
              </div>
              <div className="relative">
                <button
                  onClick={() => setShowExportMenu(v => !v)}
                  disabled={!results?.total_count || exporting}
                  className={`px-3.5 py-2 rounded-xl bg-emerald-600/20 border border-emerald-500/30 hover:bg-emerald-600/40 ${isDark ? 'text-emerald-300' : 'text-emerald-700'} font-bold text-[11px] flex items-center gap-1.5 transition-all disabled:opacity-40`}
                >
                  <span>📥</span> {exporting ? (exportingStatus || 'Exporting…') : 'Export CSV'}
                </button>
                {showExportMenu && (
                  <>
                    <div className="fixed inset-0 z-10" onClick={() => setShowExportMenu(false)} />
                    <div className={`absolute right-0 top-full mt-2 w-52 rounded-xl border shadow-2xl z-20 overflow-hidden ${isDark ? 'bg-slate-900 border-[#16223A]' : 'bg-white border-slate-200'}`}>
                      <div className={`px-3.5 py-2 text-[9px] font-black tracking-widest uppercase border-b ${isDark ? 'text-slate-500 border-[#16223A]/60' : 'text-slate-400 border-slate-200'}`}>
                        Download how many?
                      </div>
                      {[10, 50, 100, 1000, 'all', 'observations'].map(opt => (
                        <button
                          key={opt}
                          onClick={() => handleExportCSV(opt)}
                          className={`w-full text-left px-3.5 py-2 text-[12px] font-semibold transition-colors ${isDark ? 'text-slate-300 hover:bg-emerald-600/10 hover:text-emerald-300' : 'text-slate-600 hover:bg-emerald-50 hover:text-emerald-700'}`}
                        >
                          {opt === 'all'
                            ? `All flights (${(results?.total_rows ?? results?.total_count ?? 0).toLocaleString()})`
                            : opt === 'observations'
                              ? `All observations (${(results?.total_observations ?? 0).toLocaleString()})`
                              : `Last ${opt.toLocaleString()} flights`}
                        </button>
                      ))}
                    </div>
                  </>
                )}
              </div>
              <div className="relative">
                <button
                  onClick={() => setShowExportPdfMenu(v => !v)}
                  disabled={!results?.total_count || exportingPdf}
                  className={`px-3.5 py-2 rounded-xl bg-blue-600/20 border border-blue-500/30 hover:bg-blue-600/40 ${isDark ? 'text-blue-300' : 'text-blue-700'} font-bold text-[11px] flex items-center gap-1.5 transition-all disabled:opacity-40 cursor-pointer shadow-sm`}
                  title="Export combined PDF report based on current filter"
                >
                  <span>📄</span> {exportingPdf ? (exportingStatus || 'Exporting…') : 'Export PDF'}
                </button>
                {showExportPdfMenu && (
                  <>
                    <div className="fixed inset-0 z-10" onClick={() => setShowExportPdfMenu(false)} />
                    <div className={`absolute right-0 top-full mt-2 w-72 rounded-xl border shadow-2xl z-20 overflow-hidden ${isDark ? 'bg-slate-900 border-[#16223A]' : 'bg-white border-slate-200'}`}>
                      <div className={`px-3.5 py-2 text-[9px] font-black tracking-widest uppercase border-b ${isDark ? 'text-slate-500 border-[#16223A]/60' : 'text-slate-400 border-slate-200'}`}>
                        Download PDF Report (Max 5,000 Rows)
                      </div>
                      <button
                        onClick={() => handleExportPDF('all')}
                        className={`w-full text-left px-3.5 py-2.5 text-[12px] font-semibold transition-colors flex flex-col gap-0.5 ${isDark ? 'text-slate-300 hover:bg-blue-600/10 hover:text-blue-300' : 'text-slate-600 hover:bg-blue-50 hover:text-blue-700'}`}
                      >
                        <span className="font-bold">All flights (max 5,000 rows in PDF)</span>
                        <span className="text-[10px] text-slate-500 font-mono">
                          {(results?.total_rows ?? results?.total_count ?? 0).toLocaleString()} total available in filter
                        </span>
                      </button>
                      <button
                        onClick={() => handleExportPDF('observations')}
                        className={`w-full text-left px-3.5 py-2.5 text-[12px] font-semibold transition-colors flex flex-col gap-0.5 border-t ${isDark ? 'border-[#16223A]/40 text-slate-300 hover:bg-blue-600/10 hover:text-blue-300' : 'border-slate-100 text-slate-600 hover:bg-blue-50 hover:text-blue-700'}`}
                      >
                        <span className="font-bold">All observations (max 5,000 rows in PDF)</span>
                        <span className="text-[10px] text-slate-500 font-mono">
                          {(results?.total_observations ?? 0).toLocaleString()} total fixes available in filter
                        </span>
                      </button>
                    </div>
                  </>
                )}
              </div>
              <button
                onClick={handleReset}
                className="px-3.5 py-2 rounded-xl border border-[#16223A] hover:border-slate-600 text-slate-400 hover:text-white font-bold text-[11px] transition-all"
              >
                🔄 Reset Filters
              </button>
            </div>
          </div>

          {/* ── MODE CLARIFICATION BANNER ── */}
          <div className={`px-3 py-1.5 rounded-xl border text-[11px] font-mono flex items-center gap-2 transition-all ${
            filterMode === 'live'
              ? (isDark ? 'bg-emerald-950/20 border-emerald-500/20 text-emerald-300' : 'bg-emerald-50 border-emerald-200 text-emerald-800')
              : (isDark ? 'bg-blue-950/20 border-blue-500/20 text-blue-300' : 'bg-blue-50 border-blue-200 text-blue-800')
          }`}>
            <span className={`w-2 h-2 rounded-full shrink-0 ${filterMode === 'live' ? 'bg-emerald-400 animate-pulse' : 'bg-blue-400'}`} />
            <span>
              {filterMode === 'live' ? (
                <>
                  <strong className="font-bold text-emerald-400">Live Mode:</strong> Active airborne radar &bull; tracks flights from the <strong>last 2 hours</strong> (real-time 5s updates).
                </>
              ) : (
                <>
                  <strong className="font-bold text-blue-400">History Mode:</strong> Searchable archive from <strong>28 Jul 2026 to present</strong> (including today's completed sorties).
                </>
              )}
            </span>
          </div>

          {/* ── FILTERS TOOLBAR ── */}
          <div className="grid grid-cols-1 sm:grid-cols-2 gap-3">
            <MultiSelect label="From Country (Origin)" value={fromCountry} onChange={(v) => { setFromCountry(v); setPage(1); }} options={COUNTRY_OPTIONS} allLabel="All Origin Countries" searchable={true} isDark={isDark} />
            <MultiSelect label="To Country (Destination)" value={toCountry} onChange={(v) => { setToCountry(v); setPage(1); }} options={COUNTRY_OPTIONS} allLabel="All Destination Countries" searchable={true} isDark={isDark} />
            <MultiSelect label="Registered Country" value={regCountry} onChange={(v) => { setRegCountry(v); setPage(1); }} options={COUNTRY_OPTIONS} allLabel="All Registered Countries" searchable={true} isDark={isDark} />
            <MultiSelect label="Aircraft Category" value={category} onChange={(v) => { setCategory(v); setPage(1); }} options={CATEGORY_OPTIONS} allLabel="All Categories" searchable={false} isDark={isDark} />
          </div>

          {/* ── ROW 2 FILTERS: Category, Custom Date Picker & Search ── */}
          <div className="grid grid-cols-1 sm:grid-cols-2 gap-3">
            {/* Custom Date Range Picker */}
            <div className="sm:col-span-2">
              <div className="flex items-center gap-2 w-full">
                <div className="flex flex-col gap-1 flex-1">
                  <span className="text-[9px] font-bold text-slate-500 tracking-wider uppercase">START DATE</span>
                  <div className={filterMode === 'live' ? 'pointer-events-none select-none' : ''}>
                    <DateInput
                      type="date"
                      min={MIN_DB_DATE}
                      max={getTodayDateStr()}
                      value={filterMode === 'live' ? '' : startDate}
                      onChange={e => { setStartDate(e.target.value); setPage(1); }}
                      style={{ colorScheme: isDark ? 'dark' : 'light' }}
                      className={`w-full px-3 py-1.5 rounded-xl text-[12px] border focus:outline-none focus:border-purple-500 ${isDark ? 'bg-slate-900 border-[#16223A] text-white' : 'bg-white border-slate-300 text-slate-900'} ${filterMode === 'live' ? 'cursor-default' : 'cursor-pointer'}`}
                    />
                  </div>
                </div>
                <div className="flex flex-col gap-1 flex-1">
                  <span className="text-[9px] font-bold text-slate-500 tracking-wider uppercase">END DATE</span>
                  <div className={filterMode === 'live' ? 'pointer-events-none select-none' : ''}>
                    <DateInput
                      type="date"
                      min={MIN_DB_DATE}
                      max={getTodayDateStr()}
                      value={filterMode === 'live' ? '' : endDate}
                      onChange={e => { setEndDate(e.target.value); setPage(1); }}
                      style={{ colorScheme: isDark ? 'dark' : 'light' }}
                      className={`w-full px-3 py-1.5 rounded-xl text-[12px] border focus:outline-none focus:border-purple-500 ${isDark ? 'bg-slate-900 border-[#16223A] text-white' : 'bg-white border-slate-300 text-slate-900'} ${filterMode === 'live' ? 'cursor-default' : 'cursor-pointer'}`}
                    />
                  </div>
                </div>
                {filterMode !== 'live' && (startDate || endDate) && (
                  <button
                    onClick={() => { setStartDate(''); setEndDate(''); setPage(1); }}
                    className={`px-3 py-1.5 rounded-xl border text-[11px] font-bold mt-4 cursor-pointer ${isDark ? 'bg-slate-900 border-[#16223A] text-slate-400 hover:text-white' : 'bg-white border-slate-300 text-slate-500 hover:text-slate-900'}`}
                  >✕ Clear</button>
                )}
              </div>
            </div>

            {/* Search text */}
            <div className="sm:col-span-2">
              <label className="block text-[9px] font-bold text-slate-500 tracking-wider uppercase mb-1">Search Callsign / Hex / Type</label>
              <div className="relative">
                <input
                  type="text"
                  value={search}
                  onChange={e => { setSearch(e.target.value); setPage(1); }}
                  placeholder="e.g. CCA123, 7809A1, A320"
                  className={`w-full px-3 py-2 rounded-xl text-[12px] border focus:outline-none focus:border-purple-500 ${isDark ? 'bg-slate-900 border-[#16223A] text-white' : 'bg-white border-slate-300 text-slate-900'}`}
                />
                {fetching && (
                  <div className="absolute right-3 top-2.5 w-4 h-4 border-2 border-purple-500 border-t-transparent rounded-full animate-spin" />
                )}
              </div>
            </div>
          </div>
        </div>
        <div className="min-w-0 lg:border-l lg:pl-5 border-[#16223A]/60">
          <div className="text-[11px] font-black tracking-wider text-slate-300 uppercase mb-2">📊 Statistics</div>
          <div className="grid grid-cols-1 sm:grid-cols-2 gap-2.5 items-start">
            {/* Flights + observations */}
            <div className={`px-3 py-2 rounded-xl border ${bgCard}`}>
              <div className="flex items-center justify-between">
                <span className="text-[9px] font-black tracking-widest text-purple-400 uppercase">Flights &amp; Observations</span>
                <span className="text-[9px] font-mono text-slate-500">
                  <strong className="capitalize text-slate-400">{filterMode}</strong> · p.{page}/{totalPages}
                </span>
              </div>
              <div className="mt-1.5 space-y-1.5">
                <div>
                  <div className="text-2xl sm:text-3xl font-mono font-black text-purple-400 leading-none">
                    {results?.total_count?.toLocaleString() ?? '—'}
                  </div>
                  <div className="text-[10px] font-mono text-slate-400 mt-0.5">unique flights</div>
                </div>
                <div className="pt-1.5 border-t border-[#16223A]/60 flex items-baseline gap-2">
                  <span className="text-lg font-mono font-black text-blue-400 leading-none">
                    {results?.total_observations?.toLocaleString() ?? '—'}
                  </span>
                  <span className="text-[10px] font-mono text-slate-400" title="Every stored position of these flights">
                    observations{filterMode === 'live' ? ' (24 h)' : ''}
                  </span>
                </div>
              </div>
            </div>

            {/* Data sources */}
            <div className={`px-3 py-2 rounded-xl border ${bgCard}`}>
              <div className="flex items-center justify-between">
                <span className="text-[9px] font-black tracking-widest text-emerald-400 uppercase">Data Sources</span>
                {(() => {
                  const srcs = results?.data_sources || [];
                  const active = srcs.filter(d => (d.count || 0) > 0).length;
                  const cls = active === srcs.length && srcs.length > 0
                    ? 'bg-emerald-500/10 text-emerald-400 border-emerald-500/20'
                    : 'bg-amber-500/10 text-amber-400 border-amber-500/20';
                  return (
                    <span className={`px-2 py-0.5 rounded text-[10px] font-mono font-bold border ${cls}`}>
                      {srcs.length ? `${active}/${srcs.length} active` : 'No feed data'}
                    </span>
                  );
                })()}
              </div>
              <div className="mt-1.5 flex flex-col gap-1">
                {(results?.data_sources || [{ source: 'FR24', count: results?.total_count || 0 }]).map((ds, idx) => (
                  <div key={idx} className="flex items-center justify-between text-[11px]">
                    <span className="px-1.5 rounded text-[10px] font-mono font-bold"
                      style={{
                        backgroundColor: (SOURCE_COLORS[ds.source] || '#6b7280') + '20',
                        color: SOURCE_COLORS[ds.source] || '#9ca3af',
                        border: `1px solid ${(SOURCE_COLORS[ds.source] || '#6b7280')}40`
                      }}>{ds.source}</span>
                    <span className={`font-mono font-black ${(ds.count || 0) > 0 ? (isDark ? 'text-white' : 'text-slate-900') : 'text-amber-400/80'}`}>
                      {(ds.count || 0).toLocaleString()}
                    </span>
                  </div>
                ))}
              </div>
            </div>

            {/* Anomalies: counted from the same list the navbar bell reads (same visibility rules, same hex+type de-duplication) */}
            <div className={`px-3 py-2 rounded-xl border ${bgCard}`}
              title="Counted from the same alert list the navbar bell uses (alerts you are allowed to see, one per aircraft and type). The bell shows only the ones you have not read yet.">
              <div className="flex items-center justify-between">
                <span className="text-[9px] font-black tracking-widest text-amber-400 uppercase">Anomalies / Alerts</span>
                <span className="flex items-center gap-1 text-[9px] font-bold text-amber-400 bg-amber-500/10 border border-amber-500/20 px-2 py-0.5 rounded-full">
                  <span className="w-1.5 h-1.5 rounded-full bg-amber-400 animate-ping" />Live
                </span>
              </div>
              <div className="mt-0.5 flex items-end justify-between gap-3">
                <div>
                  <div className="text-3xl font-mono font-black text-amber-400 leading-none">{alertCounts ? (filterMode === 'live' ? alertCounts.today : alertCounts.range).toLocaleString() : '—'}</div>
                  <div className="text-[10px] font-mono text-slate-400 mt-1">{filterMode === 'live' ? 'today' : (startDate || endDate ? 'selected dates' : 'all time')}</div>
                </div>
                <div className="text-right">
                  <div className="text-xl font-mono font-black text-blue-400 leading-none">{alertCounts ? (filterMode === 'live' ? alertCounts.range : alertCounts.today).toLocaleString() : '—'}</div>
                  <div className="text-[10px] font-mono text-slate-400 mt-1">{filterMode === 'live' ? (startDate || endDate ? 'selected dates' : 'all time') : 'today'}</div>
                </div>
              </div>
              <div className="mt-1 text-[10px] text-slate-500">Same list as the bell</div>
            </div>

            {/* Category breakdown: category counts, click a row to expand its subcategories */}
            <div className={`px-3 py-2 rounded-xl border ${bgCard}`}>
              <span className="text-[9px] font-black tracking-widest text-purple-400 uppercase">Category &amp; Subcategory</span>
              <div className="mt-1.5 space-y-0.5 max-h-40 overflow-y-auto pr-1">
                {(results?.classifications || []).map((cat) => {
                  const open = openCats.has(cat.category);
                  const subs = cat.subtypes || [];
                  return (
                    <div key={cat.category}>
                      <button type="button" disabled={!subs.length}
                        onClick={() => setOpenCats((cur) => { const n = new Set(cur); if (n.has(cat.category)) n.delete(cat.category); else n.add(cat.category); return n; })}
                        className="w-full flex items-center justify-between text-[11px] font-bold py-0.5 text-left">
                        <span className="flex items-center gap-1.5">
                          <span className="text-[9px] text-slate-500 w-2">{subs.length ? (open ? '▾' : '▸') : ''}</span>
                          <span className="w-2 h-2 rounded-full" style={{ backgroundColor: CAT_COLORS[cat.category] || '#6b7280' }} />
                          <span className={isDark ? 'text-slate-200' : 'text-slate-700'}>{cat.category}</span>
                        </span>
                        <span className={`font-mono font-black ${isDark ? 'text-white' : 'text-slate-900'}`}>{cat.total?.toLocaleString()}</span>
                      </button>
                      {open && subs.length > 0 && (
                        <div className="pl-6 mb-1 space-y-0.5 border-l border-[#16223A]/80 ml-2">
                          {subs.map((sub, sidx) => (
                            <div key={sidx} className="flex items-center justify-between text-[10px]">
                              <span className="text-slate-400 truncate max-w-[180px]">{sub.name}</span>
                              <span className={`font-mono font-bold ${isDark ? 'text-slate-300' : 'text-slate-700'}`}>{sub.count}</span>
                            </div>
                          ))}
                        </div>
                      )}
                    </div>
                  );
                })}
                {(!results?.classifications || results.classifications.length === 0) && (
                  <p className="text-[11px] text-slate-500">No matching classification data</p>
                )}
              </div>
            </div>
          </div>

        </div>
      </div>

      {/* ── HISTORY NOTICES (partial results / window clamps) ── */}
      {Array.isArray(results?.notices) && results.notices.length > 0 && (
        <div
          className={`px-4 py-2 rounded-xl border text-[11px] space-y-0.5 ${results.partial
            ? (isDark ? 'border-amber-500/40 bg-amber-500/10 text-amber-300' : 'border-amber-300 bg-amber-50 text-amber-800')
            : (isDark ? 'border-[#16223A] bg-slate-900/40 text-slate-400' : 'border-slate-200 bg-slate-50 text-slate-500')
            }`}
        >
          {results.partial && <div className="font-black tracking-widest uppercase text-[9px]">Partial results</div>}
          {results.notices.map((n, i) => (<div key={i}>{n}</div>))}
        </div>
      )}

      {/* ── PDF EXPORT REPORT NOTICE ── */}
      {pdfNotice && (
        <div className={`px-4 py-3 rounded-xl border text-[12px] flex items-start justify-between gap-3 shadow-sm transition-all ${
          isDark ? 'bg-blue-950/40 border-blue-500/40 text-blue-200' : 'bg-blue-50 border-blue-200 text-blue-900'
        }`}>
          <div className="flex items-start gap-2.5">
            <span className="text-base shrink-0">📄</span>
            <div className="leading-relaxed">
              <strong className="font-bold text-blue-400">PDF Report Notice:</strong> {pdfNotice.message}
            </div>
          </div>
          <button
            onClick={() => setPdfNotice(null)}
            className="text-slate-400 hover:text-white font-bold text-xs shrink-0 px-2 py-0.5 rounded-lg hover:bg-white/10 transition-colors"
            title="Dismiss notice"
          >
            ✕
          </button>
        </div>
      )}

      {/* ── FILTERED FLIGHTS DATA TABLE ── */}
      <div className={`p-6 rounded-2xl border ${bgCard} space-y-4`}>
        <div className="flex items-center justify-between flex-wrap gap-4">
          <h3 className={`text-[13px] font-black tracking-wider uppercase ${isDark ? 'text-slate-300' : 'text-slate-700'}`}>
            Filtered Flights Telemetry ({results?.flights?.length || 0} records shown)
          </h3>
          <div className="flex items-center gap-3">
            {/* Category / subcategory filter */}
            <div className="flex items-center gap-1.5 text-[11px] text-slate-400 font-bold">
              <span>Category:</span>
              <select
                value={subcategory}
                onChange={e => { setSubcategory(e.target.value); setPage(1); }}
                className={`border rounded-lg px-2 py-1 text-[11px] font-mono focus:outline-none ${isDark ? 'bg-slate-900 border-[#16223A] text-white' : 'bg-white border-slate-300 text-slate-900'}`}
              >
                <option value="All">All</option>
                {subcategoryOptions.map(name => (
                  <option key={name} value={name}>{name}</option>
                ))}
              </select>
            </div>

            {/* Rows per page selector */}
            <div className="flex items-center gap-1.5 text-[11px] text-slate-400 font-bold">
              <span>Records / Page:</span>
              <select
                value={limit}
                onChange={e => { setLimit(Number(e.target.value)); setPage(1); }}
                className={`border rounded-lg px-2 py-1 text-[11px] font-mono focus:outline-none ${isDark ? 'bg-slate-900 border-[#16223A] text-white' : 'bg-white border-slate-300 text-slate-900'}`}
              >
                <option value={10}>10</option>
                <option value={25}>25</option>
                <option value={50}>50</option>
                <option value={100}>100</option>
                <option value={250}>250</option>
                <option value={500}>500</option>
              </select>
            </div>

            <div className="flex items-center gap-1.5 flex-wrap">
              {(() => {
                const btn = `px-2.5 py-1 rounded-lg border text-[11px] font-bold disabled:opacity-30 ${isDark ? 'border-[#16223A] text-slate-400 hover:text-white' : 'border-slate-300 text-slate-500 hover:text-slate-900'}`;
                const rows = results?.total_rows ?? results?.total_count ?? 0;
                const from = rows ? (page - 1) * limit + 1 : 0;
                const to = Math.min(rows, page * limit);
                return (
                  <>
                    <span className="text-[11px] font-mono text-slate-500 mr-1">{from.toLocaleString()}–{to.toLocaleString()} of {rows.toLocaleString()}</span>
                    <button onClick={() => setPage(1)} disabled={page <= 1 || fetching} className={btn} title="First page">⏮</button>
                    <button onClick={() => setPage(p => Math.max(1, p - 1))} disabled={page <= 1 || fetching} className={btn}>◀ Previous</button>
                    <span className="text-[11px] font-mono text-slate-400 flex items-center gap-1">Page
                      <input
                        type="number" min={1} max={totalPages} value={pageInput}
                        onChange={e => setPageInput(e.target.value)}
                        onBlur={() => setPageInput(String(page))}
                        onKeyDown={e => { if (e.key === 'Enter') { const n = Math.min(totalPages, Math.max(1, parseInt(pageInput, 10) || 1)); setPage(n); setPageInput(String(n)); } }}
                        className={`w-14 px-1 py-0.5 rounded border text-center text-[11px] ${isDark ? 'bg-slate-900 border-[#16223A] text-white' : 'bg-white border-slate-300 text-slate-900'}`}
                      />
                      of {totalPages.toLocaleString()}
                    </span>
                    <button onClick={() => setPage(p => Math.min(totalPages, p + 1))} disabled={page >= totalPages || fetching} className={btn}>Next ▶</button>
                    <button onClick={() => setPage(totalPages)} disabled={page >= totalPages || fetching} className={btn} title="Last page">⏭</button>
                  </>
                );
              })()}
            </div>
          </div>
        </div>

        {error && (
          <div className="p-3 rounded-xl bg-red-500/10 border border-red-500/30 text-red-400 text-[12px]">
            ⚠️ Error loading filtered flights: {error}
          </div>
        )}

        <div className="overflow-x-auto">
          <table className="w-full text-left border-collapse text-[12px]">
            <thead>
              <tr className={`border-b text-[9px] uppercase font-bold tracking-widest ${isDark ? 'border-[#16223A] text-slate-500 bg-slate-950/40' : 'border-slate-200 text-slate-400 bg-slate-50'}`}>
                <th className="py-3 px-3">Callsign / Hex</th>
                <th className="py-3 px-3">Registration</th>
                <th className="py-3 px-3">Aircraft Type</th>
                <th className="py-3 px-3">Category</th>
                <th className="py-3 px-3">From (Origin Country) → To (Dest Country)</th>
                <th className="py-3 px-3">First Visible (Start) → Last Visible (End)</th>
                <th className="py-3 px-3">Reg Country</th>
                <th className="py-3 px-3">Airspace</th>
                <th className="py-3 px-3">Alt / Speed</th>
                <th className="py-3 px-3">Source</th>
                <th className="py-3 px-3 text-right">Timestamp</th>
                <th className="py-3 px-3 text-right">Action</th>
              </tr>
            </thead>
            <tbody className={`divide-y ${isDark ? 'divide-slate-800/40 text-slate-300' : 'divide-slate-200 text-slate-600'}`}>
              {results?.flights?.map((f, i) => (
                <tr
                  key={i}
                  onClick={() => {
                    if (f.hex) {
                      if (selectFlight) {
                        selectFlight(f.hex, {
                          ...f,
                          id: f.hex,
                          lat: f.lat,
                          lon: f.lon,
                          latLon: (f.lat != null && f.lon != null) ? [f.lat, f.lon] : null,
                        });
                      }
                      if (filterMode === 'history') {
                        if (setSidebarMode) setSidebarMode('history');
                        if (setSearchQuery) setSearchQuery(f.hex);
                      } else {
                        if (setSidebarMode) setSidebarMode('live');
                        if (setSearchQuery) setSearchQuery(f.hex);
                      }
                      navigate(adsbPath('/'));
                    }
                  }}
                  className={`cursor-pointer transition-colors group ${isDark ? 'hover:bg-blue-900/40' : 'hover:bg-blue-50'}`}
                  title="Click to view and track flight on map"
                >
                  <td className="py-3 px-3">
                    <div className={`font-bold font-mono flex items-center gap-1.5 ${isDark ? 'text-white' : 'text-slate-900'}`}>
                      <span>{f.callsign}</span>
                      <a
                        href={adsbPath(`/?hex=${encodeURIComponent(f.hex)}`)}
                        target="_blank"
                        rel="noopener noreferrer"
                        onClick={(e) => e.stopPropagation()}
                        className="opacity-0 group-hover:opacity-100 text-[10px] text-blue-400 hover:text-blue-300 font-sans transition-opacity hover:underline cursor-pointer"
                        title="Open flight track on radar map in new tab"
                      >
                        Track ➔
                      </a>
                    </div>
                    <div className="text-[10px] text-slate-500 font-mono">{f.hex}</div>
                  </td>
                  <td className={`py-3 px-3 font-mono font-bold ${isDark ? 'text-slate-300' : 'text-slate-700'}`}>{f.registration}</td>
                  <td className="py-3 px-3 font-mono text-purple-300 font-bold">{f.aircraft_type}</td>
                  <td className="py-3 px-3">
                    <span className="px-2 py-0.5 rounded-md text-[10px] font-bold border"
                      style={{
                        backgroundColor: (CAT_COLORS[f.aircraft_category] || '#6b7280') + '20',
                        borderColor: (CAT_COLORS[f.aircraft_category] || '#6b7280') + '50',
                        color: CAT_COLORS[f.aircraft_category] || '#9ca3af'
                      }}
                    >
                      {f.aircraft_category} · {f.aircraft_subcategory}
                    </span>
                  </td>
                  <td className="py-3 px-3">
                    <div className="flex items-center gap-1.5 text-[11px]">
                      <span className={`font-semibold ${isDark ? 'text-slate-200' : 'text-slate-700'}`}>{f.origin_country}</span>
                      <span className="text-slate-500 font-mono">→</span>
                      <span className={`font-semibold ${isDark ? 'text-slate-200' : 'text-slate-700'}`}>{f.destination_country}</span>
                    </div>
                    {(f.origin_airport !== '----' || f.destination_airport !== '----') && (
                      <div className="text-[10px] text-slate-500 font-mono truncate max-w-xs">
                        {f.origin_airport} → {f.destination_airport}
                      </div>
                    )}
                    {(f.origin_basis === 'position' || (!f.origin_airport || f.origin_airport === '----')) && (
                      <div className={`text-[9.5px] font-mono mt-0.5 ${isDark ? 'text-slate-400/75' : 'text-slate-500'}`} title="Departure inferred from initial signal fix, not a filed flight plan">
                        estimated from signal
                      </div>
                    )}
                  </td>
                  <td className="py-3 px-3 font-mono text-[10.5px]">
                    <div className="flex flex-col gap-0.5">
                      <div className="flex items-center gap-1 text-slate-300">
                        <span className="text-[8.5px] text-emerald-400 font-bold uppercase tracking-wider">Start:</span>
                        <span>
                          {f.first_lat != null && f.first_lon != null
                            ? `${Number(f.first_lat).toFixed(2)}°, ${Number(f.first_lon).toFixed(2)}°`
                            : (f.lat != null && f.lon != null ? `${Number(f.lat).toFixed(2)}°, ${Number(f.lon).toFixed(2)}°` : '—')}
                        </span>
                      </div>
                      <div className="flex items-center gap-1 text-slate-400">
                        <span className="text-[8.5px] text-rose-400 font-bold uppercase tracking-wider">End:</span>
                        <span>
                          {f.last_lat != null && f.last_lon != null
                            ? `${Number(f.last_lat).toFixed(2)}°, ${Number(f.last_lon).toFixed(2)}°`
                            : (f.lat != null && f.lon != null ? `${Number(f.lat).toFixed(2)}°, ${Number(f.lon).toFixed(2)}°` : '—')}
                        </span>
                      </div>
                    </div>
                  </td>
                  <td className={`py-3 px-3 font-medium ${isDark ? 'text-slate-300' : 'text-slate-700'}`}>{f.reg_country}</td>
                  <td className={`py-3 px-3 font-medium ${isDark ? 'text-slate-300' : 'text-slate-700'}`}>{f.current_airspace}</td>
                  <td className="py-3 px-3 font-mono text-[11px]">
                    <div className={isDark ? 'text-slate-200' : 'text-slate-700'}>{f.alt_ft ? `${f.alt_ft.toLocaleString()} ft` : '—'}</div>
                    <div className="text-slate-500 text-[10px]">{f.ground_speed_kts ? `${f.ground_speed_kts} kts` : '—'}</div>
                  </td>
                  <td className="py-3 px-3">
                    <span className="px-2 py-0.5 rounded-md text-[10px] font-bold font-mono border"
                      style={{
                        backgroundColor: (SOURCE_COLORS[f.source] || '#6b7280') + '20',
                        borderColor: (SOURCE_COLORS[f.source] || '#6b7280') + '50',
                        color: SOURCE_COLORS[f.source] || '#9ca3af'
                      }}
                    >
                      {f.source}
                    </span>
                  </td>
                  <td className="py-3 px-3 text-right font-mono text-[10px] text-slate-400">
                    {f.timestamp ? formatDateTime(f.timestamp, undefined, { seconds: true }) : '—'}
                  </td>
                  <td className="py-3 px-3 text-right" onClick={(e) => e.stopPropagation()}>
                    <button
                      onClick={(e) => handleDownloadSingleFlightPdf(f, e)}
                      disabled={downloadingHex === f.hex}
                      className="px-2.5 py-1 rounded-md text-[10px] font-bold border border-blue-500/40 bg-blue-500/15 hover:bg-blue-500 hover:text-white text-blue-400 transition-all cursor-pointer shadow-sm flex items-center gap-1 ml-auto"
                      title="Download individual flight tracking PDF report"
                    >
                      <span>{downloadingHex === f.hex ? '⏳' : '📄'}</span>
                      <span>{downloadingHex === f.hex ? 'PDF…' : 'PDF'}</span>
                    </button>
                  </td>
                </tr>
              ))}
              {(!results?.flights || results.flights.length === 0) && (
                <tr>
                  <td colSpan={12} className="py-12 text-center text-slate-500 text-[12px]">
                    No flight telemetry records matched the active filter criteria.
                  </td>
                </tr>
              )}
            </tbody>
          </table>
        </div>
      </div>
    </div>
  );
}

// ─── Data Health Management System Component ─────────────────────────────────
function DataHealthSection() {
  const { isDark } = useTheme();
  const [data, setData] = useState(null);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState(null);
  const [activeSubTab, setActiveSubTab] = useState('daily'); // 'daily' | 'feeds' | 'stations'
  const [providerFilter, setProviderFilter] = useState('All');
  const [selectedScrapeDay, setSelectedScrapeDay] = useState(null);
  const healthRequestRef = useRef(0);
  const healthAliveRef = useRef(true);
  const [triggeringSync, setTriggeringSync] = useState(false);

  const fetchHealthData = useCallback(async (silent = false) => {
    if (!healthAliveRef.current) return;
    const requestId = ++healthRequestRef.current;
    const current = () => healthAliveRef.current && requestId === healthRequestRef.current;
    if (!silent) setLoading(true);
    setError(null);
    try {
      const res = await api.statistics.getIngestionHealth();
      if (current()) setData(res);
    } catch (e) {
      if (current()) setError(e.message);
    } finally {
      if (current()) setLoading(false);
    }
  }, []);

  useEffect(() => {
    healthAliveRef.current = true;
    let initial = true;
    const stopPolling = startVisiblePolling(() => {
      const silent = !initial;
      initial = false;
      return fetchHealthData(silent);
    }, { intervalMs: 15000 });
    return () => {
      healthAliveRef.current = false;
      healthRequestRef.current += 1;
      stopPolling();
    };
  }, [fetchHealthData]);

  // Re-pulls ingestion health now (ported from upstream's handleSyncNow, using our
  // request-guarded fetchHealthData instead of a bare setTimeout).
  const handleSyncNow = async () => {
    setTriggeringSync(true);
    try {
      await fetchHealthData(true);
    } finally {
      if (healthAliveRef.current) setTriggeringSync(false);
    }
  };

  const bgCard = isDark ? 'bg-[#0d0d18] border-[#16223A]/80' : 'bg-white border-slate-200';

  // Freshness derived from the latest ingested timestamp ("YYYY-MM-DD HH:MM:SS UTC").
  const lastIngestedIso = useMemo(() => {
    const raw = data?.summary?.last_ingested_at;
    if (!raw || typeof raw !== 'string') return null;
    const iso = raw.replace(' UTC', 'Z').replace(' ', 'T');
    return Number.isNaN(Date.parse(iso)) ? null : iso;
  }, [data]);
  const [nowMs, setNowMs] = useState(() => Date.now());
  useEffect(() => { const t = setInterval(() => setNowMs(Date.now()), 1000); return () => clearInterval(t); }, []);
  const lastIngestedAgeSec = lastIngestedIso ? Math.max(0, Math.round((nowMs - Date.parse(lastIngestedIso)) / 1000)) : null;
  const isFresh = lastIngestedAgeSec != null && lastIngestedAgeSec < 300;
  const ageText = (sec) => (sec < 60 ? `${sec} s` : sec < 3600 ? `${Math.floor(sec / 60)} min ${String(sec % 60).padStart(2, '0')} s`
    : `${Math.floor(sec / 3600)} h ${String(Math.floor((sec % 3600) / 60)).padStart(2, '0')} min`);

  // Look up any past day
  const [pickDate, setPickDate] = useState('');
  const [dayInfo, setDayInfo] = useState(null);
  useEffect(() => {
    if (!pickDate) { setDayInfo(null); return undefined; }
    let alive = true;
    setDayInfo({ loading: true });
    api.statistics.getIngestionDay(pickDate)
      .then((r) => { if (alive) setDayInfo(r); })
      .catch((e) => { if (alive) setDayInfo({ error: e.message }); });
    return () => { alive = false; };
  }, [pickDate]);

  const feeds = useMemo(() => {
    if (!data?.feeds) return [];
    if (providerFilter === 'All') return data.feeds;
    return data.feeds.filter(f => f.provider_type === providerFilter);
  }, [data, providerFilter]);

  return (
    <div className="space-y-6">
      {/* ── TOP KPI CARDS ── */}
      <div className="grid grid-cols-1 md:grid-cols-2 lg:grid-cols-4 gap-4">
        {/* Card 1: Daily Ingestion Status */}
        <div className={`p-5 rounded-2xl border ${bgCard} flex flex-col justify-between shadow-2xl`}>
          <div className="space-y-2">
            <div className="flex items-center justify-between">
              <span className="text-[9px] font-black tracking-widest text-slate-400 uppercase">DAILY INGESTION STATUS</span>
              <span className="w-6 h-6 rounded-lg bg-emerald-500/10 border border-emerald-500/20 flex items-center justify-center text-emerald-400 text-xs">
                📅
              </span>
            </div>
            <div className="flex items-center gap-2 pt-1">
              <span className={`w-2.5 h-2.5 rounded-full ${lastIngestedIso ? (isFresh ? 'bg-emerald-400' : 'bg-amber-400') : 'bg-slate-500'}`} />
              <span className={`px-2.5 py-1 rounded-full text-[11px] font-bold border ${lastIngestedIso
                ? (isFresh ? 'bg-emerald-500/15 border-emerald-500/30 text-emerald-400' : 'bg-amber-500/15 border-amber-500/30 text-amber-400')
                : 'bg-slate-500/15 border-slate-500/30 text-slate-400'
                }`}>
                {lastIngestedIso
                  ? `${isFresh ? 'Fresh' : 'Stale'} · last record ${ageText(lastIngestedAgeSec)} ago`
                  : (loading ? 'Loading status' : error ? 'Status unavailable' : 'Status not reported')}
              </span>
            </div>
            <div className="pt-1 flex items-center gap-2 text-[10px] text-slate-400">
              <span className="uppercase tracking-wider font-bold">Check a day</span>
              <DateInput type="date" min={MIN_DB_DATE} max={getTodayDateStr()} value={pickDate} onChange={(e) => setPickDate(e.target.value)}
                style={{ colorScheme: isDark ? 'dark' : 'light' }}
                className={`w-36 px-2 py-1 rounded-lg text-[11px] border focus:outline-none focus:border-purple-500 ${isDark ? 'bg-slate-900 border-[#16223A] text-white' : 'bg-white border-slate-300 text-slate-900'}`} />
              {pickDate && <button type="button" onClick={() => setPickDate('')} className="text-slate-500 hover:text-white">✕</button>}
            </div>
            {dayInfo && (
              <div className="text-[11px] font-mono text-slate-300">
                {dayInfo.loading ? 'Loading…' : dayInfo.error ? dayInfo.error : !dayInfo.found ? 'No ingestion recorded for this day'
                  : `${dayInfo.records_ingested.toLocaleString()} records · ${dayInfo.unique_hexes.toLocaleString()} aircraft · ADSB ${dayInfo.adsb.toLocaleString()} / FR24 ${dayInfo.fr24.toLocaleString()} / OpenSky ${dayInfo.opensky.toLocaleString()}${dayInfo.last_sync ? ` · last ${dayInfo.last_sync}` : ''}`}
              </div>
            )}
          </div>
          <div className="mt-4 pt-3 border-t border-[#16223A]/60 flex items-center justify-between text-[11px] text-slate-400 font-mono">
            <span>{data?.daily_history?.length ?? '—'} days reported</span>
            <span className="text-slate-400 font-bold">{data?.summary?.today_status || 'Today: status unavailable'}</span>
          </div>
        </div>

        {/* Card 2: Total History Records */}
        <div className={`p-5 rounded-2xl border ${bgCard} flex flex-col justify-between shadow-2xl`}>
          <div className="space-y-2">
            <div className="flex items-center justify-between">
              <span className="text-[9px] font-black tracking-widest text-slate-400 uppercase">ADSB History Records</span>
              <span className="w-6 h-6 rounded-lg bg-blue-500/10 border border-blue-500/20 flex items-center justify-center text-blue-400 text-xs">
                <svg width="11" height="11" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2"><ellipse cx="12" cy="5" rx="9" ry="3" /><path d="M21 12c0 1.66-4 3-9 3s-9-1.34-9-3" /><path d="M3 5v14c0 1.66 4 3 9 3s9-1.34 9-3V5" /></svg>
              </span>
            </div>
            <div className="flex items-baseline gap-2 pt-1">
              <span className="text-2xl font-mono font-black text-blue-300">
                {data?.summary?.total_history_records?.toLocaleString() || '—'}
              </span>
            </div>
            <div className="text-[10px] text-slate-500 font-mono">Rows in tactical_flight_history</div>
          </div>
          <div className="mt-4 pt-3 border-t border-[#16223A]/60 text-[10px] text-slate-400 font-mono truncate">
            ShaktiDB · ADS-B Exchange · FR24 · OpenSky
          </div>
        </div>

        {/* Card 3: Live Tactical Flights */}
        <div className={`p-5 rounded-2xl border ${bgCard} flex flex-col justify-between shadow-2xl`}>
          <div className="space-y-2">
            <div className="flex items-center justify-between">
              <span className="text-[9px] font-black tracking-widest text-slate-400 uppercase">Live Tactical Flights</span>
              <span className="w-6 h-6 rounded-lg bg-purple-500/10 border border-purple-500/20 flex items-center justify-center text-purple-400 text-xs">
                <svg width="11" height="11" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2"><path d="M17.5 5.5L22 2l-3 7.5" /><path d="M6.5 5.5L2 2l3 7.5" /><path d="M12 22v-7" /><path d="M12 15a7 7 0 0 0 0-14 7 7 0 0 0 0 14" /></svg>
              </span>
            </div>
            <div className="flex items-baseline gap-2 pt-1">
              <span className="text-3xl font-mono font-black text-purple-300">
                {data?.summary?.live_aircraft_count?.toLocaleString() || '—'}
              </span>
            </div>
            <div className="text-[10px] text-slate-500 font-mono">Active in tactical_flights</div>
          </div>
          <div className="mt-4 pt-3 border-t border-[#16223A]/60 text-[10px] text-slate-400 font-mono truncate">
            Real-time transponder state · ADS-B + Mode-S
          </div>
        </div>

        {/* Card 4: Last Ingested At */}
        <div className={`p-5 rounded-2xl border ${bgCard} flex flex-col justify-between shadow-2xl`}>
          <div className="space-y-2">
            <div className="flex items-center justify-between">
              <span className="text-[9px] font-black tracking-widest text-slate-400 uppercase">LAST INGESTED AT</span>
              <span className="w-6 h-6 rounded-lg bg-amber-500/10 border border-amber-500/20 flex items-center justify-center text-amber-400 text-xs">
                ⚡
              </span>
            </div>
            <div className="pt-1">
              <span className={`text-xl font-mono font-bold block truncate ${isDark ? 'text-slate-200' : 'text-slate-800'}`}>
                {lastIngestedIso ? formatDateTime(lastIngestedIso, undefined, { seconds: true }) : (data?.summary?.last_ingested_at || 'Not reported')}
              </span>
            </div>
          </div>
          <div className="mt-4 pt-3 border-t border-[#16223A]/60 text-[10px] text-slate-400 font-mono">
            Automated ADS-B Telemetry Batches
          </div>
        </div>
      </div>

      {/* ── TOOLBAR & TAB SWITCHER ── */}
      <div className={`p-4 rounded-2xl border ${bgCard} flex items-center justify-between flex-wrap gap-4`}>
        <div className="flex items-center gap-2">
          <button
            onClick={() => setActiveSubTab('daily')}
            className={`px-4 py-2 rounded-xl text-[11px] font-bold transition-all flex items-center gap-2 ${activeSubTab === 'daily'
              ? 'bg-emerald-600 text-white shadow-lg shadow-emerald-500/30'
              : (isDark ? 'bg-slate-900 border border-[#16223A] text-slate-400 hover:text-white' : 'bg-white border border-slate-200 text-slate-500 hover:text-slate-900')
              }`}
          >
            <span>📅</span> ADS-B INGESTION STATUS BY DAY (7)
          </button>

          <button
            onClick={() => setActiveSubTab('feeds')}
            className={`px-4 py-2 rounded-xl text-[11px] font-bold transition-all flex items-center gap-2 ${activeSubTab === 'feeds'
              ? 'bg-emerald-600 text-white shadow-lg shadow-emerald-500/30'
              : (isDark ? 'bg-slate-900 border border-[#16223A] text-slate-400 hover:text-white' : 'bg-white border border-slate-200 text-slate-500 hover:text-slate-900')
              }`}
          >
            <span>📡</span> ADS-B INTELLIGENCE DATA FEED ({data?.feeds?.length ?? '—'})
          </button>

          <button
            onClick={() => setActiveSubTab('stations')}
            className={`px-4 py-2 rounded-xl text-[11px] font-bold transition-all flex items-center gap-2 ${activeSubTab === 'stations'
              ? 'bg-emerald-600 text-white shadow-lg shadow-emerald-500/30'
              : (isDark ? 'bg-slate-900 border border-[#16223A] text-slate-400 hover:text-white' : 'bg-white border border-slate-200 text-slate-500 hover:text-slate-900')
              }`}
          >
            <span>🌐</span> ADS-B STATIONS &amp; RECEIVERS
          </button>
        </div>

        <div className="flex items-center gap-2">
          <button
            onClick={() => fetchHealthData()}
            className="px-4 py-2 rounded-xl bg-emerald-600 hover:bg-emerald-500 text-white font-bold text-[11px] flex items-center gap-2 shadow-lg shadow-emerald-500/20 transition-all disabled:opacity-50"
          >
            <span>↻</span> Refresh health status
          </button>

          <button
            onClick={() => fetchHealthData()}
            className={`px-3 py-2 rounded-xl border font-bold text-[11px] transition-all ${isDark ? 'border-[#16223A] text-slate-400 hover:text-white' : 'border-slate-300 text-slate-500 hover:text-slate-900'}`}
          >
            🔄 Refresh status
          </button>
        </div>
      </div>

      {/* ── TAB CONTENT 1: DAILY ADS-B INGESTION PIPELINE STATUS TABLE ── */}
      {activeSubTab === 'daily' && (
        <div className={`p-6 rounded-2xl border ${bgCard} space-y-4`}>
          <div className={`flex items-center justify-between border-b pb-4 ${isDark ? 'border-[#16223A]/80' : 'border-slate-200'}`}>
            <div>
              <h3 className={`text-[13px] font-black tracking-wider uppercase flex items-center gap-2 ${isDark ? 'text-white' : 'text-slate-900'}`}>
                <span>📅</span> DAILY ADS-B INGESTION PIPELINE STATUS
              </h3>
              <p className="text-[11px] text-slate-400 mt-0.5">
                Review daily ADS-B ingestion health, record throughput, transponder breakdown, and telemetry synchronization
              </p>
            </div>
            <button
              onClick={() => fetchHealthData()}
              className={`px-3.5 py-1.5 rounded-xl border font-bold text-[11px] flex items-center gap-1.5 transition-all ${isDark ? 'border-[#16223A] bg-slate-900 text-slate-300 hover:text-white' : 'border-slate-300 bg-white text-slate-500 hover:text-slate-900'}`}
            >
              🔄 Refresh health status
            </button>
          </div>

          <div className="overflow-x-auto">
            <table className="w-full text-left border-collapse text-[12px]">
              <thead>
                <tr className={`border-b text-[9px] uppercase font-bold tracking-widest ${isDark ? 'border-[#16223A] text-slate-500 bg-slate-950/40' : 'border-slate-200 text-slate-400 bg-slate-50'}`}>
                  <th className="py-3.5 px-3">DATE / DAY</th>
                  <th className="py-3.5 px-3">INGESTION STATUS</th>
                  <th className="py-3.5 px-3">RECORDS INGESTED</th>
                  <th className="py-3.5 px-3">UNIQUE TRANSPONDERS</th>
                  <th className="py-3.5 px-3">ADS-B SOURCE BREAKDOWN</th>
                  <th className="py-3.5 px-3">DURATION &amp; VOLUME</th>
                  <th className="py-3.5 px-3">LAST SYNC</th>
                  <th className="py-3.5 px-3 text-right">ACTION</th>
                </tr>
              </thead>
              <tbody className={`divide-y ${isDark ? 'divide-slate-800/40 text-slate-300' : 'divide-slate-200 text-slate-600'}`}>
                {(data?.daily_history || []).map((row, idx) => (
                  <tr key={row.id || row.date || idx} className={`transition-colors ${isDark ? 'hover:bg-slate-900/40' : 'hover:bg-slate-50'}`}>
                    <td className={`py-4 px-3 font-mono font-bold ${isDark ? 'text-slate-200' : 'text-slate-700'}`}>
                      <div className="flex items-center gap-2">
                        <span>📅</span>
                        <div>
                          <div className={`font-bold ${isDark ? 'text-white' : 'text-slate-900'}`}>{row.date}</div>
                          <div className="text-[10px] text-slate-500 font-normal">
                            {row.day_label || ''}
                          </div>
                        </div>
                      </div>
                    </td>
                    <td className="py-4 px-3">
                      <span className={`px-3 py-1 rounded-full text-[10px] font-bold border flex items-center gap-1.5 w-fit ${String(row.status || '').toLowerCase().includes('active')
                        ? 'bg-emerald-500/15 border-emerald-500/30 text-emerald-400'
                        : 'bg-blue-500/15 border-blue-500/30 text-blue-400'
                        }`}>
                        <span>{row.status ? (String(row.status).toLowerCase().includes('active') ? '🟢' : '✓') : '·'}</span>
                        {row.status || 'Not reported'}
                      </span>
                    </td>
                    <td className="py-4 px-3 font-mono font-black text-white">
                      {row.records_ingested?.toLocaleString() ?? '—'} <span className="text-[10px] font-normal text-slate-500">records</span>
                    </td>
                    <td className="py-4 px-3 font-mono font-black text-purple-300">
                      {row.unique_hexes ?? '—'} <span className="text-[10px] font-normal text-slate-500">hexes</span>
                    </td>
                    <td className="py-4 px-3">
                      <div className="flex items-center gap-1.5 flex-wrap">
                        {row.adsb != null && <span>ADS-B: {row.adsb}</span>}
                        {row.fr24 != null && <span>FR24: {row.fr24}</span>}
                        {row.modes != null && <span>Mode-S: {row.modes}</span>}
                        {row.adsb == null && row.fr24 == null && row.modes == null && <span className="text-slate-500">Not reported</span>}
                      </div>
                    </td>
                    <td className="py-4 px-3 font-mono text-[11px]">
                      <div className={isDark ? 'text-slate-200' : 'text-slate-700'}>{row.duration_volume?.split('|')[0] || '—'}</div>
                      <div className="text-[10px] text-slate-500">{row.duration_volume?.split('|')[1] || ''}</div>
                    </td>
                    <td className={`py-4 px-3 font-mono text-[11px] ${isDark ? 'text-slate-300' : 'text-slate-700'}`}>
                      {row.last_sync || '—'}
                    </td>
                    <td className="py-4 px-3 text-right">
                      <button
                        onClick={() => setSelectedScrapeDay(row)}
                        className={`px-3 py-1.5 text-[11px] font-bold rounded-lg border transition-all cursor-pointer ${isDark ? 'border-[#16223A] text-slate-300 hover:text-white hover:border-slate-600' : 'border-slate-300 text-slate-600 hover:text-slate-900 hover:border-slate-400'}`}
                      >
                        View Scrapes &gt;
                      </button>
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        </div>
      )}

      {/* ── TAB CONTENT 2: ADS-B FEEDS MONITOR TABLE ── */}
      {activeSubTab === 'feeds' && (
        <div className={`p-6 rounded-2xl border ${bgCard} space-y-4`}>
          <div className={`flex items-center justify-between flex-wrap gap-4 border-b pb-4 ${isDark ? 'border-[#16223A]/80' : 'border-slate-200'}`}>
            <div>
              <h3 className={`text-[13px] font-black tracking-wider uppercase flex items-center gap-2 ${isDark ? 'text-white' : 'text-slate-900'}`}>
                <span>📡</span> ADS-B INTELLIGENCE DATA FEED MONITOR
              </h3>
              <p className="text-[11px] text-slate-400 mt-0.5">
                Real-time operational status for ADS-B feeds, transponder endpoints, and live telemetry ingestion pipelines.
              </p>
            </div>

            {/* Provider Filter Chips */}
            <div className="flex items-center gap-1.5 flex-wrap">
              {['All', 'Subscription API', 'OpenSource API', 'Web Scraper', 'Database Pipeline'].map(type => (
                <button
                  key={type}
                  onClick={() => setProviderFilter(type)}
                  className={`px-3 py-1 rounded-lg text-[10px] font-bold border transition-all ${providerFilter === type
                    ? 'bg-purple-600/30 border-purple-500 text-purple-200'
                    : (isDark ? 'bg-slate-900 border-[#16223A] text-slate-400 hover:text-slate-200' : 'bg-white border-slate-300 text-slate-500 hover:text-slate-800')
                    }`}
                >
                  {type}
                </button>
              ))}
            </div>
          </div>

          <div className="overflow-x-auto">
            <table className="w-full text-left border-collapse text-[12px]">
              <thead>
                <tr className={`border-b text-[9px] uppercase font-bold tracking-widest ${isDark ? 'border-[#16223A] text-slate-500 bg-slate-950/40' : 'border-slate-200 text-slate-400 bg-slate-50'}`}>
                  <th className="py-3.5 px-3">Feed / Provider Name</th>
                  <th className="py-3.5 px-3">Type</th>
                  <th className="py-3.5 px-3">Category</th>
                  <th className="py-3.5 px-3">Status</th>
                  <th className="py-3.5 px-3">Ingestion Rate</th>
                  <th className="py-3.5 px-3">Latency</th>
                  <th className="py-3.5 px-3">Health Score</th>
                  <th className="py-3.5 px-3">Last Ingested Date &amp; Time</th>
                  <th className="py-3.5 px-3 text-right">Actions</th>
                </tr>
              </thead>
              <tbody className={`divide-y ${isDark ? 'divide-slate-800/40 text-slate-300' : 'divide-slate-200 text-slate-600'}`}>
                {feeds.map((feed) => {
                  const isOnline = feed.status === 'online';
                  const isStopped = feed.status === 'stopped' || feed.status === 'failed';
                  return (
                    <tr key={feed.id} className={`transition-colors ${isDark ? 'hover:bg-slate-900/40' : 'hover:bg-slate-50'}`}>
                      <td className="py-3.5 px-3">
                        <div className={`font-bold text-[13px] ${isDark ? 'text-white' : 'text-slate-900'}`}>{feed.name}</div>
                        <div className="text-[10px] text-slate-500 font-mono mt-0.5">{feed.description}</div>
                      </td>
                      <td className="py-3.5 px-3">
                        <span className={`px-2.5 py-1 rounded-md text-[10px] font-bold font-mono border ${feed.provider_type === 'Subscription API'
                          ? 'bg-blue-500/10 text-blue-400 border-blue-500/30'
                          : feed.provider_type === 'OpenSource API'
                            ? 'bg-emerald-500/10 text-emerald-400 border-emerald-500/30'
                            : feed.provider_type === 'Web Scraper'
                              ? 'bg-purple-500/10 text-purple-400 border-purple-500/30'
                              : 'bg-amber-500/10 text-amber-400 border-amber-500/30'
                          }`}>
                          {feed.provider_type}
                        </span>
                      </td>
                      <td className="py-3.5 px-3 text-slate-400 font-medium text-[11px]">
                        {feed.category}
                      </td>
                      <td className="py-3.5 px-3">
                        <span className={`px-2.5 py-1 rounded-full text-[10px] font-bold flex items-center gap-1.5 w-fit border ${isOnline
                          ? 'bg-emerald-500/15 border-emerald-500/30 text-emerald-400'
                          : isStopped
                            ? 'bg-red-500/15 border-red-500/30 text-red-400'
                            : 'bg-blue-500/15 border-blue-500/30 text-blue-400'
                          }`}>
                          <span className={`w-1.5 h-1.5 rounded-full ${isOnline ? 'bg-emerald-400 animate-pulse' : isStopped ? 'bg-red-500' : 'bg-blue-400'}`} />
                          {isOnline ? 'ONLINE' : isStopped ? 'STOPPED' : 'SYNCING'}
                        </span>
                      </td>
                      <td className={`py-3.5 px-3 font-mono font-bold ${isDark ? 'text-slate-200' : 'text-slate-700'}`}>
                        {feed.records_per_min?.toLocaleString()} <span className="text-[9px] text-slate-500">pings/min</span>
                      </td>
                      <td className="py-3.5 px-3 font-mono text-slate-400">
                        {feed.latency}
                      </td>
                      <td className="py-3.5 px-3">
                        <div className="flex items-center gap-2">
                          <div className={`w-16 h-1.5 rounded-full overflow-hidden ${isDark ? 'bg-slate-900' : 'bg-slate-200'}`}>
                            <div className="h-full rounded-full bg-emerald-500" style={{ width: `${feed.health_score}%` }} />
                          </div>
                          <span className="font-mono text-[10px] font-bold text-emerald-400">{feed.health_score}%</span>
                        </div>
                      </td>
                      <td className={`py-3.5 px-3 font-mono text-[11px] ${isDark ? 'text-slate-300' : 'text-slate-700'}`}>
                        {formatDateTime(feed.last_ingested_at, undefined, { seconds: true })}
                      </td>
                      <td className="py-3.5 px-3 text-right">
                        <div className="flex items-center justify-end gap-2">
                          <button
                            onClick={() => setSelectedScrapeDay(feed)}
                            className="px-2.5 py-1 text-[10px] font-bold rounded-lg border border-purple-500/30 text-purple-300 hover:bg-purple-500/10 transition-all cursor-pointer"
                          >
                            View Scrapes &gt;
                          </button>
                          <button
                            onClick={handleSyncNow}
                            disabled={triggeringSync}
                            className={`px-2 py-1 text-[10px] font-bold rounded-lg border transition-all cursor-pointer ${isDark ? 'border-[#16223A] text-slate-400 hover:text-white' : 'border-slate-300 text-slate-500 hover:text-slate-900'}`}
                          >
                            Refresh
                          </button>
                        </div>
                      </td>
                    </tr>
                  );
                })}
              </tbody>
            </table>
          </div>
        </div>
      )}

      {/* ── TAB CONTENT 3: ADS-B STATIONS & RECEIVERS ── */}
      {activeSubTab === 'stations' && (
        <div className={`p-6 rounded-2xl border ${bgCard} space-y-4`}>
          <div className={`flex items-center justify-between border-b pb-4 ${isDark ? 'border-[#16223A]/80' : 'border-slate-200'}`}>
            <div>
              <h3 className={`text-[13px] font-black tracking-wider uppercase flex items-center gap-2 ${isDark ? 'text-white' : 'text-slate-900'}`}>
                <span>🌐</span> ADS-B STATIONS &amp; RECEIVER NETWORK
              </h3>
              <p className="text-[11px] text-slate-400 mt-0.5">
                Inspect ground receiver distribution, signal coverage range, antenna uptime, and transponder packet throughput.
              </p>
            </div>
            <div className="flex items-center gap-2">
              <span className="px-3 py-1 rounded-full text-[10px] font-mono font-bold bg-purple-500/10 text-purple-400 border border-purple-500/20">
                Network status: {data ? 'reported' : 'unavailable'}
              </span>
            </div>
          </div>

          <div className="grid grid-cols-1 md:grid-cols-3 gap-4 pt-2">
            <div className={`p-4 rounded-xl border space-y-2 ${isDark ? 'border-[#16223A] bg-slate-950/40' : 'border-slate-200 bg-slate-50'}`}>
              <span className="text-[9px] font-black tracking-widest text-slate-500 uppercase">Active Ground Stations</span>
              <div className="text-2xl font-mono font-black text-purple-400">—</div>
              <p className="text-[10px] text-slate-500">Station count is not reported by the available health endpoint.</p>
            </div>

            <div className={`p-4 rounded-xl border space-y-2 ${isDark ? 'border-[#16223A] bg-slate-950/40' : 'border-slate-200 bg-slate-50'}`}>
              <span className="text-[9px] font-black tracking-widest text-slate-500 uppercase">Total Transponders Tracked</span>
              <div className="text-2xl font-mono font-black text-emerald-400">
                {data?.summary?.total_history_records?.toLocaleString() || '—'}
              </div>
              <p className="text-[10px] text-slate-500">Count from the ingestion health response, when available.</p>
            </div>

            <div className={`p-4 rounded-xl border space-y-2 ${isDark ? 'border-[#16223A] bg-slate-950/40' : 'border-slate-200 bg-slate-50'}`}>
              <span className="text-[9px] font-black tracking-widest text-slate-500 uppercase">Average Latency</span>
              <div className="text-2xl font-mono font-black text-blue-400">—</div>
              <p className="text-[10px] text-slate-500">Latency is not reported by the available health endpoint.</p>
            </div>
          </div>
        </div>
      )}

      {/* ── MODAL: VIEW SCRAPES DETAIL ── */}
      {selectedScrapeDay && (
        <div className="fixed inset-0 z-50 bg-black/80 backdrop-blur-md flex items-center justify-center p-4">
          <div className={`max-w-2xl w-full p-6 rounded-2xl border ${bgCard} space-y-4 shadow-2xl animate-in fade-in zoom-in-95 duration-200`}>
            <div className={`flex items-center justify-between border-b pb-3 ${isDark ? 'border-[#16223A]' : 'border-slate-200'}`}>
              <h3 className={`text-[14px] font-black uppercase flex items-center gap-2 ${isDark ? 'text-white' : 'text-slate-900'}`}>
                <span>📄</span> Ingestion Scrape Details ({selectedScrapeDay.date || selectedScrapeDay.name})
              </h3>
              <button
                onClick={() => setSelectedScrapeDay(null)}
                className={`w-7 h-7 rounded-lg border font-bold flex items-center justify-center cursor-pointer ${isDark ? 'bg-slate-900 border-[#16223A] text-slate-400 hover:text-white' : 'bg-white border-slate-300 text-slate-500 hover:text-slate-900'}`}
              >
                ✕
              </button>
            </div>

            <div className="space-y-3 text-[12px]">
              <div className={`grid grid-cols-2 gap-3 p-3 rounded-xl border font-mono ${isDark ? 'bg-slate-950/60 border-[#16223A]' : 'bg-slate-50 border-slate-200'}`}>
                <div>Status: <span className="text-emerald-400 font-bold">{selectedScrapeDay.status || 'Not reported'}</span></div>
                <div>Records: <span className="text-purple-300 font-bold">{selectedScrapeDay.records_ingested ?? selectedScrapeDay.records_per_min ?? 'Not reported'}</span></div>
                <div>Source Breakdown: <span className="text-blue-400 font-bold">{selectedScrapeDay.provider_type || 'Not reported'}</span></div>
                <div>Duration: <span className="text-amber-300 font-bold">{selectedScrapeDay.duration_volume || 'Not reported'}</span></div>
              </div>

              <div className={`p-3 rounded-xl border font-mono text-[11px] max-h-48 overflow-y-auto ${isDark ? 'bg-slate-950/80 border-[#16223A] text-slate-300' : 'bg-slate-50 border-slate-200 text-slate-600'}`}>
                <div className="text-slate-500 mb-1">// Ingestion Log Snapshot</div>
                {Array.isArray(selectedScrapeDay.logs) && selectedScrapeDay.logs.length
                  ? selectedScrapeDay.logs.map((entry, index) => <div key={index}>{String(entry)}</div>)
                  : <div>Log details are not reported for this record.</div>}
              </div>
            </div>

            <div className="flex justify-end pt-2">
              <button
                onClick={() => setSelectedScrapeDay(null)}
                className="px-4 py-2 rounded-xl bg-purple-600 hover:bg-purple-500 text-white font-bold text-[12px] cursor-pointer"
              >
                Close Inspector
              </button>
            </div>
          </div>
        </div>
      )}
    </div>
  );
}

// ─── Main Statistics Page Component ─────────────────────────────
export default function Statistics() {
  const { isDark } = useTheme();
  const [mainTab, setMainTab] = useState('surveillance'); // 'surveillance' | 'data_health'

  return (
    <div className="h-full overflow-y-auto" style={{ background: isDark ? '#08080f' : '#f8f9fb' }}>
      <div className="max-w-screen-2xl mx-auto px-6 py-6 space-y-8">

        {/* ── Page header ── */}
        <div className="flex items-start justify-between flex-wrap gap-4">
          <div>
            <div className="flex items-center gap-3 mb-1">
              <div className="w-8 h-8 rounded-xl bg-purple-600/10 border border-purple-500/20 flex items-center justify-center">
                <svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="#a855f7" strokeWidth="2">
                  <circle cx="12" cy="12" r="10" /><line x1="2" y1="12" x2="22" y2="12" />
                  <path d="M12 2a15.3 15.3 0 0 1 4 10 15.3 15.3 0 0 1-4 10 15.3 15.3 0 0 1 4-10 15.3 15.3 0 0 1 4-10z" />
                </svg>
              </div>
              <h1 className="text-[20px] font-black tracking-tight" style={{ color: isDark ? '#fff' : '#0f172a' }}>
                STATISTICS &amp; DATA HEALTH SYSTEM
              </h1>
            </div>
            <p className="text-[11px] text-slate-500 ml-11">
              Comprehensive flight data analytics · Movement Filters · Data Ingestion &amp; Scraper Health System
            </p>
          </div>

          {/* Top Tab Switcher */}
          <div className={`flex items-center gap-2 p-1.5 rounded-2xl border shadow-xl ${isDark ? 'bg-slate-900/80 border-[#16223A]' : 'bg-white border-slate-200'}`}>
            <button
              onClick={() => setMainTab('surveillance')}
              className={`px-4 py-2 rounded-xl text-[11px] font-black tracking-wider uppercase transition-all flex items-center gap-2 cursor-pointer ${mainTab === 'surveillance'
                ? 'bg-purple-600 text-white shadow-lg shadow-purple-500/30'
                : (isDark ? 'text-slate-400 hover:text-white' : 'text-slate-500 hover:text-slate-900')
                }`}
            >
              <span>🌍</span> Movement Surveillance &amp; Filters
            </button>

            <button
              onClick={() => setMainTab('data_health')}
              className={`px-4 py-2 rounded-xl text-[11px] font-black tracking-wider uppercase transition-all flex items-center gap-2 cursor-pointer ${mainTab === 'data_health'
                ? 'bg-emerald-600 text-white shadow-lg shadow-emerald-500/30'
                : (isDark ? 'text-slate-400 hover:text-white' : 'text-slate-500 hover:text-slate-900')
                }`}
            >
              <svg width="12" height="12" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2.5"><path d="M22 12h-4l-3 9L9 3l-3 9H2" /></svg>
              ADSB Data Health &amp; Pipeline
            </button>
          </div>
        </div>

        {/* ── TAB CONTENT RENDERING ── */}
        {mainTab === 'surveillance' ? (
          <CountryFilterSection />
        ) : (
          <DataHealthSection />
        )}

        <div className="pb-4" />
      </div>
    </div>
  );
}
