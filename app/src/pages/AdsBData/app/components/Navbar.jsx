import { adsbPath } from '../routes'
import { useState, useEffect, useRef } from 'react';
import PlaneIcon from './ui/PlaneIcon';
import { useTheme } from '../context/ThemeContext';
import { Link, useLocation, useNavigate } from 'react-router-dom';
import { useFlight } from '../context/FlightContext';
import { pinAlert } from '../lib/alertPins';
import { api } from '../lib/api';
import { startVisiblePolling } from '../../../../lib/visiblePollingLoop';
import { formatDateTime, formatTime } from '../../../../lib/dateFormat'

function SunIcon() {
  return (
    <svg width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round">
      <circle cx="12" cy="12" r="5" />
      <line x1="12" y1="1" x2="12" y2="3" /><line x1="12" y1="21" x2="12" y2="23" />
      <line x1="4.22" y1="4.22" x2="5.64" y2="5.64" /><line x1="18.36" y1="18.36" x2="19.78" y2="19.78" />
      <line x1="1" y1="12" x2="3" y2="12" /><line x1="21" y1="12" x2="23" y2="12" />
      <line x1="4.22" y1="19.78" x2="5.64" y2="18.36" /><line x1="18.36" y1="5.64" x2="19.78" y2="4.22" />
    </svg>
  );
}

function MoonIcon() {
  return (
    <svg width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round">
      <path d="M21 12.79A9 9 0 1 1 11.21 3 7 7 0 0 0 21 12.79z" />
    </svg>
  );
}

function BellIcon({ className }) {
  return (
    <svg className={className} width="20" height="20" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2.2" strokeLinecap="round" strokeLinejoin="round">
      <path d="M18 8A6 6 0 0 0 6 8c0 7-3 9-3 9h18s-3-2-3-9" />
      <path d="M13.73 21a2 2 0 0 1-3.46 0" />
    </svg>
  );
}

function CloseIcon() {
  return (
    <svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2.5" strokeLinecap="round" strokeLinejoin="round">
      <line x1="18" y1="6" x2="6" y2="18" />
      <line x1="6" y1="6" x2="18" y2="18" />
    </svg>
  );
}

const alertReadStorageKey = (user) => `read_alert_keys_${encodeURIComponent(user?.id || user?.email || 'signed-out')}`;
const alertToastStorageKey = (user) => `alert_toasts_disabled_${encodeURIComponent(user?.id || user?.email || 'signed-out')}`;


export default function Navbar({ currentUser, onLogout }) {
  const { isDark, toggleTheme } = useTheme();
  const location = useLocation();
  const navigate = useNavigate();
  const { selectFlight } = useFlight();

  const [anomalies, setAnomalies] = useState([]);
  const readStorageKey = alertReadStorageKey(currentUser);
  const activeAccountKeyRef = useRef(readStorageKey);
  activeAccountKeyRef.current = readStorageKey;
  const alertRequestRef = useRef(0);
  const [readAlertKeys, setReadAlertKeys] = useState(() => {
    try {
      return new Set(JSON.parse(localStorage.getItem(alertReadStorageKey(currentUser)) || '[]'));
    } catch (e) {
      return new Set();
    }
  });
  const [activeToasts, setActiveToasts] = useState([]);
  const notifiedAlertKeys = useRef(new Set());
  const [dropdownOpen, setDropdownOpen] = useState(false);
  const [drawerSearch, setDrawerSearch] = useState('');
  const dropdownRef = useRef(null);

  const toastPreferenceKey = alertToastStorageKey(currentUser);
  const [toastsDisabled, setToastsDisabled] = useState(() => localStorage.getItem(alertToastStorageKey(currentUser)) === 'true');

  const toastsDisabledRef = useRef(toastsDisabled);

  const mountTimeRef = useRef(new Date());

  useEffect(() => {
    try {
      setReadAlertKeys(new Set(JSON.parse(localStorage.getItem(readStorageKey) || '[]')));
    } catch {
      setReadAlertKeys(new Set());
    }
    setAnomalies([]);
    setActiveToasts([]);
    const disabled = localStorage.getItem(toastPreferenceKey) === 'true';
    toastsDisabledRef.current = disabled;
    setToastsDisabled(disabled);
    mountTimeRef.current = new Date();
    notifiedAlertKeys.current.clear();
  }, [readStorageKey, toastPreferenceKey]);

  useEffect(() => {
    const timers = activeToasts.map(toast => setTimeout(() => {
      setActiveToasts(curr => curr.filter(item => item.id !== toast.id));
    }, 8000));
    return () => timers.forEach(clearTimeout);
  }, [activeToasts]);

  useEffect(() => {
    function handleClickOutside(event) {
      if (dropdownRef.current && !dropdownRef.current.contains(event.target)) {
        setDropdownOpen(false);
      }
    }
    document.addEventListener('mousedown', handleClickOutside);
    return () => document.removeEventListener('mousedown', handleClickOutside);
  }, []);

  // Latest read keys for the poll, without restarting it on every mark-read.
  const readAlertKeysRef = useRef(readAlertKeys);
  useEffect(() => { readAlertKeysRef.current = readAlertKeys; }, [readAlertKeys]);

  useEffect(() => {
    if (!currentUser) return;
    let disposed = false;

    const fetchAlerts = async () => {
      const requestId = ++alertRequestRef.current;
      const requestIsCurrent = () => !disposed && activeAccountKeyRef.current === readStorageKey && requestId === alertRequestRef.current;
      try {
        let data = await api.anomalies.getAll(null, 168);
        if (!requestIsCurrent()) return;
        if (!data || data.length === 0) {
          data = await api.anomalies.getAll(null, 720);
        }
        if (!requestIsCurrent()) return;
        const getAlertKey = (item) => {
          if (!item) return '';
          return `${item.hex || item.callsign || ''}_${item.anomaly_type || ''}`.toLowerCase();
        };

        const newToasts = [];
        data.forEach(item => {
          const key = getAlertKey(item);
          const isAfterMount = new Date(item.detected_at) >= mountTimeRef.current;
          if (isAfterMount && !readAlertKeysRef.current.has(key) && !notifiedAlertKeys.current.has(key)) {
            notifiedAlertKeys.current.add(key);
            newToasts.push({ id: key, hex: item.hex, callsign: item.callsign || 'N/A', type: item.anomaly_type,
              desc: item.description, severity: item.severity_level, time: item.detected_at });
          }
        });
        if (newToasts.length && !toastsDisabledRef.current) {
          const PRIORITY = { critical: 0, high: 1, medium: 2, low: 3 };
          const sorted = newToasts.sort((a, b) => (PRIORITY[a.severity] ?? 9) - (PRIORITY[b.severity] ?? 9));
          setActiveToasts(curr => requestIsCurrent() ? [...curr, ...sorted].slice(-3) : curr);
        }

        const seenKeys = new Set();
        const deduplicatedData = [];
        for (const item of (data || [])) {
          const k = getAlertKey(item);
          if (!seenKeys.has(k)) {
            seenKeys.add(k);
            deduplicatedData.push(item);
          }
        }
        setAnomalies(curr => requestIsCurrent() ? deduplicatedData : curr);
      } catch (e) {
        if (!requestIsCurrent()) return;
        console.error('Failed fetching alerts:', e);
      }
    };

    const stopPolling = startVisiblePolling(fetchAlerts, { intervalMs: 10000 });
    return () => {
      disposed = true;
      stopPolling();
    };
  }, [currentUser, readStorageKey]);

  const getAlertKey = (item) => {
    if (!item) return '';
    return `${item.hex || item.callsign || ''}_${item.anomaly_type || ''}`.toLowerCase();
  };

  const unreadAlerts = anomalies.filter(a => {
    const key = getAlertKey(a);
    return !readAlertKeys.has(key);
  });
  
  const unreadCount = unreadAlerts.length;
  const hasCritical = unreadAlerts.some(a => a.severity_level === 'critical');

  const markAsRead = (a) => {
    const key = getAlertKey(a);
    const updated = new Set(readAlertKeys);
    updated.add(key);
    const bounded = new Set([...updated].slice(-500));
    setReadAlertKeys(bounded);
    localStorage.setItem(readStorageKey, JSON.stringify([...bounded]));
  };

  const markAllAsRead = () => {
    const updated = new Set(readAlertKeys);
    anomalies.forEach(a => {
      const key = getAlertKey(a);
      updated.add(key);
    });
    const bounded = new Set([...updated].slice(-500));
    setReadAlertKeys(bounded);
    localStorage.setItem(readStorageKey, JSON.stringify([...bounded]));
  };

  const handleAlertClick = (anomalyOrHex) => {
    if (!anomalyOrHex) return;
    setDropdownOpen(false);

    const hex = typeof anomalyOrHex === 'object' ? (anomalyOrHex.hex || anomalyOrHex.callsign) : anomalyOrHex;
    // Anomaly rows carry their position as detected_lat/lon; live rows as lat/lon.
    // No position stays null -- never a made-up location (audit AH5).
    const posLat = typeof anomalyOrHex === 'object' ? (anomalyOrHex.detected_lat ?? anomalyOrHex.lat) : null;
    const posLon = typeof anomalyOrHex === 'object' ? (anomalyOrHex.detected_lon ?? anomalyOrHex.lon) : null;
    const hasPosition = posLat != null && posLon != null && Number.isFinite(Number(posLat)) && Number.isFinite(Number(posLon));
    if (typeof anomalyOrHex === 'object') pinAlert(anomalyOrHex.hex || hex, { severity: anomalyOrHex.severity_level, type: anomalyOrHex.anomaly_type, alertAt: anomalyOrHex.detected_at });
    const flightObj = typeof anomalyOrHex === 'object' ? {
      id: hex, hex: anomalyOrHex.hex || hex, status: 'anomaly',
      callsign: anomalyOrHex.callsign || 'UNKNOWN',
      lat: hasPosition ? Number(posLat) : null,
      lon: hasPosition ? Number(posLon) : null,
      latLon: hasPosition ? [Number(posLat), Number(posLon)] : null,
      altitude: anomalyOrHex.altitude ?? null,
      speed: anomalyOrHex.speed ?? null,
      heading: anomalyOrHex.heading ?? null,
      squawk: anomalyOrHex.squawk || '----',
      anomaly_type: anomalyOrHex.anomaly_type,
      severity_level: anomalyOrHex.severity_level,
      description: anomalyOrHex.description,
      detected_at: anomalyOrHex.detected_at,
      last_seen: anomalyOrHex.detected_at,
      raw: { ...anomalyOrHex, is_anomaly: true, anomaly_severity: anomalyOrHex.severity_level },
    } : null;

    if (location.pathname !== adsbPath("/")) {
      navigate(adsbPath("/"));
      setTimeout(() => {
        selectFlight(hex, flightObj);
      }, 200);
    } else {
      selectFlight(hex, flightObj);
    }
  };

  return (
    <header
      className={`h-14 flex items-center justify-between px-5 z-[1100] transition-all duration-300 border-b select-none ${
        isDark ? 'bg-[#0A112B] border-[#1A2D45] text-[#EEEEF5] shadow-2xl' : 'bg-white border-slate-200 text-slate-900'
      }`}
    >
      {/* ── LEFT BRANDING (matches the platform TopBar exactly) ── */}
      <div className="flex items-center gap-4">
        <div className="flex items-center gap-3 cursor-pointer" onClick={() => navigate(adsbPath('/'))}>
          <div className={`w-8.5 h-8.5 rounded-lg border flex items-center justify-center text-amber-500 shadow-md ${
            isDark ? 'bg-[#0A112B] border-[#1E3554]' : 'bg-slate-100 border-slate-300'
          }`}>
            <span className="text-base font-bold">◈</span>
          </div>
          <div className="flex flex-col text-left leading-none">
            <span className={`text-sm font-extrabold tracking-wider font-display ${isDark ? 'text-[#EEEEF5]' : 'text-slate-900'}`}>
              FORTRESS
            </span>
            <span className={`text-[8px] font-mono tracking-widest font-semibold mt-0.5 ${isDark ? 'text-[#8492D3]' : 'text-slate-500'}`}>
              INTELLIGENCE PLATFORM
            </span>
          </div>
        </div>

        <div className={`h-6 w-px ${isDark ? 'bg-[#1A2D45]' : 'bg-slate-200'}`} />

        <div className="flex items-center gap-2.5">
          <span className={`text-sm font-extrabold tracking-wide uppercase font-display ${isDark ? 'text-[#EEEEF5]' : 'text-slate-900'}`}>
            ADSB FLIGHT TRACKING
          </span>
          <span className="px-2 py-0.5 rounded bg-[#3B82F6]/10 border border-[#3B82F6]/40 text-[9px] font-mono font-bold text-[#3B82F6] tracking-widest uppercase">
            ADSB
          </span>
        </div>
      </div>

      {/* ── Spacer ── */}
      <div className="flex-1" />

      {/* ── RIGHT ACTIONS: NOTIFICATIONS, THEME, USER PROFILE, LOGOUT ── */}
      <div className="flex items-center gap-3">
        {/* Notifications Bell */}
        {currentUser && (currentUser?.allowed_menus || ['dashboard', 'chat', 'statistics', 'alerts']).includes('alerts') && (
          <div className="relative" ref={dropdownRef}>
            <button
              onClick={() => setDropdownOpen(!dropdownOpen)}
              className={`w-10 h-10 rounded-xl border hover:border-[#3B82F6]/40 flex items-center justify-center transition-all cursor-pointer relative ${
                isDark ? 'bg-[#0A112B] border-[#1E3554]' : 'bg-slate-100 border-slate-300'
              }`}
              title="Notifications"
            >
              <BellIcon className={
                unreadCount > 0
                  ? (hasCritical ? 'text-red-500 animate-pulse' : 'text-amber-500')
                  : (isDark ? 'text-[#8492D3]' : 'text-slate-400')
              } />
              
              {unreadCount > 0 && (
                <span className={`absolute -top-1 -right-1 min-w-4 h-4 px-1 rounded-full flex items-center justify-center text-[9px] font-black text-white border shadow-md ${
                  hasCritical ? 'bg-red-600 border-red-500 animate-pulse' : 'bg-amber-600 border-amber-500'
                }`}>
                  {unreadCount}
                </span>
              )}
            </button>

            {/* Flyout Notification Drawer */}
            {dropdownOpen && (
              <div
                className={`fixed right-4 top-14 w-96 max-h-[85vh] z-[3500] flex flex-col border shadow-2xl rounded-2xl backdrop-blur-xl transition-all duration-300 font-body overflow-hidden ${
                  isDark ? 'border-[#16223A] bg-[#0A112B] text-[#EEEEF5]' : 'border-slate-200 bg-white text-slate-900'
                }`}
              >
                {/* Header */}
                <div className={`p-4 border-b flex items-center justify-between ${isDark ? 'border-[#16223A] bg-[#060814]' : 'border-slate-200 bg-slate-50'}`}>
                  <div className="flex items-center gap-3">
                    <div className={`p-2 border border-[#3B82F6]/30 rounded-xl text-[#3B82F6] ${isDark ? 'bg-[#0F1A2E]' : 'bg-blue-50'}`}>
                      <BellIcon className="w-5 h-5" />
                    </div>
                    <div>
                      <h2 className={`text-xs font-bold tracking-tight uppercase font-display flex items-center gap-2 ${isDark ? 'text-[#EEEEF5]' : 'text-slate-900'}`}>
                        <span>Airspace Notifications</span>
                        {unreadCount > 0 && (
                          <span className="px-2 py-0.5 rounded-full bg-red-600 text-white text-[9px] font-black">
                            {unreadCount} NEW
                          </span>
                        )}
                      </h2>
                      <p className={`text-[9px] font-mono ${isDark ? 'text-[#A6B0D0]' : 'text-slate-500'}`}>Real-time tactical anomaly telemetry</p>
                    </div>
                  </div>

                  <div className="flex items-center gap-2">
                    {unreadCount > 0 && (
                      <button
                        onClick={markAllAsRead}
                        className="px-2.5 py-1 bg-[#3B82F6]/10 border border-[#3B82F6]/30 hover:bg-[#3B82F6] text-[#3B82F6] hover:text-black rounded-lg text-[9px] font-bold uppercase transition-all cursor-pointer"
                      >
                        Clear All
                      </button>
                    )}
                    <button
                      onClick={() => setDropdownOpen(false)}
                      className={`p-1.5 rounded-lg border text-xs cursor-pointer ${
                        isDark ? 'bg-[#0F1A2E] border-[#16223A] text-[#A6B0D0] hover:text-white' : 'bg-slate-100 border-slate-200 text-slate-500 hover:text-slate-900'
                      }`}
                    >
                      ✕
                    </button>
                  </div>
                </div>

                {/* Controls */}
                <div className={`px-4 py-2 border-b flex items-center justify-between text-xs ${
                  isDark ? 'border-[#16223A] bg-[#090D20] text-[#A6B0D0]' : 'border-slate-200 bg-slate-50 text-slate-500'
                }`}>
                  <label className="flex items-center gap-2 cursor-pointer hover:text-[#3B82F6]">
                    <input
                      type="checkbox"
                      checked={toastsDisabled}
                      onChange={(e) => {
                        const disabled = e.target.checked;
                        toastsDisabledRef.current = disabled;
                        setToastsDisabled(disabled);
                        localStorage.setItem(toastPreferenceKey, disabled ? 'true' : 'false');
                      }}
                      className={`rounded text-[#3B82F6] focus:ring-0 cursor-pointer w-3.5 h-3.5 ${isDark ? 'bg-[#060814] border-[#16223A]' : 'bg-white border-slate-300'}`}
                    />
                    <span className="font-mono text-[10px]">Disable alert toasts</span>
                  </label>
                </div>

                {/* Search */}
                <div className={`p-3 border-b ${isDark ? 'border-[#16223A] bg-[#060814]' : 'border-slate-200 bg-slate-50'}`}>
                  <input
                    type="text"
                    placeholder="🔍 Filter by callsign, hex, or rule..."
                    value={drawerSearch}
                    onChange={e => setDrawerSearch(e.target.value)}
                    className={`w-full border rounded-xl px-3 py-1.5 text-xs focus:outline-none focus:border-[#3B82F6] ${
                      isDark ? 'bg-[#0A112B] border-[#16223A] text-white' : 'bg-white border-slate-300 text-slate-900'
                    }`}
                  />
                </div>

                {/* List */}
                <div className={`flex-1 overflow-y-auto p-3 space-y-2 max-h-[50vh] scrollbar-thin divide-y ${isDark ? 'divide-[#16223A]' : 'divide-slate-200'}`}>
                  {(() => {
                    const filteredList = anomalies.filter(a => {
                      if (!drawerSearch.trim()) return true;
                      const q = drawerSearch.toLowerCase();
                      return (a.callsign || '').toLowerCase().includes(q) ||
                             (a.hex || '').toLowerCase().includes(q) ||
                             (a.description || '').toLowerCase().includes(q) ||
                             (a.anomaly_type || '').toLowerCase().includes(q);
                    });

                    if (filteredList.length === 0) {
                      return (
                        <div className={`py-8 text-center text-xs font-mono ${isDark ? 'text-[#8492D3]' : 'text-slate-400'}`}>
                          No matching airspace notifications.
                        </div>
                      );
                    }

                    return filteredList.map((a) => {
                      const key = `${a.detected_at}_${a.hex}_${a.anomaly_type}`;
                      const isUnread = !readAlertKeys.has(key);
                      const isCrit = a.severity_level === 'critical';
                      const isHigh = a.severity_level === 'high';

                      let badgeStyle = isDark ? 'bg-[#0F1A2E] text-[#A6B0D0] border-[#16223A]' : 'bg-slate-100 text-slate-500 border-slate-200';
                      if (isCrit) badgeStyle = 'bg-[#FF4444]/20 text-[#FF4444] border-[#FF4444]/40 font-bold';
                      else if (isHigh) badgeStyle = 'bg-[#F59E0B]/20 text-[#F59E0B] border-[#F59E0B]/40 font-bold';

                      return (
                        <div
                          key={key}
                          onClick={() => handleAlertClick(a)}
                          className={`p-3 rounded-xl border transition-all cursor-pointer space-y-1.5 relative ${
                            isUnread
                              ? (isCrit ? 'border-[#FF4444]/40 bg-[#FF4444]/10' : `border-[#3B82F6]/40 ${isDark ? 'bg-[#0A112B]' : 'bg-blue-50'}`)
                              : (isDark ? 'border-[#16223A] bg-[#060814] hover:bg-[#0F1A2E]' : 'border-slate-200 bg-slate-50 hover:bg-slate-100')
                          }`}
                        >
                          <div className="flex items-center justify-between gap-2">
                            <div className="flex items-center gap-2">
                              <span className={`px-2 py-0.5 rounded text-[8px] uppercase tracking-wider border font-mono ${badgeStyle}`}>
                                {a.severity_level}
                              </span>
                              <span className={`text-xs font-bold ${isDark ? 'text-[#EEEEF5]' : 'text-slate-900'}`}>
                                {a.callsign || a.hex}
                              </span>
                              <span className={`text-[9px] font-mono ${isDark ? 'text-[#8492D3]' : 'text-slate-400'}`}>HEX: {a.hex}</span>
                            </div>

                            {isUnread && (
                              <button
                                onClick={(e) => {
                                  e.stopPropagation();
                                  markAsRead(a);
                                }}
                                className="px-2 py-0.5 bg-[#3B82F6]/20 border border-[#3B82F6]/30 hover:bg-[#3B82F6] text-[#3B82F6] hover:text-black rounded text-[9px] font-bold transition-all cursor-pointer"
                              >
                                ✓ Read
                              </button>
                            )}
                          </div>

                          <div className={`text-xs leading-relaxed ${isDark ? 'text-[#A6B0D0]' : 'text-slate-600'}`}>
                            {a.description}
                          </div>

                          <div className={`flex items-center justify-between text-[9px] pt-1 border-t font-mono ${
                            isDark ? 'text-[#8492D3] border-[#16223A]' : 'text-slate-400 border-slate-200'
                          }`}>
                            <span className="uppercase text-[#3B82F6] font-semibold">{a.anomaly_type}</span>
                            <span>{formatDateTime(a.detected_at)}</span>
                          </div>
                        </div>
                      );
                    });
                  })()}
                </div>

                <div className={`p-3 border-t ${isDark ? 'border-[#16223A] bg-[#060814]' : 'border-slate-200 bg-slate-50'}`}>
                  <Link
                    to="/user-profile?tab=logs"
                    onClick={() => setDropdownOpen(false)}
                    className="w-full py-2 bg-[#3B82F6]/20 border border-[#3B82F6]/40 hover:bg-[#3B82F6] text-[#3B82F6] hover:text-black font-bold text-xs rounded-xl text-center block transition-all cursor-pointer"
                  >
                    📜 View Master History Logs →
                  </Link>
                </div>
              </div>
            )}
          </div>
        )}

        {/* Theme Toggle */}
        <button
          onClick={toggleTheme}
          className={`w-10 h-10 rounded-xl border hover:border-[#3B82F6]/40 flex items-center justify-center transition-all cursor-pointer ${
            isDark
              ? 'bg-[#0A112B] border-[#1E3554] text-[#A6B0D0] hover:text-[#EEEEF5]'
              : 'bg-slate-100 border-slate-300 text-slate-500 hover:text-slate-900'
          }`}
          title="Toggle Theme"
        >
          {isDark ? <SunIcon /> : <MoonIcon />}
        </button>
      </div>

      {/* Toast Popups — above the TimeBar and left of the flight detail panel, so they never cover it */}
      <div className="fixed bottom-16 z-[9999] flex flex-col gap-2.5 pointer-events-none"
           style={{ right: 'calc(var(--adsb-detail-panel-offset, 0px) + 24px)' }}>
        {activeToasts.map((toast) => {
          const sevConfig = {
            critical: { border: 'border-red-500/50 shadow-red-500/20',    label: 'CRITICAL ALERT', dot: 'bg-red-500',    text: 'text-red-400' },
            high:     { border: 'border-orange-500/50 shadow-orange-500/20', label: 'HIGH ALERT',     dot: 'bg-orange-500', text: 'text-orange-400' },
            medium:   { border: 'border-yellow-500/50 shadow-yellow-500/20', label: 'MEDIUM ALERT',   dot: 'bg-yellow-500', text: 'text-yellow-400' },
            low:      { border: 'border-green-500/50 shadow-green-500/20',  label: 'LOW ALERT',      dot: 'bg-green-500',  text: 'text-green-400' },
          };
          const cfg = sevConfig[toast.severity] || sevConfig.critical;
          return (
            <div
              key={toast.id}
              onClick={() => handleAlertClick(toast.hex)}
              className={`pointer-events-auto bg-[#0A112B]/95 border ${cfg.border} shadow-2xl backdrop-blur-md rounded-xl p-3.5 w-80 flex flex-col gap-1.5 transition-all duration-300 cursor-pointer hover:border-[#3B82F6]/60`}
            >
              <div className="flex items-center justify-between gap-2">
                <div className="flex items-center gap-2">
                  <span className={`w-2 h-2 rounded-full ${cfg.dot} relative flex`}>
                    <span className={`absolute inset-0 rounded-full ${cfg.dot} animate-ping opacity-75`} />
                  </span>
                  <span className={`text-[10px] font-mono font-bold tracking-wider ${cfg.text} uppercase`}>{cfg.label}</span>
                </div>
                <button
                  onClick={(e) => {
                    e.stopPropagation();
                    setActiveToasts(prev => prev.filter(t => t.id !== toast.id));
                  }}
                  className="p-1 hover:bg-[#0F1A2E] rounded text-[#8492D3] hover:text-white transition-colors cursor-pointer"
                >
                  <CloseIcon />
                </button>
              </div>
              
              <div className="flex flex-col gap-0.5">
                <span className="text-[12px] font-bold text-white font-mono">Aircraft: {toast.callsign} ({toast.hex})</span>
                <span className="text-[11px] text-[#A6B0D0] leading-relaxed font-sans">{toast.desc}</span>
              </div>
              
              <div className="flex items-center justify-between mt-1 pt-1 border-t border-[#16223A] text-[9px] text-[#8492D3] font-mono">
                <span className="uppercase">{toast.type.toUpperCase()}</span>
                <span>{formatTime(toast.time, undefined, { seconds: true })}</span>
              </div>
            </div>
          );
        })}
      </div>
    </header>
  );
}
