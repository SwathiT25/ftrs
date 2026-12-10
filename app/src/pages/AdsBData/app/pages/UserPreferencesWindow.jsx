import React, { useState, useEffect, useMemo, useRef } from 'react';
import { useNavigate } from 'react-router-dom';
import { useFlight } from '../context/FlightContext';
import { adsbPath } from '../routes';
import { ADSB_API_BASE, adsbAuthHeaders } from '../apiBase';
import { MIN_DB_DATE } from '../lib/flightUtils';
import { useTheme } from '../context/ThemeContext';
import { formatDate } from '../../../../lib/dateFormat'
import { formatNumber, borderDistanceKm } from '../lib/displayFormat';
import ZoneAlertsPanel from '../components/ZoneAlertsPanel';
import AlertConfigPanel from '../../../../components/AlertConfigPanel';
import FlightRecoveryPanel from '../components/FlightRecoveryPanel';
import { useAuth } from '../../../../auth/AuthContext';

function SearchIcon({ className = "w-4 h-4" }) {
  return (
    <svg className={className} viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round">
      <circle cx="11" cy="11" r="8" /><line x1="21" y1="21" x2="16.65" y2="16.65" />
    </svg>
  );
}

function PlusIcon({ className = "w-4 h-4" }) {
  return (
    <svg className={className} viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round">
      <line x1="12" y1="5" x2="12" y2="19" /><line x1="5" y1="12" x2="19" y2="12" />
    </svg>
  );
}

function TrashIcon({ className = "w-4 h-4" }) {
  return (
    <svg className={className} viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round">
      <polyline points="3 6 5 6 21 6" /><path d="M19 6v14a2 2 0 0 1-2 2H7a2 2 0 0 1-2-2V6m3 0V4a2 2 0 0 1 2-2h4a2 2 0 0 1 2 2v2" />
    </svg>
  );
}

function EyeIcon({ className = "w-4 h-4" }) {
  return (
    <svg className={className} viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round">
      <path d="M1 12s4-8 11-8 11 8 11 8-4 8-11 8-11-8-11-8z" /><circle cx="12" cy="12" r="3" />
    </svg>
  );
}

function PlaneIcon({ className = "w-4 h-4" }) {
  return (
    <svg className={className} viewBox="0 0 24 24" fill="currentColor">
      <path d="M21 16v-2l-8-5V3.5c0-.83-.67-1.5-1.5-1.5S10 2.67 10 3.5V9l-8 5v2l8-2.5V19l-2 1.5V22l3.5-1 3.5 1v-1.5L13 19v-5.5l8 2.5z"/>
    </svg>
  );
}

function AlertTriangleIcon({ className = "w-4 h-4" }) {
  return (
    <svg className={className} viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round">
      <path d="M10.29 3.86L1.82 18a2 2 0 0 0 1.71 3h16.94a2 2 0 0 0 1.71-3L13.71 3.86a2 2 0 0 0-3.42 0z" /><line x1="12" y1="9" x2="12" y2="13" /><line x1="12" y1="17" x2="12.01" y2="17" />
    </svg>
  );
}

function UserCheckIcon({ className = "w-4 h-4" }) {
  return (
    <svg className={className} viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round">
      <path d="M16 21v-2a4 4 0 0 0-4-4H5a4 4 0 0 0-4 4v2" /><circle cx="8.5" cy="7" r="4" /><polyline points="17 11 19 13 23 9" />
    </svg>
  );
}

function RefreshIcon({ className = "w-4 h-4" }) {
  return (
    <svg className={className} viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round">
      <polyline points="23 4 23 10 17 10" /><polyline points="1 20 1 14 7 14" /><path d="M3.51 9a9 9 0 0 1 14.85-3.36L23 10M1 14l4.64 4.36A9 9 0 0 0 20.49 15" />
    </svg>
  );
}

function RadioIcon({ className = "w-4 h-4" }) {
  return (
    <svg className={className} viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round">
      <circle cx="12" cy="12" r="2" /><path d="M16.24 7.76a6 6 0 0 1 0 8.49m-8.48-.01a6 6 0 0 1 0-8.49m11.31-2.83a10 10 0 0 1 0 14.14m-14.14 0a10 10 0 0 1 0-14.14" />
    </svg>
  );
}

function TagIcon({ className = "w-4 h-4" }) {
  return (
    <svg className={className} viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round">
      <path d="M20.59 13.41l-7.17 7.17a2 2 0 0 1-2.83 0L2 12V2h10l8.59 8.59a2 2 0 0 1 0 2.82z" /><line x1="7" y1="7" x2="7.01" y2="7" />
    </svg>
  );
}

function ShieldCheckIcon({ className = "w-4 h-4" }) {
  return (
    <svg className={className} viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round">
      <path d="M12 22s8-4 8-10V5l-8-3-8 3v7c0 6 8 10 8 10z" /><polyline points="9 12 11 14 15 10" />
    </svg>
  );
}

function EditIcon({ className = "w-4 h-4" }) {
  return (
    <svg className={className} viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round">
      <path d="M11 4H4a2 2 0 0 0-2 2v14a2 2 0 0 0 2 2h14a2 2 0 0 0 2-2v-7" />
      <path d="M18.5 2.5a2.121 2.121 0 0 1 3 3L12 15l-4 1 1-4 9.5-9.5z" />
    </svg>
  );
}

function ClockIcon({ className = "w-4 h-4" }) {
  return (
    <svg className={className} viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round">
      <circle cx="12" cy="12" r="10" /><polyline points="12 6 12 12 16 14" />
    </svg>
  );
}

function CheckCircleIcon({ className = "w-4 h-4" }) {
  return (
    <svg className={className} viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round">
      <path d="M22 11.08V12a10 10 0 1 1-5.93-9.14" /><polyline points="22 4 12 14.01 9 11.01" />
    </svg>
  );
}

function XCircleIcon({ className = "w-4 h-4" }) {
  return (
    <svg className={className} viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round">
      <circle cx="12" cy="12" r="10" /><line x1="15" y1="9" x2="9" y2="15" /><line x1="9" y1="9" x2="15" y2="15" />
    </svg>
  );
}

const WORLD_COUNTRIES = [
  { code: 'morocco', label: '🇲🇦 Morocco', name: 'Morocco' },
  { code: 'pakistan', label: '🇵🇰 Pakistan', name: 'Pakistan' },
  { code: 'china', label: '🇨🇳 China', name: 'China' },
  { code: 'india', label: '🇮🇳 India', name: 'India' },
  { code: 'turkey', label: '🇹🇷 Turkey', name: 'Turkey' },
  { code: 'united kingdom', label: '🇬🇧 United Kingdom', name: 'United Kingdom' },
  { code: 'united states', label: '🇺🇸 United States', name: 'United States' },
  { code: 'france', label: '🇫🇷 France', name: 'France' },
  { code: 'germany', label: '🇩🇪 Germany', name: 'Germany' },
  { code: 'italy', label: '🇮🇹 Italy', name: 'Italy' },
  { code: 'russia', label: '🇷🇺 Russia', name: 'Russia' },
  { code: 'saudi arabia', label: '🇸🇦 Saudi Arabia', name: 'Saudi Arabia' },
  { code: 'united arab emirates', label: '🇦🇪 United Arab Emirates', name: 'United Arab Emirates' },
  { code: 'iran', label: '🇮🇷 Iran', name: 'Iran' },
  { code: 'israel', label: '🇮🇱 Israel', name: 'Israel' },
  { code: 'nepal', label: '🇳🇵 Nepal', name: 'Nepal' },
  { code: 'bhutan', label: '🇧🇹 Bhutan', name: 'Bhutan' },
  { code: 'bangladesh', label: '🇧🇩 Bangladesh', name: 'Bangladesh' },
  { code: 'myanmar', label: '🇲🇲 Myanmar', name: 'Myanmar' },
  { code: 'sri lanka', label: '🇱🇰 Sri Lanka', name: 'Sri Lanka' },
  { code: 'japan', label: '🇯🇵 Japan', name: 'Japan' },
  { code: 'south korea', label: '🇰🇷 South Korea', name: 'South Korea' },
  { code: 'malaysia', label: '🇲🇾 Malaysia', name: 'Malaysia' },
  { code: 'singapore', label: '🇸🇬 Singapore', name: 'Singapore' },
  { code: 'thailand', label: '🇹🇭 Thailand', name: 'Thailand' },
  { code: 'indonesia', label: '🇮🇩 Indonesia', name: 'Indonesia' },
  { code: 'egypt', label: '🇪🇬 Egypt', name: 'Egypt' },
  { code: 'australia', label: '🇦🇺 Australia', name: 'Australia' },
  { code: 'canada', label: '🇨🇦 Canada', name: 'Canada' },
  { code: 'brazil', label: '🇧🇷 Brazil', name: 'Brazil' },
  { code: 'spain', label: '🇪🇸 Spain', name: 'Spain' },
  { code: 'netherlands', label: '🇳🇱 Netherlands', name: 'Netherlands' },
  { code: 'sweden', label: '🇸🇪 Sweden', name: 'Sweden' },
  { code: 'switzerland', label: '🇨🇭 Switzerland', name: 'Switzerland' }
];

export default function UserPreferencesWindow() {
  const scrollContainerRef = useRef(null);
  const searchRequestRef = useRef(0);
  const overrideSearchRequestRef = useRef(0);
  const searchDebounceRef = useRef(null);
  const overrideSearchDebounceRef = useRef(null);
  useEffect(() => () => {
    clearTimeout(searchDebounceRef.current);
    clearTimeout(overrideSearchDebounceRef.current);
    searchRequestRef.current += 1;
    overrideSearchRequestRef.current += 1;
  }, []);
  const navigate = useNavigate();
  const { selectFlight } = useFlight();
  const { isDark } = useTheme();
  const { user: authUser } = useAuth();
  const [activeTab, setActiveTab] = useState(() => {
    // arriving from a map zone's "Create alert for this zone" opens the Zone alerts tab (the panel consumes the prefill)
    try {
      const want = sessionStorage.getItem('adsb_prefs_tab');
      if (want) sessionStorage.removeItem('adsb_prefs_tab');
      if (want === 'alert_settings') return 'alert_settings';
      if (want === 'flight_recovery') return 'flight_recovery';
      return want === 'zone_alerts' || sessionStorage.getItem('adsb_zone_alert_prefill') ? 'zone_alerts' : 'watchlist';
    } catch { return 'watchlist'; }
  }); // 'watchlist' | 'registry_overrides' | 'zone_alerts' | 'flight_recovery'

  // This page used to be unconditionally dark -- `useTheme` was imported but
  // never called, so none of its ~120 Tailwind color classes ever responded
  // to either the platform's theme toggle or this app's own one. These pair
  // each hardcoded dark literal with a light counterpart, following the same
  // convention already used elsewhere in this app (see Navbar.jsx,
  // SidebarNav.jsx) so this page matches its siblings in both themes.
  const t = {
    page: isDark ? 'bg-[#060814] text-slate-100' : 'bg-slate-50 text-slate-900',
    card: isDark ? 'bg-[#0A112B] border-slate-800' : 'bg-white border-slate-200',
    input: isDark
      ? 'bg-[#0F1A2E] border-slate-700 text-white placeholder-slate-500'
      : 'bg-white border-slate-300 text-slate-900 placeholder-slate-400',
    strip: isDark ? 'bg-[#070D22]' : 'bg-slate-50',
    thead: isDark ? 'bg-[#080E24]' : 'bg-slate-100',
    borderDim: isDark ? 'border-slate-800' : 'border-slate-200',
    borderMid: isDark ? 'border-slate-700' : 'border-slate-300',
    divide: isDark ? 'divide-slate-800/60' : 'divide-slate-200',
    heading: isDark ? 'text-white' : 'text-slate-900',
    body: isDark ? 'text-slate-200' : 'text-slate-700',
    body2: isDark ? 'text-slate-300' : 'text-slate-600',
    muted: isDark ? 'text-slate-400' : 'text-slate-500',
    muted2: isDark ? 'text-slate-500' : 'text-slate-400',
    rowHover: isDark ? 'hover:bg-slate-800/50' : 'hover:bg-slate-100',
    rowHover40: isDark ? 'hover:bg-slate-800/40' : 'hover:bg-slate-100',
    rowHover30: isDark ? 'hover:bg-slate-800/30' : 'hover:bg-slate-100',
    tabInactive: isDark ? 'text-slate-400 hover:text-white hover:bg-slate-800/50' : 'text-slate-500 hover:text-slate-900 hover:bg-slate-100',
    neutralBadge: isDark ? 'bg-slate-800 text-slate-400 border-slate-700' : 'bg-slate-100 text-slate-500 border-slate-300',
    toggleOff: isDark ? 'bg-slate-700' : 'bg-slate-300',
  };

  const handleSelectAndZoom = (item, e) => {
    if (e) e.stopPropagation();
    const hex = item.icao_hex || item.hex || item.callsign;
    if (!hex) return;
    const flightObj = {
      id: hex.toUpperCase(),
      hex: (item.icao_hex || item.hex || hex).toUpperCase(),
      callsign: item.callsign || hex,
      lat: item.lat ?? item.latitude ?? item.detected_lat,
      lon: item.lon ?? item.longitude ?? item.detected_lon,
    };
    navigate(adsbPath('/'));
    setTimeout(() => {
      if (selectFlight) selectFlight(hex, flightObj);
    }, 150);
  };

  // ── Watchlist State ──────────────────────────────────────────────────────────
  const [watchlist, setWatchlist] = useState([]);
  const [loading, setLoading] = useState(false);
  const [searchQuery, setSearchQuery] = useState('');
  const [searchResults, setSearchResults] = useState([]);
  const [isSearching, setIsSearching] = useState(false);
  const [summary, setSummary] = useState({
    total_count: 0,
    live_tracked_count: 0,
    military_count: 0,
    private_vip_count: 0,
    commercial_count: 0,
    others_count: 0,
    anomalies_count: 0
  });
  const [tableFilter, setTableFilter] = useState('');
  const [dateFilter, setDateFilter] = useState('all');
  const [categoryFilter, setCategoryFilter] = useState('all');
  const [statusFilter, setStatusFilter] = useState('all');

  // Watchlist Form State
  const [inputHex, setInputHex] = useState('');
  const [inputCallsign, setInputCallsign] = useState('');
  const [category, setCategory] = useState('Commercial');
  const [subCategory, setSubCategory] = useState('Passenger');
  const [notes, setNotes] = useState('');
  const [submitting, setSubmitting] = useState(false);
  const [message, setMessage] = useState(null);

  // Edit + on-task history of a flight of interest
  const [editItem, setEditItem] = useState(null);
  const [editForm, setEditForm] = useState({});
  const [editError, setEditError] = useState(null);
  const [savingEdit, setSavingEdit] = useState(false);
  const [expandedId, setExpandedId] = useState(null);
  const [historyById, setHistoryById] = useState({});

  // ── Master Registry Overrides State ──────────────────────────────────────────
  const isAdmin = authUser?.role?.toLowerCase() === 'admin';
  const [overrideSubTab, setOverrideSubTab] = useState('live'); // 'live' | 'verified'
  const [overrideStatusFilter, setOverrideStatusFilter] = useState('all'); // 'all' | 'pending' | 'approved' | 'rejected'
  const [overrideCounts, setOverrideCounts] = useState({ total: 0, pending: 0, approved: 0, rejected: 0 });
  const [overridesList, setOverridesList] = useState([]);
  const [loadingOverrides, setLoadingOverrides] = useState(false);
  const [liveFlightsList, setLiveFlightsList] = useState([]);
  const [loadingLiveFlights, setLoadingLiveFlights] = useState(false);
  const [overrideTableFilter, setOverrideTableFilter] = useState('');
  const [overrideSearchQuery, setOverrideSearchQuery] = useState('');
  const [overrideSearchResults, setOverrideSearchResults] = useState([]);
  const [isSearchingOverride, setIsSearchingOverride] = useState(false);
  const [overrideMessage, setOverrideMessage] = useState(null);
  const [overrideSubmitting, setOverrideSubmitting] = useState(false);
  const [selectedHex, setSelectedHex] = useState(null);
  const [adminAutoApprove, setAdminAutoApprove] = useState(false);
  const [actionLoadingId, setActionLoadingId] = useState(null);

  // Override Form fields
  const [overrideHex, setOverrideHex] = useState('');
  const [overrideReg, setOverrideReg] = useState('');
  const [overrideCountry, setOverrideCountry] = useState('');
  const [overrideCat, setOverrideCat] = useState('');   // '' = keep the automatic classification
  const [overrideSubCat, setOverrideSubCat] = useState('Transport');
  const [overrideModel, setOverrideModel] = useState('');
  const [overrideMfr, setOverrideMfr] = useState('');
  const [overrideOwner, setOverrideOwner] = useState('');
  const [overrideNotes, setOverrideNotes] = useState('');
  const [overrideIsVerified, setOverrideIsVerified] = useState(true);

  const getTodayStr = () => {
    return new Date().toISOString().slice(0, 10);
  };

  const getYesterdayStr = () => {
    const d = new Date();
    d.setUTCDate(d.getUTCDate() - 1);
    return d.toISOString().slice(0, 10);
  };

  const filteredWatchlist = useMemo(() => {
    const todayStr = getTodayStr();
    const yestStr = getYesterdayStr();
    let targetDate = dateFilter;
    if (dateFilter === 'today') targetDate = todayStr;
    if (dateFilter === 'yesterday') targetDate = yestStr;

    return watchlist.filter(item => {
      if (tableFilter.trim()) {
        const tf = tableFilter.trim().toLowerCase();
        const matchCallsign = (item.callsign || '').toLowerCase().includes(tf);
        const matchHex = (item.icao_hex || '').toLowerCase().includes(tf);
        const matchCountry = (item.country || '').toLowerCase().includes(tf);
        const matchNotes = (item.notes || '').toLowerCase().includes(tf);
        const matchCategory = (item.category || '').toLowerCase().includes(tf);
        const matchSubCategory = (item.sub_category || '').toLowerCase().includes(tf);
        const matchAircraftType = (item.aircraft_type || '').toLowerCase().includes(tf);
        const matchRoute = (item.route || '').toLowerCase().includes(tf);
        if (!matchCallsign && !matchHex && !matchCountry && !matchNotes && !matchCategory && !matchSubCategory && !matchAircraftType && !matchRoute) {
          return false;
        }
      }
      if (categoryFilter !== 'all') {
        if (categoryFilter === 'Military' && !item.category?.includes('Military')) return false;
        if (categoryFilter === 'Private/VIP' && !item.category?.includes('VIP') && !item.category?.includes('Private')) return false;
        if (categoryFilter === 'Commercial' && !item.category?.includes('Commercial') && !item.category?.includes('Route')) return false;
        if ((categoryFilter === 'Other' || categoryFilter === 'Others') && !item.category?.includes('Other')) return false;
      }
      if (statusFilter !== 'all') {
        if (statusFilter === 'Live Tracked' && item.status !== 'Live Tracked') return false;
        if (statusFilter === 'Untracked' && item.status !== 'Not tracked as of now') return false;
      }
      if (targetDate !== 'all' && item.created_at) {
        const itemDateObj = new Date(item.created_at);
        const itemDateISO = itemDateObj.toISOString().split('T')[0];
        if (itemDateISO !== targetDate) {
          return false;
        }
      }
      return true;
    });
  }, [watchlist, tableFilter, dateFilter, categoryFilter, statusFilter]);

  const filteredOverrides = useMemo(() => {
    let list = overridesList;
    if (overrideStatusFilter && overrideStatusFilter !== 'all') {
      list = list.filter(o => (o.status || '').toLowerCase() === overrideStatusFilter.toLowerCase());
    }
    if (!overrideTableFilter.trim()) return list;
    const q = overrideTableFilter.trim().toLowerCase();
    return list.filter(o =>
      (o.hex || '').toLowerCase().includes(q) ||
      (o.registration || '').toLowerCase().includes(q) ||
      (o.reg_country || '').toLowerCase().includes(q) ||
      (o.aircraft_category || '').toLowerCase().includes(q) ||
      (o.aircraft_model || '').toLowerCase().includes(q) ||
      (o.registered_owner || '').toLowerCase().includes(q) ||
      (o.verification_notes || '').toLowerCase().includes(q) ||
      (o.submitted_by_username || '').toLowerCase().includes(q) ||
      (o.status || '').toLowerCase().includes(q)
    );
  }, [overridesList, overrideTableFilter, overrideStatusFilter]);

  const filteredLiveFlights = useMemo(() => {
    if (!overrideTableFilter.trim()) return liveFlightsList;
    const q = overrideTableFilter.trim().toLowerCase();
    return liveFlightsList.filter(f =>
      (f.hex || '').toLowerCase().includes(q) ||
      (f.callsign || '').toLowerCase().includes(q) ||
      (f.registration || '').toLowerCase().includes(q) ||
      (f.reg_country || '').toLowerCase().includes(q) ||
      (f.aircraft_category || '').toLowerCase().includes(q) ||
      (f.aircraft_model || '').toLowerCase().includes(q) ||
      (f.registered_owner || '').toLowerCase().includes(q) ||
      (f.operator_code || '').toLowerCase().includes(q) ||
      (f.verification_notes || '').toLowerCase().includes(q)
    );
  }, [liveFlightsList, overrideTableFilter]);

  const categoryOptions = {
    'Commercial': ['Passenger', 'Cargo', 'Regional', 'Charter', 'Others'],
    'Private/VIP': ['Government', 'Corporate', 'Private Jet', 'VIP Transport', 'Others'],
    'Military': ['Fighter', 'Transport', 'Reconnaissance', 'Helicopter', 'Bomber', 'Tanker', 'Trainer', 'Others'],
    'UAV': ['Drone/UAV', 'HALE', 'MALE', 'Tactical', 'Others'],
    'Others': ['Drone/UAV', 'Experimental', 'Unspecified', 'Others']
  };

  useEffect(() => {
    fetchWatchlist();
    fetchOverrides();
    fetchLiveFlights();
  }, []);

  // after this page adds, removes, pauses or edits an entry, tell the map so its star updates straight away
  const fetchWatchlistAndNotify = async () => {
    await fetchWatchlist();
    window.dispatchEvent(new CustomEvent('watchlistUpdated', { detail: { source: 'prefs' } }));
  };

  const fetchWatchlist = async () => {
    setLoading(true);
    try {
      const res = await fetch(`${ADSB_API_BASE}/watchlist`, {
        headers: adsbAuthHeaders()
      });
      if (res.ok) {
        const data = await res.json();
        setWatchlist(data.watchlist || []);
        if (data.summary) {
          setSummary(data.summary);
        }
      }
    } catch (err) {
      console.error("Failed to fetch watchlist:", err);
    } finally {
      setLoading(false);
    }
  };

  const fetchOverrides = async () => {
    setLoadingOverrides(true);
    try {
      const res = await fetch(`${ADSB_API_BASE}/aircraft/registry/overrides`, {
        headers: adsbAuthHeaders()
      });
      if (res.ok) {
        const data = await res.json();
        setOverridesList(data.overrides || []);
        if (data.counts) {
          setOverrideCounts(data.counts);
        }
      }
    } catch (err) {
      console.error("Failed to fetch overrides:", err);
    } finally {
      setLoadingOverrides(false);
    }
  };

  const fetchLiveFlights = async () => {
    setLoadingLiveFlights(true);
    try {
      const res = await fetch(`${ADSB_API_BASE}/aircraft/registry/live-flights`, {
        headers: adsbAuthHeaders()
      });
      if (res.ok) {
        const data = await res.json();
        setLiveFlightsList(data.flights || []);
      }
    } catch (err) {
      console.error("Failed to fetch live flights for registry:", err);
    } finally {
      setLoadingLiveFlights(false);
    }
  };

  const handleCategoryChange = (e) => {
    const selectedCat = e.target.value;
    setCategory(selectedCat);
    const subOpts = categoryOptions[selectedCat] || ['Others'];
    setSubCategory(subOpts[0]);
  };

  const handleSearchCandidates = async (queryVal) => {
    clearTimeout(searchDebounceRef.current);
    const queryTerm = (queryVal !== undefined ? queryVal : searchQuery).trim();
    if (!queryTerm || queryTerm.length < 2) {
      ++searchRequestRef.current;
      setSearchResults([]);
      setIsSearching(false);
      return;
    }
    const requestId = ++searchRequestRef.current;
    setIsSearching(true);
    try {
      const res = await fetch(`${ADSB_API_BASE}/watchlist/search`, {
        method: 'POST',
        headers: {
          'Content-Type': 'application/json',
          ...adsbAuthHeaders()
        },
        body: JSON.stringify({ query: queryTerm })
      });
      if (res.ok) {
        const data = await res.json();
        if (requestId !== searchRequestRef.current) return;
        setSearchResults(data.results || []);
      }
    } catch (err) {
      console.error("Search candidate error:", err);
    } finally {
      if (requestId === searchRequestRef.current) setIsSearching(false);
    }
  };

  const handleSearchOverrideCandidates = async (queryVal) => {
    clearTimeout(overrideSearchDebounceRef.current);
    const queryTerm = (queryVal !== undefined ? queryVal : overrideSearchQuery).trim();
    if (!queryTerm || queryTerm.length < 2) {
      ++overrideSearchRequestRef.current;
      setOverrideSearchResults([]);
      setIsSearchingOverride(false);
      return;
    }
    const requestId = ++overrideSearchRequestRef.current;
    setIsSearchingOverride(true);
    try {
      const res = await fetch(`${ADSB_API_BASE}/watchlist/search`, {
        method: 'POST',
        headers: {
          'Content-Type': 'application/json',
          ...adsbAuthHeaders()
        },
        body: JSON.stringify({ query: queryTerm })
      });
      if (res.ok) {
        const data = await res.json();
        if (requestId !== overrideSearchRequestRef.current) return;
        setOverrideSearchResults(data.results || []);
      }
    } catch (err) {
      console.error("Search override candidate error:", err);
    } finally {
      if (requestId === overrideSearchRequestRef.current) setIsSearchingOverride(false);
    }
  };

  const selectSearchResult = (candidate) => {
    setInputHex(candidate.icao_hex || '');
    setInputCallsign(candidate.callsign || '');
    if (candidate.category && categoryOptions[candidate.category]) {
      setCategory(candidate.category);
    }
    setNotes(candidate.notes || (candidate.country ? `Country: ${candidate.country}` : ''));
    setSearchResults([]);
  };

  const handleSelectAircraftForOverride = (item) => {
    const hex = item.hex || item.icao_hex || item.icao24 || '';
    const reg = item.registration || item.callsign || '';
    const country = item.reg_country || item.country || '';
    const cat = item.aircraft_category || item.category || 'Military';
    const subcat = item.aircraft_subcategory || item.sub_category || 'Transport';
    const model = item.aircraft_model || item.model || '';
    const mfr = item.manufacturer || '';
    const owner = item.registered_owner || item.owner || '';
    const notes = item.verification_notes || (item.callsign ? `Target ${item.callsign}` : `Target ${hex}`);
    const isVer = item.is_user_verified !== undefined ? Boolean(item.is_user_verified) : true;

    setOverrideHex(hex.toUpperCase());
    setOverrideReg(reg.toUpperCase());
    setOverrideCountry(country ? country.replace(/\(predicted\)/i, '').trim() : '');
    // Never default to Military: confirming a country must not also assert a category. Only an explicit choice does.
    setOverrideCat('');
    setOverrideSubCat(subcat || 'Transport');
    setOverrideModel(model || '');
    setOverrideMfr(mfr || '');
    setOverrideOwner(owner || '');
    setOverrideNotes(notes);
    setOverrideIsVerified(isVer);
    setSelectedHex(hex.toUpperCase());
    setOverrideSearchResults([]);
    setOverrideMessage(null);
  };

  const selectOverrideSearchResult = (candidate) => {
    handleSelectAircraftForOverride({
      hex: candidate.icao_hex,
      registration: candidate.callsign,
      reg_country: candidate.country,
      aircraft_category: candidate.category,
      aircraft_model: candidate.model,
      verification_notes: candidate.notes || `Verified ${candidate.callsign || candidate.icao_hex}`,
      is_user_verified: true
    });
  };

  const handleAddWatchlist = async (e) => {
    e.preventDefault();
    if (!inputHex.trim() && !inputCallsign.trim()) {
      setMessage({ type: 'error', text: 'Enter an ICAO HEX or a Callsign (you can add the other one later with Edit).' });
      return;
    }
    if (inputHex.trim() && !/^(0X)?[0-9A-F]{6}$/i.test(inputHex.trim().replace(/\s+/g, ''))) {
      setMessage({ type: 'error', text: 'ICAO HEX must be 6 hexadecimal digits, for example 7A385C.' });
      return;
    }
    setSubmitting(true);
    setMessage(null);
    try {
      const res = await fetch(`${ADSB_API_BASE}/watchlist`, {
        method: 'POST',
        headers: {
          'Content-Type': 'application/json',
          ...adsbAuthHeaders()
        },
        body: JSON.stringify({
          icao_hex: inputHex.trim().toUpperCase() || null,
          callsign: inputCallsign.trim().toUpperCase() || null,
          category,
          sub_category: subCategory,
          notes: notes.trim() || null
        })
      });
      const data = await res.json();
      if (res.ok) {
        setMessage({ type: 'success', text: `Added ${inputCallsign || inputHex} to Watchlist!` });
        setInputHex('');
        setInputCallsign('');
        setNotes('');
        fetchWatchlistAndNotify();
      } else {
        setMessage({ type: 'error', text: data.detail || 'Failed to add to watchlist.' });
      }
    } catch (err) {
      console.error("Add watchlist error:", err);
      setMessage({ type: 'error', text: 'Network or server error.' });
    } finally {
      setSubmitting(false);
    }
  };

  const handleSaveOverride = async (e) => {
    e.preventDefault();
    if (!overrideHex.trim()) {
      setOverrideMessage({ type: 'error', text: 'Please provide a valid ICAO HEX ID.' });
      return;
    }
    setOverrideSubmitting(true);
    setOverrideMessage(null);
    try {
      const res = await fetch(`${ADSB_API_BASE}/aircraft/registry/override`, {
        method: 'POST',
        headers: {
          'Content-Type': 'application/json',
          ...adsbAuthHeaders()
        },
        body: JSON.stringify({
          hex: overrideHex.trim().toUpperCase(),
          registration: overrideReg.trim().toUpperCase() || null,
          reg_country: overrideCountry.trim() || null,
          aircraft_category: overrideCat || null,
          aircraft_subcategory: overrideSubCat || null,
          aircraft_model: overrideModel.trim() || null,
          manufacturer: overrideMfr.trim() || null,
          registered_owner: overrideOwner.trim() || null,
          verification_notes: overrideNotes.trim() || null,
          is_user_verified: overrideIsVerified,
          source: 'registry_tab',
          auto_approve: isAdmin && adminAutoApprove
        })
      });
      const data = await res.json();
      if (res.ok) {
        if (data.status === 'pending_approval') {
          setOverrideMessage({
            type: 'success',
            text: `⏳ Verification for aircraft ${overrideHex.toUpperCase()} submitted for Admin Approval. It is placed in the Pending queue below.`
          });
        } else {
          let alertExtra = '';
          if (data.data?.anomaly_alert_triggered) {
            alertExtra = ` 🚨 CRITICAL ALERT TRIGGERED: ${data.data.anomaly_description}`;
          }
          setOverrideMessage({
            type: 'success',
            text: `Aircraft ${overrideHex.toUpperCase()} approved & saved in Master Registry!${overrideIsVerified ? ' Military alerts for this aircraft start within about 2 minutes.' : ''}${alertExtra}`
          });
        }
        fetchOverrides();
        fetchLiveFlights();
      } else {
        setOverrideMessage({ type: 'error', text: data.detail || 'Failed to save metadata override.' });
      }
    } catch (err) {
      console.error("Override save error:", err);
      setOverrideMessage({ type: 'error', text: 'Server error saving override.' });
    } finally {
      setOverrideSubmitting(false);
    }
  };

  const handleApproveRequest = async (item) => {
    if (!item.request_id) {
      alert("This record is already approved in Master Registry.");
      return;
    }
    setActionLoadingId(item.request_id);
    try {
      const res = await fetch(`${ADSB_API_BASE}/aircraft/registry/verification-requests/${item.request_id}/approve`, {
        method: 'POST',
        headers: adsbAuthHeaders()
      });
      if (res.ok) {
        setOverrideMessage({
          type: 'success',
          text: `Approved verification for aircraft ${item.hex}!`
        });
        fetchOverrides();
        fetchLiveFlights();
      } else {
        const d = await res.json().catch(() => ({}));
        setOverrideMessage({ type: 'error', text: d.detail || 'Failed to approve request.' });
      }
    } catch (err) {
      console.error("Approve error:", err);
      setOverrideMessage({ type: 'error', text: 'Network error approving verification.' });
    } finally {
      setActionLoadingId(null);
    }
  };

  const handleRejectRequest = async (item) => {
    if (!item.request_id) {
      handleDeleteOverride(item.hex);
      return;
    }
    const reason = window.prompt(`Enter rejection reason for aircraft ${item.hex}:`, "Inaccurate or unverified aircraft details");
    if (reason === null) return;
    setActionLoadingId(item.request_id);
    try {
      const res = await fetch(`${ADSB_API_BASE}/aircraft/registry/verification-requests/${item.request_id}/reject`, {
        method: 'POST',
        headers: {
          'Content-Type': 'application/json',
          ...adsbAuthHeaders()
        },
        body: JSON.stringify({ rejection_reason: reason })
      });
      if (res.ok) {
        setOverrideMessage({
          type: 'success',
          text: `Rejected verification request for aircraft ${item.hex}.`
        });
        fetchOverrides();
      } else {
        const d = await res.json().catch(() => ({}));
        setOverrideMessage({ type: 'error', text: d.detail || 'Failed to reject request.' });
      }
    } catch (err) {
      console.error("Reject error:", err);
      setOverrideMessage({ type: 'error', text: 'Network error rejecting verification.' });
    } finally {
      setActionLoadingId(null);
    }
  };

  const handleDeleteOverride = async (hexCode) => {
    if (!window.confirm(`Are you sure you want to revert user-verified override for ${hexCode}?`)) return;
    try {
      const res = await fetch(`${ADSB_API_BASE}/aircraft/registry/override/${hexCode}`, {
        method: 'DELETE',
        headers: adsbAuthHeaders()
      });
      if (res.ok) {
        fetchOverrides();
        fetchLiveFlights();
      } else {
        const data = await res.json().catch(() => ({}));
        setOverrideMessage({ type: 'error', text: data.detail || 'Failed to remove the registry override.' });
      }
    } catch (err) {
      console.error("Delete override error:", err);
      setOverrideMessage({ type: 'error', text: 'Network or server error removing the registry override.' });
    }
  };

  const handleEditOverrideInForm = (item) => {
    handleSelectAircraftForOverride(item);
    scrollContainerRef.current?.scrollTo({ top: 0, behavior: 'smooth' });
  };

  const handleClearOverrideForm = () => {
    setOverrideHex('');
    setOverrideReg('');
    setOverrideCountry('');
    setOverrideCat('');
    setOverrideSubCat('Transport');
    setOverrideModel('');
    setOverrideMfr('');
    setOverrideOwner('');
    setOverrideNotes('');
    setOverrideIsVerified(true);
    setSelectedHex(null);
    setOverrideMessage(null);
    setOverrideSearchResults([]);
  };

  const openEdit = (item) => {
    setEditItem(item);
    setEditError(null);
    setEditForm({
      icao_hex: item.icao_hex || '',
      callsign: item.callsign || '',
      category: item.category || 'Commercial',
      aircraft_type: item.aircraft_type || '',
      country: item.country && item.country !== 'Unknown' ? item.country : '',
      notes: item.notes || ''
    });
  };

  const saveEdit = async (e) => {
    e.preventDefault();
    if (!editItem) return;
    const hex = (editForm.icao_hex || '').trim().toUpperCase();
    const callsign = (editForm.callsign || '').trim().toUpperCase();
    if (!hex && !callsign) { setEditError('A flight needs an ICAO HEX or a Callsign.'); return; }
    if (hex && !/^(0X)?[0-9A-F]{6}$/.test(hex.replace(/\s+/g, ''))) { setEditError('ICAO HEX must be 6 hexadecimal digits, for example 7A385C.'); return; }
    setSavingEdit(true);
    setEditError(null);
    try {
      const res = await fetch(`${ADSB_API_BASE}/watchlist/${editItem.id}`, {
        method: 'PATCH',
        headers: { 'Content-Type': 'application/json', ...adsbAuthHeaders() },
        body: JSON.stringify({
          icao_hex: hex, callsign,
          category: editForm.category,
          aircraft_type: (editForm.aircraft_type || '').trim() || null,
          country: (editForm.country || '').trim() || null,
          notes: (editForm.notes || '').trim() || null
        })
      });
      const data = await res.json().catch(() => ({}));
      if (res.ok) {
        setEditItem(null);
        setMessage({ type: 'success', text: `Updated ${callsign || hex}. Alerts use the new details within about a minute.` });
        fetchWatchlistAndNotify();
      } else {
        setEditError(data.detail || 'Could not save the changes.');
      }
    } catch (err) {
      setEditError('Network or server error.');
    } finally {
      setSavingEdit(false);
    }
  };

  const toggleHistory = async (item) => {
    if (expandedId === item.id) { setExpandedId(null); return; }
    setExpandedId(item.id);
    setHistoryById((h) => ({ ...h, [item.id]: { loading: true } }));
    try {
      const res = await fetch(`${ADSB_API_BASE}/watchlist/${item.id}/history?hours=24`, { headers: adsbAuthHeaders() });
      const data = await res.json();
      setHistoryById((h) => ({ ...h, [item.id]: res.ok ? data : { error: data.detail || 'Could not load history.' } }));
    } catch (err) {
      setHistoryById((h) => ({ ...h, [item.id]: { error: 'Network or server error.' } }));
    }
  };

  const handleDeleteWatchlist = async (id) => {
    if (!window.confirm("Are you sure you want to remove this flight from the global watchlist?")) return;
    try {
      const res = await fetch(`${ADSB_API_BASE}/watchlist/${id}`, {
        method: 'DELETE',
        headers: adsbAuthHeaders()
      });
      if (res.ok) {
        fetchWatchlistAndNotify();
      } else {
        const data = await res.json().catch(() => ({}));
        setMessage({ type: 'error', text: data.detail || 'Failed to remove this watchlist entry.' });
      }
    } catch (err) {
      console.error("Delete failed:", err);
      setMessage({ type: 'error', text: 'Network or server error removing this watchlist entry.' });
    }
  };

  const handleToggleActive = async (id) => {
    try {
      const res = await fetch(`${ADSB_API_BASE}/watchlist/${id}/toggle`, {
        method: 'PATCH',
        headers: adsbAuthHeaders()
      });
      if (res.ok) {
        fetchWatchlistAndNotify();
      } else {
        const data = await res.json().catch(() => ({}));
        setMessage({ type: 'error', text: data.detail || 'Failed to update the watchlist entry.' });
      }
    } catch (err) {
      console.error("Toggle failed:", err);
      setMessage({ type: 'error', text: 'Network or server error updating the watchlist entry.' });
    }
  };

  return (
    <div ref={scrollContainerRef} className={`p-6 pb-24 h-full w-full overflow-y-auto custom-scrollbar flex flex-col gap-6 font-sans ${t.page}`}>
      
      {/* Top Header */}
      <div className={`flex flex-col lg:flex-row justify-between items-start lg:items-center border-b pb-4 gap-4 ${t.borderDim}`}>
        <div className="flex-shrink-0">
          <h1 className={`text-2xl font-bold tracking-tight flex items-center gap-2.5 ${t.heading}`}>
            <RadioIcon className="w-7 h-7 text-amber-500 animate-pulse" />
            Watchlist
          </h1>
          <p className={`text-xs mt-0.5 ${t.muted}`}>
            User Preferences Window
          </p>
        </div>

        {/* Tab Buttons & Refresh */}
        <div className="flex items-center gap-3 flex-wrap">
          <div className={`flex p-1 rounded-xl border flex-wrap items-center gap-1 ${t.card}`}>
            <button
              onClick={() => setActiveTab('watchlist')}
              className={`px-4 py-2 rounded-lg text-xs font-bold transition-all flex items-center gap-2 ${
                activeTab === 'watchlist'
                  ? 'bg-amber-500 text-black shadow-lg shadow-amber-500/20'
                  : t.tabInactive
              }`}
            >
              <span>⭐</span> Flights of Interest ({watchlist.length})
            </button>
            <button
              onClick={() => setActiveTab('registry_overrides')}
              className={`px-4 py-2 rounded-lg text-xs font-bold transition-all flex items-center gap-2 ${
                activeTab === 'registry_overrides'
                  ? 'bg-blue-600 text-white shadow-lg shadow-blue-500/20'
                  : t.tabInactive
              }`}
            >
              <span>🛡️</span> Master Registry Overrides ({overridesList.length})
            </button>
            <button
              onClick={() => setActiveTab('alert_settings')}
              className={`px-4 py-2 rounded-lg text-xs font-bold transition-all flex items-center gap-2 ${
                activeTab === 'alert_settings'
                  ? 'bg-emerald-600 text-white shadow-lg shadow-emerald-500/20'
                  : t.tabInactive
              }`}
            >
              <span>🔔</span> Alert settings
            </button>
            <button
              onClick={() => setActiveTab('zone_alerts')}
              className={`px-4 py-2 rounded-lg text-xs font-bold transition-all flex items-center gap-2 ${
                activeTab === 'zone_alerts'
                  ? 'bg-purple-600 text-white shadow-lg shadow-purple-500/20'
                  : t.tabInactive
              }`}
            >
              <span>◩</span> Zone alerts
            </button>
            <button
              onClick={() => setActiveTab('flight_recovery')}
              className={`px-4 py-2 rounded-lg text-xs font-bold transition-all flex items-center gap-2 ${
                activeTab === 'flight_recovery'
                  ? 'bg-cyan-600 text-white shadow-lg shadow-cyan-500/20'
                  : t.tabInactive
              }`}
            >
              <span>🛰️</span> Flight Recovery
            </button>
          </div>

          <button
            onClick={() => {
              if (activeTab === 'watchlist') fetchWatchlist();
              else fetchOverrides();
            }}
            className={`flex items-center gap-2 px-3 py-2 rounded-lg text-xs transition-colors border font-semibold ${
              isDark ? 'bg-slate-800 hover:bg-slate-700 text-slate-200 border-slate-700' : 'bg-slate-100 hover:bg-slate-200 text-slate-700 border-slate-300'
            }`}
          >
            <RefreshIcon className={`w-3.5 h-3.5 ${loading || loadingOverrides ? 'animate-spin' : ''}`} />
            Refresh
          </button>
        </div>
      </div>

      {/* ══════════════════════════════════════════════════════════════════════════
          TAB 1: WATCHLIST (FLIGHTS OF INTEREST)
          ══════════════════════════════════════════════════════════════════════════ */}
      {activeTab === 'watchlist' && (
        <>
          {editItem && (
            <div className="fixed inset-0 z-50 flex items-center justify-center bg-black/70 p-4" onClick={() => setEditItem(null)}>
              <form
                onSubmit={saveEdit}
                onClick={(e) => e.stopPropagation()}
                className={`w-full max-w-md rounded-xl border p-5 flex flex-col gap-3 ${isDark ? 'bg-[#0b101b] border-amber-500/30 text-slate-100' : 'bg-white border-amber-300 text-slate-900'}`}
              >
                <div className="flex items-center justify-between">
                  <h3 className="text-sm font-bold">Edit flight of interest</h3>
                  <button type="button" onClick={() => setEditItem(null)} className="text-slate-400 hover:text-slate-200 text-lg leading-none">×</button>
                </div>
                <p className={`text-[11px] ${t.muted}`}>
                  Add or correct the callsign / ICAO hex later. Alerts pick up the change within about a minute.
                </p>
                {editItem.suggested_hex && !editItem.icao_hex && !editForm.icao_hex && (
                  <button
                    type="button"
                    onClick={() => setEditForm((f) => ({ ...f, icao_hex: editItem.suggested_hex }))}
                    className="text-left text-[11px] px-3 py-2 rounded-lg border border-emerald-500/40 bg-emerald-500/10 text-emerald-300"
                  >
                    Seen on the air as ICAO hex <b className="font-mono">{editItem.suggested_hex}</b> — click to use it
                  </button>
                )}
                <div className="grid grid-cols-2 gap-2">
                  <div className="flex flex-col gap-1">
                    <label className={`text-[10px] font-medium ${t.muted}`}>ICAO HEX ID</label>
                    <input value={editForm.icao_hex || ''} onChange={(e) => setEditForm((f) => ({ ...f, icao_hex: e.target.value.toUpperCase() }))}
                      placeholder="e.g. 7A385C" className={`border rounded-lg px-3 py-2 text-xs font-mono focus:outline-none focus:border-amber-500 ${t.input}`} />
                  </div>
                  <div className="flex flex-col gap-1">
                    <label className={`text-[10px] font-medium ${t.muted}`}>Callsign</label>
                    <input value={editForm.callsign || ''} onChange={(e) => setEditForm((f) => ({ ...f, callsign: e.target.value.toUpperCase() }))}
                      placeholder="e.g. KA2700" className={`border rounded-lg px-3 py-2 text-xs font-mono focus:outline-none focus:border-amber-500 ${t.input}`} />
                  </div>
                </div>
                <div className="grid grid-cols-2 gap-2">
                  <div className="flex flex-col gap-1">
                    <label className={`text-[10px] font-medium ${t.muted}`}>Category</label>
                    <select value={editForm.category || 'Commercial'} onChange={(e) => setEditForm((f) => ({ ...f, category: e.target.value }))}
                      className={`border rounded-lg px-3 py-2 text-xs focus:outline-none focus:border-amber-500 ${t.input}`}>
                      {['Commercial', 'Military', 'VIP', 'Private', 'Cargo', 'UAV', 'Other'].map((c) => <option key={c} value={c}>{c}</option>)}
                    </select>
                  </div>
                  <div className="flex flex-col gap-1">
                    <label className={`text-[10px] font-medium ${t.muted}`}>Aircraft type</label>
                    <input value={editForm.aircraft_type || ''} onChange={(e) => setEditForm((f) => ({ ...f, aircraft_type: e.target.value }))}
                      placeholder="e.g. A320" className={`border rounded-lg px-3 py-2 text-xs focus:outline-none focus:border-amber-500 ${t.input}`} />
                  </div>
                </div>
                <div className="flex flex-col gap-1">
                  <label className={`text-[10px] font-medium ${t.muted}`}>Country</label>
                  <input value={editForm.country || ''} onChange={(e) => setEditForm((f) => ({ ...f, country: e.target.value }))}
                    className={`border rounded-lg px-3 py-2 text-xs focus:outline-none focus:border-amber-500 ${t.input}`} />
                </div>
                <div className="flex flex-col gap-1">
                  <label className={`text-[10px] font-medium ${t.muted}`}>Notes</label>
                  <textarea rows={2} value={editForm.notes || ''} onChange={(e) => setEditForm((f) => ({ ...f, notes: e.target.value }))}
                    className={`border rounded-lg px-3 py-2 text-xs focus:outline-none focus:border-amber-500 ${t.input}`} />
                </div>
                {editError && <div className="text-[11px] text-rose-400">{editError}</div>}
                <div className="flex justify-end gap-2">
                  <button type="button" onClick={() => setEditItem(null)} className={`px-3 py-1.5 rounded-lg border text-xs ${t.neutralBadge}`}>Cancel</button>
                  <button type="submit" disabled={savingEdit} className="px-3 py-1.5 rounded-lg bg-amber-500 text-black text-xs font-bold disabled:opacity-60">
                    {savingEdit ? 'Saving…' : 'Save changes'}
                  </button>
                </div>
              </form>
            </div>
          )}
          {/* Main Container: 1/4 Left Form, 3/4 Right Table */}
          <div className="grid grid-cols-1 lg:grid-cols-12 gap-6">

            {/* LEFT COLUMN: Add Aircraft of Interest */}
            <div className={`lg:col-span-3 border rounded-xl p-5 flex flex-col gap-4 shadow-xl ${t.card}`}>
              <div className={`border-b pb-3 ${t.borderDim}`}>
                <h2 className="text-base font-semibold text-amber-400 flex items-center gap-2">
                  <PlusIcon className="w-4 h-4" />
                  Add Aircraft of Interest
                </h2>
                <p className={`text-[11px] mt-1 ${t.muted}`}>
                  Search database (live/history) or define new flight for future detection.
                </p>
              </div>

              {message && (
                <div className={`p-3 rounded-lg text-xs font-medium ${
                  message.type === 'success' ? 'bg-emerald-950/60 border border-emerald-500/40 text-emerald-300' : 'bg-rose-950/60 border border-rose-500/40 text-rose-300'
                }`}>
                  {message.text}
                </div>
              )}

              {/* Search Box */}
              <div className="flex flex-col gap-1.5 relative">
                <label className={`text-[11px] font-semibold uppercase tracking-wider ${t.muted}`}>Search DB First</label>
                <div className="flex gap-2">
                  <input
                    type="text"
                    value={searchQuery}
                    onChange={(e) => {
                      const query = e.target.value;
                      setSearchQuery(query);
                      searchRequestRef.current += 1;
                      setSearchResults([]);
                      setIsSearching(false);
                      clearTimeout(searchDebounceRef.current);
                      searchDebounceRef.current = setTimeout(() => handleSearchCandidates(query), 250);
                    }}
                    onKeyDown={(e) => {
                      if (e.key === 'Enter') {
                        e.preventDefault();
                        handleSearchCandidates(searchQuery);
                      }
                    }}
                    placeholder="Enter HEX or Callsign..."
                    className={`flex-1 border rounded-lg px-3 py-2 text-xs focus:outline-none focus:border-amber-500 ${t.input}`}
                  />
                  <button
                    type="button"
                    onClick={() => handleSearchCandidates(searchQuery)}
                    className="px-3 py-2 bg-amber-500/15 hover:bg-amber-500/25 text-amber-400 border border-amber-500/30 font-semibold rounded-lg text-xs flex items-center gap-1 transition-colors"
                  >
                    <SearchIcon className="w-3.5 h-3.5" />
                  </button>
                </div>

                {/* Search Results Dropdown */}
                {searchResults.length > 0 && (
                  <div className={`border border-amber-500/40 rounded-lg p-2 max-h-56 overflow-y-auto flex flex-col gap-1 shadow-2xl z-20 mt-1 ${isDark ? 'bg-[#0F1A2E]' : 'bg-white'}`}>
                    <div className={`text-[10px] font-bold text-amber-400 px-2 py-1 flex justify-between items-center border-b ${t.borderDim}`}>
                      <span>SELECT MATCHING AIRCRAFT ({searchResults.length}):</span>
                      <span className={`text-[9px] font-normal ${t.muted}`}>Click to auto-fill</span>
                    </div>
                    {searchResults.map((res, idx) => (
                      <div
                        key={idx}
                        onClick={() => selectSearchResult(res)}
                        className="flex justify-between items-center p-2.5 hover:bg-amber-500/10 hover:border-amber-500/30 border border-transparent rounded-md cursor-pointer text-xs transition-all"
                      >
                        <div>
                          <div className="font-mono text-amber-400 font-bold text-xs">
                            {res.callsign || res.icao_hex}
                          </div>
                          <div className={`text-[10px] mt-0.5 ${t.muted}`}>
                            HEX: <span className={`font-mono ${t.body}`}>{res.icao_hex}</span>
                            {res.model && <span> • {res.model}</span>}
                            {res.country && <span> • {res.country}</span>}
                          </div>
                        </div>
                        <span className={`px-2 py-0.5 rounded text-[9px] font-bold uppercase ${
                          res.source.includes('Live') ? 'bg-emerald-950 text-emerald-400 border border-emerald-800' :
                          res.source.includes('Master') ? 'bg-purple-950 text-purple-300 border border-purple-800' :
                          t.neutralBadge
                        }`}>
                          {res.source}
                        </span>
                      </div>
                    ))}
                  </div>
                )}
              </div>

              {/* Add Form */}
              <form onSubmit={handleAddWatchlist} className="flex flex-col gap-3">
                <div className="grid grid-cols-2 gap-2">
                  <div className="flex flex-col gap-1">
                    <label className={`text-[10px] font-medium ${t.muted}`}>ICAO HEX ID (optional)</label>
                    <input
                      type="text"
                      value={inputHex}
                      onChange={(e) => setInputHex(e.target.value.toUpperCase())}
                      placeholder="e.g. 41ABC3"
                      className={`border rounded-lg px-3 py-2 text-xs font-mono focus:outline-none focus:border-amber-500 ${t.input}`}
                    />
                  </div>
                  <div className="flex flex-col gap-1">
                    <label className={`text-[10px] font-medium ${t.muted}`}>Callsign (optional)</label>
                    <input
                      type="text"
                      value={inputCallsign}
                      onChange={(e) => setInputCallsign(e.target.value.toUpperCase())}
                      placeholder="e.g. KA2700"
                      className={`border rounded-lg px-3 py-2 text-xs font-mono focus:outline-none focus:border-amber-500 ${t.input}`}
                    />
                  </div>
                </div>

                <div className="grid grid-cols-2 gap-2">
                  <div className="flex flex-col gap-1">
                    <label className={`text-[10px] font-medium ${t.muted}`}>Category</label>
                    <select
                      value={category}
                      onChange={handleCategoryChange}
                      className={`border rounded-lg px-3 py-2 text-xs focus:outline-none focus:border-amber-500 ${t.input}`}
                    >
                      {Object.keys(categoryOptions).map(cat => (
                        <option key={cat} value={cat}>{cat}</option>
                      ))}
                    </select>
                  </div>
                  <div className="flex flex-col gap-1">
                    <label className={`text-[10px] font-medium ${t.muted}`}>Sub-Category</label>
                    <select
                      value={subCategory}
                      onChange={(e) => setSubCategory(e.target.value)}
                      className={`border rounded-lg px-3 py-2 text-xs focus:outline-none focus:border-amber-500 ${t.input}`}
                    >
                      {(categoryOptions[category] || ['Others']).map(sub => (
                        <option key={sub} value={sub}>{sub}</option>
                      ))}
                    </select>
                  </div>
                </div>

                <div className="flex flex-col gap-1">
                  <label className={`text-[10px] font-medium ${t.muted}`}>Notes / Remarks</label>
                  <textarea
                    rows={2}
                    value={notes}
                    onChange={(e) => setNotes(e.target.value)}
                    placeholder="Reason for tracking / description..."
                    className={`border rounded-lg px-3 py-2 text-xs focus:outline-none focus:border-amber-500 resize-none ${t.input}`}
                  />
                </div>

                <button
                  type="submit"
                  disabled={submitting}
                  className="w-full mt-2 py-2.5 bg-gradient-to-r from-amber-500 to-amber-600 hover:from-amber-400 hover:to-amber-500 text-slate-950 font-bold rounded-lg text-xs transition-all shadow-lg shadow-amber-500/20 disabled:opacity-50"
                >
                  {submitting ? 'Adding...' : 'Add to Global Watchlist'}
                </button>
              </form>
            </div>

            {/* RIGHT COLUMN: KPI Cards + Filter Bar + Table (3/4 Screen Width) */}
            <div className="lg:col-span-9 flex flex-col gap-6">

              {/* TOP 4 SUMMARY CARDS */}
              <div className="grid grid-cols-2 sm:grid-cols-4 gap-4">
                <div className={`border rounded-xl p-4 flex items-center justify-between shadow-lg ${t.card}`}>
                  <div>
                    <div className={`text-[10px] font-semibold uppercase tracking-wider ${t.muted}`}>Total Flights of Interest</div>
                    <div className={`text-2xl font-bold mt-1 ${t.heading}`}>{summary.total_count}</div>
                    <div className={`text-[10px] mt-0.5 ${t.muted2}`}>Active Watchlist</div>
                  </div>
                  <div className="w-10 h-10 rounded-lg bg-amber-500/10 border border-amber-500/30 flex items-center justify-center text-amber-400">
                    <PlaneIcon className="w-5 h-5" />
                  </div>
                </div>

                <div className={`border rounded-xl p-4 flex items-center justify-between shadow-lg ${t.card}`}>
                  <div>
                    <div className={`text-[10px] font-semibold uppercase tracking-wider ${t.muted}`}>Live Tracked Flights</div>
                    <div className="text-2xl font-bold text-emerald-400 mt-1">{summary.live_tracked_count}</div>
                    <div className="text-[10px] text-emerald-500 mt-0.5 flex items-center gap-1">
                      <span className="w-1.5 h-1.5 rounded-full bg-emerald-400 animate-ping"></span>
                      Active Telemetry
                    </div>
                  </div>
                  <div className="w-10 h-10 rounded-lg bg-emerald-500/10 border border-emerald-500/30 flex items-center justify-center text-emerald-400">
                    <RadioIcon className="w-5 h-5" />
                  </div>
                </div>

                <div className={`border rounded-xl p-4 flex items-center justify-between shadow-lg ${t.card}`}>
                  <div>
                    <div className={`text-[10px] font-semibold uppercase tracking-wider ${t.muted}`}>Category Breakdown</div>
                    <div className={`text-xs font-medium mt-2 space-y-0.5 ${t.body2}`}>
                      <div>Mil: <span className="font-bold text-red-400">{summary.military_count}</span> · VIP: <span className="font-bold text-purple-400">{summary.private_vip_count}</span></div>
                      <div>Comm: <span className="font-bold text-blue-400">{summary.commercial_count}</span> · Others: <span className={`font-bold ${t.muted}`}>{summary.others_count}</span></div>
                    </div>
                  </div>
                  <div className="w-10 h-10 rounded-lg bg-blue-500/10 border border-blue-500/30 flex items-center justify-center text-blue-400">
                    <TagIcon className="w-5 h-5" />
                  </div>
                </div>

                <div className={`border rounded-xl p-4 flex items-center justify-between shadow-lg ${t.card}`}>
                  <div>
                    <div className={`text-[10px] font-semibold uppercase tracking-wider ${t.muted}`}>Active Anomalies Count</div>
                    <div className="text-2xl font-bold text-red-400 mt-1">{summary.anomalies_count}</div>
                    <div className="text-[10px] text-red-400/80 mt-0.5">Elevated to CRITICAL</div>
                  </div>
                  <div className="w-10 h-10 rounded-lg bg-red-500/10 border border-red-500/30 flex items-center justify-center text-red-400">
                    <AlertTriangleIcon className="w-5 h-5" />
                  </div>
                </div>
              </div>

              {/* SEARCH & FILTERS BAR */}
              <div className={`border rounded-xl p-3 flex flex-wrap gap-3 items-center justify-between shadow-lg ${t.card}`}>
                <div className="flex-1 min-w-[200px] relative">
                  <SearchIcon className={`w-4 h-4 absolute left-3 top-2.5 ${t.muted2}`} />
                  <input
                    type="text"
                    value={tableFilter}
                    onChange={(e) => setTableFilter(e.target.value)}
                    placeholder="Search watchlist by Callsign, HEX, Route, Country, Notes..."
                    className={`w-full border rounded-lg pl-9 pr-3 py-1.5 text-xs focus:outline-none focus:border-amber-500 ${t.input}`}
                  />
                </div>

                <div className="flex flex-wrap items-center gap-2">
                  <select
                    value={categoryFilter}
                    onChange={(e) => setCategoryFilter(e.target.value)}
                    className={`border rounded-lg px-2.5 py-1.5 text-xs focus:outline-none focus:border-amber-500 ${t.input}`}
                  >
                    <option value="all">All Categories</option>
                    <option value="Military">Military</option>
                    <option value="Private/VIP">Private/VIP</option>
                    <option value="Commercial">Commercial</option>
                    <option value="Others">Others</option>
                  </select>

                  <select
                    value={statusFilter}
                    onChange={(e) => setStatusFilter(e.target.value)}
                    className={`border rounded-lg px-2.5 py-1.5 text-xs focus:outline-none focus:border-amber-500 ${t.input}`}
                  >
                    <option value="all">All Statuses</option>
                    <option value="Live Tracked">Live Tracked</option>
                    <option value="Untracked">Not Tracked as of now</option>
                  </select>
                </div>
              </div>

              {/* MAIN WATCHLIST TABLE */}
              <div className={`border rounded-xl overflow-hidden shadow-xl flex flex-col ${t.card}`}>
                <div className={`px-5 py-3.5 border-b flex justify-between items-center ${t.borderDim} ${t.strip}`}>
                  <div className="flex items-center gap-2">
                    <EyeIcon className="w-4 h-4 text-amber-400" />
                    <h3 className={`text-xs font-bold tracking-wide uppercase ${t.heading}`}>
                      Tracked Flights of Interest & Live Telemetry
                    </h3>
                  </div>
                  <span className={`text-[11px] ${t.muted}`}>
                    Showing {filteredWatchlist.length} of {watchlist.length} flights
                  </span>
                </div>

                <div className="overflow-x-auto">
                  <table className="w-full text-left border-collapse">
                    <thead>
                      <tr className={`border-b text-[10px] font-bold uppercase tracking-wider ${t.borderDim} ${t.muted} ${t.thead}`}>
                        <th className="py-3 px-4">Aircraft (HEX / Callsign)</th>
                        <th className="py-3 px-4">Category</th>
                        <th className="py-3 px-4">Status</th>
                        <th className="py-3 px-4">On task (ADS-B) · 24 h</th>
                        <th className="py-3 px-4">Route (Origin → Dest)</th>
                        <th className="py-3 px-4">Altitude & Speed</th>
                        <th className="py-3 px-4">Border / POS</th>
                        <th className="py-3 px-4 text-center">Anomalies</th>
                        <th className="py-3 px-4">Added By</th>
                        <th className="py-3 px-4 text-right">Actions</th>
                      </tr>
                    </thead>
                    <tbody className={`divide-y text-xs ${t.divide}`}>
                      {filteredWatchlist.length === 0 ? (
                        <tr>
                          <td colSpan={10} className={`text-center py-12 ${t.muted2}`}>
                            {watchlist.length === 0
                              ? "No aircraft in global watchlist. Use the panel on the left to add flights."
                              : "No flights match your search / filter criteria."}
                          </td>
                        </tr>
                      ) : (
                        filteredWatchlist.map((item) => (
                          <React.Fragment key={item.id}>
                          <tr
                            onClick={(e) => handleSelectAndZoom(item, e)}
                            className={`cursor-pointer transition-colors ${t.rowHover}`}
                            title="Click row to focus flight on map"
                          >
                            <td className="py-3 px-4">
                              <div className="font-bold text-amber-400 font-mono text-xs">{item.callsign || '—'}</div>
                              <div className={`text-[10px] font-mono mt-0.5 ${t.muted}`}>HEX: {item.icao_hex || '—'}</div>
                              {item.notes && <div className={`text-[10px] italic mt-0.5 max-w-[140px] truncate ${t.muted2}`}>{item.notes}</div>}
                            </td>
                            <td className="py-3 px-4">
                              <span className={`px-2 py-0.5 rounded text-[10px] font-bold uppercase ${
                                item.category?.includes('Military') ? 'bg-red-500/20 text-red-400 border border-red-500/30' :
                                item.category?.includes('VIP') ? 'bg-purple-500/20 text-purple-400 border border-purple-500/30' :
                                'bg-blue-500/20 text-blue-400 border border-blue-500/30'
                              }`}>
                                {item.category || 'Commercial'}
                              </span>
                              <div className={`text-[10px] mt-1 ${t.muted}`}>{item.sub_category || '—'}</div>
                            </td>
                            <td className="py-3 px-4">
                              {item.status === 'Live Tracked' ? (
                                <span className="inline-flex items-center gap-1.5 px-2 py-0.5 rounded bg-emerald-950/80 border border-emerald-500/40 text-emerald-400 font-bold text-[10px]">
                                  <span className="w-1.5 h-1.5 rounded-full bg-emerald-400 animate-ping"></span>
                                  Live Tracked
                                </span>
                              ) : (
                                <span className={`px-2 py-0.5 rounded border text-[10px] ${t.neutralBadge}`}>
                                  Not tracked
                                </span>
                              )}
                            </td>
                            <td className="py-3 px-4">
                              {item.on_air_now ? (
                                <span className="inline-flex items-center gap-1.5 px-2 py-0.5 rounded bg-amber-950/80 border border-amber-500/40 text-amber-300 text-[10px] font-bold">
                                  <span className="w-1.5 h-1.5 rounded-full bg-amber-400 animate-ping"></span>
                                  ON TASK NOW
                                </span>
                              ) : (
                                <span className={`text-[10px] ${t.muted}`}>
                                  {item.last_on_task ? `Last on task ${formatDate(item.last_on_task)}` : 'Not seen yet'}
                                </span>
                              )}
                              <div className={`text-[10px] mt-1 ${t.muted2}`}>
                                {item.sorties_24h || 0} on task in last 24 h
                                {(item.sorties_24h || 0) > 0 && (
                                  <button
                                    onClick={(e) => { e.stopPropagation(); toggleHistory(item); }}
                                    className="ml-2 underline text-blue-400 hover:text-blue-300"
                                  >
                                    {expandedId === item.id ? 'hide' : 'history'}
                                  </button>
                                )}
                              </div>
                            </td>
                            <td className="py-3 px-4">
                              <div className={`flex items-center gap-1 text-xs ${t.body}`}>
                                <span>✈</span>
                                <span>{item.route || item.country || 'Unknown'}</span>
                              </div>
                            </td>
                            <td className="py-3 px-4">
                              <div className={`font-mono text-xs ${t.body}`}>{item.altitude ? `${formatNumber(item.altitude)} ft` : '—'}</div>
                              <div className={`text-[10px] font-mono ${t.muted}`}>{item.speed ? `${formatNumber(item.speed)} kts` : '—'}</div>
                            </td>
                            <td className="py-3 px-4">
                              <div className={`text-xs ${t.body}`}>{item.border_proximity || 'NONE'}</div>
                              <div className={`text-[10px] ${t.muted}`}>{item.country || '—'}</div>
                            </td>
                            <td className="py-3 px-4 text-center">
                              <span className={`px-2 py-0.5 rounded text-[10px] font-bold ${
                                (item.anomalies_count || 0) > 0 ? 'bg-red-500/20 text-red-400 border border-red-500/30 font-mono' : t.muted2
                              }`}>
                                {item.anomalies_count || 0}
                              </span>
                            </td>
                            <td className="py-3 px-4">
                              {item.added_by_known ? (
                                <>
                                  <div className={`text-[11px] font-semibold ${t.body}`}>{item.added_by_name || item.added_by_email}</div>
                                  {item.added_by_name && item.added_by_email && <div className={`text-[10px] ${t.muted}`}>{item.added_by_email}</div>}
                                </>
                              ) : (
                                <div className={`text-[11px] italic ${t.muted}`} title="This entry was added before the system recorded which account added it">Not recorded{item.added_by ? ` (${item.added_by})` : ''}</div>
                              )}
                              <div className="text-[9px] mt-0.5">
                                <span className={`px-1.5 py-0.5 rounded border ${item.visibility === 'private' ? 'border-purple-500/40 text-purple-400' : 'border-slate-500/40 text-slate-400'}`}>
                                  {item.visibility === 'private' ? 'Private' : 'Shared'}
                                </span>
                              </div>
                              <div className={`text-[9px] mt-0.5 ${t.muted2}`}>
                                {item.created_at ? formatDate(item.created_at) : '—'}
                              </div>
                            </td>
                            <td className="py-3 px-4 text-right">
                              <div className="flex items-center justify-end gap-2" onClick={(e) => e.stopPropagation()}>
                                <button
                                  onClick={(e) => handleSelectAndZoom(item, e)}
                                  className="p-1.5 rounded-lg bg-blue-500/10 border border-blue-500/30 text-blue-400 hover:bg-blue-500/20 transition-colors"
                                  title="Focus & Zoom on Map"
                                >
                                  <EyeIcon className="w-3.5 h-3.5" />
                                </button>
                                {item.can_edit && (
                                <button
                                  onClick={() => openEdit(item)}
                                  className="p-1.5 rounded-lg bg-amber-500/10 border border-amber-500/30 text-amber-400 hover:bg-amber-500/20 transition-colors text-[11px] leading-none"
                                  title="Edit - add or change the callsign / ICAO hex and details"
                                >
                                  ✎
                                </button>
                                )}
                                {item.can_edit && (
                                <button
                                  onClick={() => handleToggleActive(item.id)}
                                  className={`p-1.5 rounded-lg border transition-colors ${
                                    item.is_active !== false
                                      ? 'bg-emerald-500/10 border-emerald-500/30 text-emerald-400 hover:bg-emerald-500/20'
                                      : isDark
                                        ? 'bg-slate-800 border-slate-700 text-slate-500 hover:bg-slate-700'
                                        : 'bg-slate-100 border-slate-300 text-slate-400 hover:bg-slate-200'
                                  }`}
                                  title="Toggle active tracking status"
                                >
                                  <UserCheckIcon className="w-3.5 h-3.5" />
                                </button>
                                )}
                                {item.can_edit && (
                                <button
                                  onClick={() => handleDeleteWatchlist(item.id)}
                                  className="p-1.5 rounded-lg bg-rose-500/10 border border-rose-500/30 text-rose-400 hover:bg-rose-500/20 transition-colors"
                                  title="Remove from Watchlist"
                                >
                                  <TrashIcon className="w-3.5 h-3.5" />
                                </button>
                                )}
                              </div>
                            </td>
                          </tr>
                          {expandedId === item.id && (
                            <tr>
                              <td colSpan={10} className={`px-6 py-3 ${t.muted}`}>
                                {(() => {
                                  const h = historyById[item.id];
                                  if (!h || h.loading) return <span className="text-[11px]">Loading on-task history…</span>;
                                  if (h.error) return <span className="text-[11px] text-rose-400">{h.error}</span>;
                                  if (!h.sightings || h.sightings.length === 0) return <span className="text-[11px]">No ADS-B emission seen in the last 24 hours.</span>;
                                  return (
                                    <div className="text-[11px] font-mono">
                                      <div className="font-bold mb-1">On task in the last 24 h ({h.count}):</div>
                                      {h.sightings.map((sg) => (
                                        <div key={sg.id} className="flex flex-wrap gap-x-4 gap-y-0.5">
                                          <span>{formatDate(sg.first_seen)} → {sg.on_air_now ? 'now' : formatDate(sg.last_seen)}</span>
                                          <span>{sg.duration_min} min</span>
                                          <span>{sg.hex || ''} {sg.callsign || ''}</span>
                                          <span>{sg.first_lat != null ? `${Number(sg.first_lat).toFixed(2)}, ${Number(sg.first_lon).toFixed(2)}` : ''} → {sg.last_lat != null ? `${Number(sg.last_lat).toFixed(2)}, ${Number(sg.last_lon).toFixed(2)}` : ''}</span>
                                          <span>{sg.max_alt != null ? `max ${formatNumber(sg.max_alt)} ft` : ''}</span>
                                        </div>
                                      ))}
                                    </div>
                                  );
                                })()}
                              </td>
                            </tr>
                          )}
                          </React.Fragment>
                        ))
                      )}
                    </tbody>
                  </table>
                </div>
              </div>
            </div>
          </div>
        </>
      )}

      {/* ══════════════════════════════════════════════════════════════════════════
          TAB 2: MASTER AIRCRAFT REGISTRY & OVERRIDES
          ══════════════════════════════════════════════════════════════════════════ */}
      {activeTab === 'zone_alerts' && <ZoneAlertsPanel isDark={isDark} />}

      {activeTab === 'alert_settings' && (
        <div className={`border rounded-xl p-5 ${t.card}`}><AlertConfigPanel theme={isDark ? 'dark' : 'light'} /></div>
      )}

      {activeTab === 'flight_recovery' && (
        <FlightRecoveryPanel isDark={isDark} t={t} authUser={authUser} />
      )}

      {activeTab === 'registry_overrides' && (
        <div className="grid grid-cols-1 lg:grid-cols-12 gap-6 animate-fade-in">

          {/* LEFT COLUMN: Add / Override Master Registry Record (1/3 Width) */}
          <div className={`lg:col-span-4 border rounded-xl p-5 flex flex-col gap-4 shadow-xl ${t.card}`}>
            <div className={`border-b pb-3 ${t.borderDim}`}>
              <h2 className="text-base font-semibold text-blue-400 flex items-center gap-2">
                <ShieldCheckIcon className="w-4 h-4" />
                Add / Override Aircraft Metadata
              </h2>
              <p className={`text-[11px] mt-1 ${t.muted}`}>
                Verified records are stored in Master Registry & automatically used for all future flights.
              </p>
            </div>

            {overrideMessage && (
              <div className={`p-3 rounded-lg text-xs font-medium ${
                overrideMessage.type === 'success' ? 'bg-emerald-950/60 border border-emerald-500/40 text-emerald-300' : 'bg-rose-950/60 border border-rose-500/40 text-rose-300'
              }`}>
                {overrideMessage.text}
              </div>
            )}

            {/* Search Master DB Box (Live + History + Master) */}
            <div className="flex flex-col gap-1.5 relative">
              <label className={`text-[11px] font-semibold uppercase tracking-wider ${t.muted}`}>Search Aircraft DB</label>
              <div className="flex gap-2">
                <input
                  type="text"
                  value={overrideSearchQuery}
                  onChange={(e) => {
                    const query = e.target.value;
                    setOverrideSearchQuery(query);
                    overrideSearchRequestRef.current += 1;
                    setOverrideSearchResults([]);
                    setIsSearchingOverride(false);
                    clearTimeout(overrideSearchDebounceRef.current);
                    overrideSearchDebounceRef.current = setTimeout(() => handleSearchOverrideCandidates(query), 250);
                  }}
                  onKeyDown={(e) => {
                    if (e.key === 'Enter') {
                      e.preventDefault();
                      handleSearchOverrideCandidates(overrideSearchQuery);
                    }
                  }}
                  placeholder="Enter HEX or Callsign to query DB..."
                  className={`flex-1 border rounded-lg px-3 py-2 text-xs focus:outline-none focus:border-blue-500 ${t.input}`}
                />
                <button
                  type="button"
                  onClick={() => handleSearchOverrideCandidates(overrideSearchQuery)}
                  className="px-3 py-2 bg-blue-500/15 hover:bg-blue-500/25 text-blue-400 border border-blue-500/30 font-semibold rounded-lg text-xs flex items-center gap-1 transition-colors"
                >
                  <SearchIcon className="w-3.5 h-3.5" />
                </button>
              </div>

              {/* Search Results Dropdown */}
              {overrideSearchResults.length > 0 && (
                <div className={`border border-blue-500/40 rounded-lg p-2 max-h-56 overflow-y-auto flex flex-col gap-1 shadow-2xl z-20 mt-1 ${isDark ? 'bg-[#0F1A2E]' : 'bg-white'}`}>
                  <div className={`text-[10px] font-bold text-blue-400 px-2 py-1 flex justify-between items-center border-b ${t.borderDim}`}>
                    <span>SELECT AIRCRAFT ({overrideSearchResults.length}):</span>
                    <span className={`text-[9px] font-normal ${t.muted}`}>Click to fill form</span>
                  </div>
                  {overrideSearchResults.map((res, idx) => (
                    <div
                      key={idx}
                      onClick={() => selectOverrideSearchResult(res)}
                      className="flex justify-between items-center p-2.5 hover:bg-blue-500/10 hover:border-blue-500/30 border border-transparent rounded-md cursor-pointer text-xs transition-all"
                    >
                      <div>
                        <div className="font-mono text-blue-400 font-bold text-xs">
                          {res.callsign || res.icao_hex}
                        </div>
                        <div className={`text-[10px] mt-0.5 ${t.muted}`}>
                          HEX: <span className={`font-mono ${t.body}`}>{res.icao_hex}</span>
                          {res.country && <span> • {res.country}</span>}
                        </div>
                      </div>
                      <span className={`px-2 py-0.5 rounded text-[9px] font-bold uppercase ${
                        res.source === 'Live' ? 'bg-emerald-950 text-emerald-300 border border-emerald-800' :
                        res.source === 'History' ? 'bg-amber-950 text-amber-300 border border-amber-800' :
                        'bg-blue-950 text-blue-300 border border-blue-800'
                      }`}>
                        {res.source}
                      </span>
                    </div>
                  ))}
                </div>
              )}
            </div>

            {/* Override Form */}
            <form onSubmit={handleSaveOverride} className="flex flex-col gap-3">
              <div className="grid grid-cols-2 gap-2">
                <div className="flex flex-col gap-1">
                  <label className={`text-[10px] font-medium ${t.muted}`}>ICAO HEX ID *</label>
                  <input
                    type="text"
                    required
                    value={overrideHex}
                    onChange={(e) => setOverrideHex(e.target.value.toUpperCase())}
                    placeholder="e.g. 41DFB7"
                    className={`border rounded-lg px-3 py-2 text-xs font-mono focus:outline-none focus:border-blue-500 ${t.input}`}
                  />
                </div>
                <div className="flex flex-col gap-1">
                  <label className={`text-[10px] font-medium ${t.muted}`}>Registration / Tail</label>
                  <input
                    type="text"
                    value={overrideReg}
                    onChange={(e) => setOverrideReg(e.target.value.toUpperCase())}
                    placeholder="e.g. CN-AOF"
                    className={`border rounded-lg px-3 py-2 text-xs font-mono focus:outline-none focus:border-blue-500 ${t.input}`}
                  />
                </div>
              </div>

              <div className="flex flex-col gap-1">
                <label className={`text-[10px] font-medium ${t.muted}`}>Registration Country 🚩</label>
                <input
                  list="country-override-list"
                  type="text"
                  value={overrideCountry}
                  onChange={(e) => setOverrideCountry(e.target.value)}
                  placeholder="e.g. Morocco, Pakistan, India"
                  className={`border rounded-lg px-3 py-2 text-xs focus:outline-none focus:border-blue-500 font-medium ${t.input}`}
                />
                <datalist id="country-override-list">
                  <option value="Unknown">Unknown (not sure / wrongly predicted)</option>
                  {WORLD_COUNTRIES.map(c => (
                    <option key={c.code} value={c.name}>{c.label}</option>
                  ))}
                </datalist>
              </div>

              <div className="grid grid-cols-2 gap-2">
                <div className="flex flex-col gap-1">
                  <label className={`text-[10px] font-medium ${t.muted}`}>Category</label>
                  <select
                    value={overrideCat}
                    onChange={(e) => setOverrideCat(e.target.value)}
                    className={`border rounded-lg px-3 py-2 text-xs focus:outline-none focus:border-blue-500 ${t.input}`}
                  >
                    <option value="">— keep automatic classification —</option>
                    <option value="Military">Military 🛡️</option>
                    <option value="VIP">VIP / Head of State 👑</option>
                    <option value="Commercial">Commercial ✈️</option>
                    <option value="UAV">UAV / Drone 🛸</option>
                    <option value="Private">Private Jet 🛩️</option>
                    <option value="General Aviation">General Aviation</option>
                    <option value="Cargo">Cargo 📦</option>
                    <option value="Other">Other</option>
                  </select>
                </div>
                <div className="flex flex-col gap-1">
                  <label className={`text-[10px] font-medium ${t.muted}`}>Sub-Category</label>
                  <select
                    value={overrideSubCat}
                    onChange={(e) => setOverrideSubCat(e.target.value)}
                    className={`border rounded-lg px-3 py-2 text-xs focus:outline-none focus:border-blue-500 ${t.input}`}
                  >
                    <option value="Transport">Transport / Cargo</option>
                    <option value="Fighter">Fighter / Interceptor</option>
                    <option value="Bomber">Strategic Bomber</option>
                    <option value="Reconnaissance">Reconnaissance / ISR</option>
                    <option value="Helicopter">Helicopter</option>
                    <option value="Tanker">Aerial Tanker</option>
                    <option value="Trainer">Military Trainer</option>
                    <option value="VIP Transport">VIP State</option>
                    <option value="Passenger">Passenger</option>
                    <option value="Cargo">Cargo</option>
                    <option value="Corporate">Corporate / Executive</option>
                    <option value="Private Jet">Private Jet</option>
                    <option value="Drone/UAV">Drone / UAV</option>
                    <option value="Other">Other</option>
                  </select>
                </div>
              </div>

              <div className="grid grid-cols-2 gap-2">
                <div className="flex flex-col gap-1">
                  <label className={`text-[10px] font-medium ${t.muted}`}>Aircraft Model</label>
                  <input
                    type="text"
                    value={overrideModel}
                    onChange={(e) => setOverrideModel(e.target.value)}
                    placeholder="e.g. C-130H, F-16"
                    className={`border rounded-lg px-3 py-2 text-xs focus:outline-none focus:border-blue-500 ${t.input}`}
                  />
                </div>
                <div className="flex flex-col gap-1">
                  <label className={`text-[10px] font-medium ${t.muted}`}>Manufacturer</label>
                  <input
                    type="text"
                    value={overrideMfr}
                    onChange={(e) => setOverrideMfr(e.target.value)}
                    placeholder="e.g. Lockheed Martin"
                    className={`border rounded-lg px-3 py-2 text-xs focus:outline-none focus:border-blue-500 ${t.input}`}
                  />
                </div>
              </div>

              <div className="flex flex-col gap-1">
                <label className={`text-[10px] font-medium ${t.muted}`}>Registered Owner / Operator</label>
                <input
                  type="text"
                  value={overrideOwner}
                  onChange={(e) => setOverrideOwner(e.target.value)}
                  placeholder="e.g. Royal Moroccan Air Force"
                  className={`border rounded-lg px-3 py-2 text-xs focus:outline-none focus:border-blue-500 ${t.input}`}
                />
              </div>

              <div className="flex flex-col gap-1">
                <label className={`text-[10px] font-medium ${t.muted}`}>Verification Notes</label>
                <textarea
                  rows={2}
                  value={overrideNotes}
                  onChange={(e) => setOverrideNotes(e.target.value)}
                  placeholder="Reason for verification / intelligence details..."
                  className={`border rounded-lg px-3 py-2 text-xs focus:outline-none focus:border-blue-500 resize-none ${t.input}`}
                />
              </div>

              {/* Verified Status Toggle (True / False) */}
              <div className={`flex items-center justify-between p-2.5 rounded-lg border ${t.input}`}>
                <div>
                  <label className={`text-[11px] font-semibold ${t.body}`}>Verified Status</label>
                  <div className={`text-[9.5px] ${t.muted}`}>
                    {overrideIsVerified ? '🛡️ Mark as User-Verified (Authoritative)' : '⚠️ Unverified (Draft / Unconfirmed)'}
                  </div>
                </div>
                <button
                  type="button"
                  onClick={() => setOverrideIsVerified(!overrideIsVerified)}
                  className={`relative inline-flex h-5 w-10 flex-shrink-0 cursor-pointer rounded-full border-2 border-transparent transition-colors duration-200 ease-in-out focus:outline-none ${
                    overrideIsVerified ? 'bg-emerald-500' : t.toggleOff
                  }`}
                  title="Toggle verified status"
                >
                  <span
                    className={`inline-block h-4 w-4 transform rounded-full bg-white shadow transition duration-200 ease-in-out ${
                      overrideIsVerified ? 'translate-x-5' : 'translate-x-0'
                    }`}
                  />
                </button>
              </div>

              {/* Admin Direct Approval Option */}
              {isAdmin && (
                <label className="flex items-center gap-2 p-1.5 rounded bg-blue-500/10 border border-blue-500/20 text-[11px] cursor-pointer text-blue-300">
                  <input
                    type="checkbox"
                    checked={adminAutoApprove}
                    onChange={(e) => setAdminAutoApprove(e.target.checked)}
                    className="rounded bg-slate-800 border-slate-700 text-blue-500 focus:ring-0"
                  />
                  <span>Direct Admin Commit (Bypass Approval Queue)</span>
                </label>
              )}

              <div className="flex gap-2 mt-1">
                <button
                  type="submit"
                  disabled={overrideSubmitting}
                  className="flex-1 py-2.5 bg-gradient-to-r from-blue-600 to-indigo-600 hover:from-blue-500 hover:to-indigo-500 text-white font-bold rounded-lg text-xs transition-all shadow-lg shadow-blue-500/20 disabled:opacity-50"
                >
                  {overrideSubmitting ? 'Submitting...' : (isAdmin && adminAutoApprove ? '💾 Save to Master Registry' : '⏳ Submit for Admin Approval')}
                </button>
                <button
                  type="button"
                  onClick={handleClearOverrideForm}
                  className={`px-3 py-2.5 font-semibold rounded-lg text-xs transition-colors border ${
                    isDark ? 'bg-slate-800 hover:bg-slate-700 text-slate-300 border-slate-700' : 'bg-slate-100 hover:bg-slate-200 text-slate-600 border-slate-300'
                  }`}
                  title="Clear form fields"
                >
                  Clear
                </button>
              </div>
              <p className={`text-[10px] leading-relaxed ${t.muted} px-0.5 mt-0.5`}>
                {isAdmin && adminAutoApprove
                  ? "⚡ Direct admin update: immediately updates Master Registry & triggers dynamic rules."
                  : "🛡️ Operator submissions are queued for Administrator approval before updating the Master Registry."}
              </p>
            </form>
          </div>

          {/* RIGHT COLUMN: Overrides / Live Tables & Statistics (2/3 Width) */}
          <div className="lg:col-span-8 flex flex-col gap-4">

            {/* KPI Cards */}
            <div className="grid grid-cols-2 sm:grid-cols-5 gap-3">
              <div className={`border rounded-xl p-3 flex items-center justify-between shadow-lg ${t.card}`}>
                <div>
                  <div className={`text-[9.5px] font-semibold uppercase tracking-wider ${t.muted}`}>User-Verified</div>
                  <div className="text-xl font-bold text-emerald-400 mt-0.5">{overrideCounts.approved ?? overridesList.length}</div>
                  <div className="text-[9.5px] text-emerald-500 mt-0.5">Stage 1 Master DB</div>
                </div>
                <div className="w-8 h-8 rounded-lg bg-emerald-500/10 border border-emerald-500/30 flex items-center justify-center text-emerald-400">
                  <ShieldCheckIcon className="w-4 h-4" />
                </div>
              </div>

              <div className={`border rounded-xl p-3 flex items-center justify-between shadow-lg ${t.card}`}>
                <div>
                  <div className={`text-[9.5px] font-semibold uppercase tracking-wider ${t.muted}`}>Pending Approval</div>
                  <div className="text-xl font-bold text-amber-400 mt-0.5">{overrideCounts.pending || 0}</div>
                  <div className="text-[9.5px] text-amber-400/80 mt-0.5">Admin Review Queue</div>
                </div>
                <div className="w-8 h-8 rounded-lg bg-amber-500/10 border border-amber-500/30 flex items-center justify-center text-amber-400">
                  <ClockIcon className="w-4 h-4" />
                </div>
              </div>

              <div className={`border rounded-xl p-3 flex items-center justify-between shadow-lg ${t.card}`}>
                <div>
                  <div className={`text-[9.5px] font-semibold uppercase tracking-wider ${t.muted}`}>Live Radar</div>
                  <div className="text-xl font-bold text-blue-400 mt-0.5">{liveFlightsList.length}</div>
                  <div className="text-[9.5px] text-blue-400 mt-0.5">Active Telemetry</div>
                </div>
                <div className="w-8 h-8 rounded-lg bg-blue-500/10 border border-blue-500/30 flex items-center justify-center text-blue-400">
                  <RadioIcon className="w-4 h-4" />
                </div>
              </div>

              <div className={`border rounded-xl p-3 flex items-center justify-between shadow-lg ${t.card}`}>
                <div>
                  <div className={`text-[9.5px] font-semibold uppercase tracking-wider ${t.muted}`}>Military Overrides</div>
                  <div className="text-xl font-bold text-red-400 mt-0.5">
                    {overridesList.filter(o => (o.aircraft_category || '').toLowerCase() === 'military').length}
                  </div>
                  <div className="text-[9.5px] text-red-400/80 mt-0.5">Armed Forces</div>
                </div>
                <div className="w-8 h-8 rounded-lg bg-red-500/10 border border-red-500/30 flex items-center justify-center text-red-400">
                  <TagIcon className="w-4 h-4" />
                </div>
              </div>

              <div className={`border rounded-xl p-3 flex items-center justify-between shadow-lg ${t.card}`}>
                <div>
                  <div className={`text-[9.5px] font-semibold uppercase tracking-wider ${t.muted}`}>Master Registry</div>
                  <div className={`text-xl font-bold mt-0.5 ${t.heading}`}>520,000+</div>
                  <div className={`text-[9.5px] mt-0.5 ${t.muted}`}>Global ICAO DB</div>
                </div>
                <div className="w-8 h-8 rounded-lg bg-purple-500/10 border border-purple-500/30 flex items-center justify-center text-purple-400">
                  <PlaneIcon className="w-4 h-4" />
                </div>
              </div>
            </div>

            {/* Search Filter Bar */}
            <div className={`border rounded-xl p-3 flex flex-wrap gap-3 items-center justify-between shadow-lg ${t.card}`}>
              <div className="flex-1 min-w-[240px] relative">
                <SearchIcon className={`w-4 h-4 absolute left-3 top-2.5 ${t.muted2}`} />
                <input
                  type="text"
                  value={overrideTableFilter}
                  onChange={(e) => setOverrideTableFilter(e.target.value)}
                  placeholder="Search by HEX, Callsign, Registration, Country, Category, Model, Owner..."
                  className={`w-full border rounded-lg pl-9 pr-3 py-1.5 text-xs focus:outline-none focus:border-blue-500 ${t.input}`}
                />
              </div>

              {/* 2 Sub-Tabs (Live Flights vs User-Verified Library) */}
              <div className={`flex p-1 rounded-lg border gap-1 ${t.borderDim} ${t.strip}`}>
                <button
                  onClick={() => setOverrideSubTab('live')}
                  className={`px-3 py-1.5 rounded-md text-xs font-bold transition-all flex items-center gap-1.5 ${
                    overrideSubTab === 'live'
                      ? 'bg-blue-600 text-white shadow-md'
                      : t.tabInactive
                  }`}
                >
                  <span>📡</span> All Live Flights ({filteredLiveFlights.length})
                </button>
                <button
                  onClick={() => setOverrideSubTab('verified')}
                  className={`px-3 py-1.5 rounded-md text-xs font-bold transition-all flex items-center gap-1.5 ${
                    overrideSubTab === 'verified'
                      ? 'bg-emerald-600 text-white shadow-md'
                      : t.tabInactive
                  }`}
                >
                  <span>🛡️</span> User-Verified Library ({overridesList.length})
                  {overrideCounts.pending > 0 && (
                    <span className="px-1.5 py-0.5 rounded-full text-[9px] bg-amber-500 text-black font-black animate-pulse">
                      {overrideCounts.pending}
                    </span>
                  )}
                </button>
              </div>
            </div>

            {/* SUB-TAB 1: ALL LIVE FLIGHTS TABLE */}
            {overrideSubTab === 'live' && (
              <div className={`border rounded-xl overflow-hidden shadow-xl flex flex-col ${t.card}`}>
                <div className={`px-5 py-3.5 border-b flex justify-between items-center ${t.borderDim} ${t.strip}`}>
                  <div className="flex items-center gap-2">
                    <RadioIcon className="w-4 h-4 text-blue-400" />
                    <h3 className={`text-xs font-bold tracking-wide uppercase ${t.heading}`}>
                      Live Radar Aircraft — Click Any Row to Edit & Verify
                    </h3>
                  </div>
                  <span className={`text-[11px] ${t.muted}`}>
                    Showing {filteredLiveFlights.length} of {liveFlightsList.length} active live flights
                  </span>
                </div>

                <div className="overflow-x-auto max-h-[520px] custom-scrollbar">
                  <table className="w-full text-left border-collapse">
                    <thead className={`sticky top-0 z-10 ${t.thead}`}>
                      <tr className={`border-b text-[10px] font-bold uppercase tracking-wider ${t.borderDim} ${t.muted}`}>
                        <th className="py-3 px-4">Aircraft (Callsign / HEX / Tail)</th>
                        <th className="py-3 px-4">Country</th>
                        <th className="py-3 px-4">Category</th>
                        <th className="py-3 px-4">Model & Operator</th>
                        <th className="py-3 px-4">Altitude & Speed</th>
                        <th className="py-3 px-4">Border Status</th>
                        <th className="py-3 px-4 text-center">Status</th>
                        <th className="py-3 px-4 text-right">Action</th>
                      </tr>
                    </thead>
                    <tbody className={`divide-y text-xs ${t.divide}`}>
                      {loadingLiveFlights ? (
                        <tr>
                          <td colSpan={8} className={`text-center py-12 ${t.muted}`}>
                            Loading live radar flights...
                          </td>
                        </tr>
                      ) : filteredLiveFlights.length === 0 ? (
                        <tr>
                          <td colSpan={8} className={`text-center py-12 ${t.muted2}`}>
                            {liveFlightsList.length === 0
                              ? "No live flights currently tracked on radar."
                              : "No live flights match your search query."}
                          </td>
                        </tr>
                      ) : (
                        filteredLiveFlights.map((item) => {
                          const isSelected = selectedHex === (item.hex || '').toUpperCase();
                          const isVer = item.is_user_verified;
                          const isPred = !isVer && item.is_country_predicted;
                          const cDisp = item.reg_country ? item.reg_country.replace(/\(predicted\)/i, '').trim() : 'Unknown';

                          return (
                            <tr
                              key={item.hex}
                              onClick={() => handleSelectAircraftForOverride(item)}
                              className={`cursor-pointer transition-colors ${
                                isSelected
                                  ? 'bg-blue-600/20 border-l-4 border-l-blue-500'
                                  : t.rowHover40
                              }`}
                            >
                              <td className="py-3 px-4">
                                <div className="font-bold text-blue-400 font-mono text-xs">{item.callsign || item.hex}</div>
                                <div className={`text-[10px] font-mono mt-0.5 ${t.muted}`}>
                                  HEX: {item.hex} {item.registration && `• ${item.registration}`}
                                </div>
                              </td>
                              <td className="py-3 px-4">
                                <div className="flex items-center gap-1.5">
                                  <span className={`font-medium ${t.body}`}>{cDisp}</span>
                                  {isPred && (
                                    <span className="text-[9px] text-amber-400 font-mono" title="Heuristic prediction">(pred)</span>
                                  )}
                                </div>
                              </td>
                              <td className="py-3 px-4">
                                <span className={`px-2 py-0.5 rounded text-[10px] font-bold uppercase ${
                                  (item.aircraft_category || '').toLowerCase() === 'military' ? 'bg-red-500/20 text-red-400 border border-red-500/30' :
                                  (item.aircraft_category || '').toLowerCase() === 'vip' ? 'bg-purple-500/20 text-purple-400 border border-purple-500/30' :
                                  'bg-blue-500/20 text-blue-400 border border-blue-500/30'
                                }`}>
                                  {item.aircraft_category || 'Commercial'}
                                </span>
                                {item.aircraft_subcategory && (
                                  <div className={`text-[9.5px] mt-0.5 ${t.muted}`}>{item.aircraft_subcategory}</div>
                                )}
                              </td>
                              <td className="py-3 px-4">
                                <div className={`text-xs font-medium ${t.body}`}>{item.aircraft_model || '—'}</div>
                                <div className={`text-[10px] mt-0.5 max-w-[140px] truncate ${t.muted}`}>{item.registered_owner || item.operator_code || '—'}</div>
                              </td>
                              <td className="py-3 px-4">
                                <div className={`font-mono text-xs ${t.body}`}>{item.alt_geom || item.alt_baro ? `${formatNumber(item.alt_geom || item.alt_baro)} ft` : '—'}</div>
                                <div className={`text-[10px] font-mono ${t.muted}`}>{item.ground_speed ? `${formatNumber(item.ground_speed)} kts` : '—'}</div>
                              </td>
                              <td className="py-3 px-4">
                                <div className={`text-xs ${t.body}`}>{borderDistanceKm(item.border_proximity_km) != null ? `${Math.round(borderDistanceKm(item.border_proximity_km))} km` : '—'}</div>
                                <div className={`text-[10px] ${t.muted}`}>{item.border_zone || 'NONE'}</div>
                              </td>
                              <td className="py-3 px-4 text-center">
                                {isVer ? (
                                  <span className="px-2 py-0.5 rounded bg-emerald-500/20 text-emerald-400 border border-emerald-500/30 text-[9.5px] font-semibold">
                                    🛡️ Verified
                                  </span>
                                ) : (
                                  <span className={`px-2 py-0.5 rounded border text-[9.5px] ${t.neutralBadge}`}>
                                    Unverified
                                  </span>
                                )}
                              </td>
                              <td className="py-3 px-4 text-right">
                                <button
                                  onClick={(e) => {
                                    e.stopPropagation();
                                    handleSelectAircraftForOverride(item);
                                  }}
                                  className="px-2.5 py-1 rounded-lg bg-blue-500/15 border border-blue-500/30 text-blue-400 hover:bg-blue-500/25 transition-colors font-medium text-[10px]"
                                  title="Load into Edit form"
                                >
                                  ✏️ Edit
                                </button>
                              </td>
                            </tr>
                          );
                        })
                      )}
                    </tbody>
                  </table>
                </div>
              </div>
            )}

            {/* SUB-TAB 2: USER-VERIFIED LIBRARY TABLE */}
            {overrideSubTab === 'verified' && (
              <div className={`border rounded-xl overflow-hidden shadow-xl flex flex-col ${t.card}`}>
                <div className={`px-5 py-3.5 border-b flex flex-wrap gap-2 justify-between items-center ${t.borderDim} ${t.strip}`}>
                  <div className="flex items-center gap-2">
                    <ShieldCheckIcon className="w-4 h-4 text-emerald-400" />
                    <h3 className={`text-xs font-bold tracking-wide uppercase ${t.heading}`}>
                      User-Verified Aircraft Metadata Library
                    </h3>
                  </div>

                  {/* Status Filter Pills */}
                  <div className="flex flex-wrap gap-1.5 items-center">
                    {[
                      { id: 'all', label: `All (${overrideCounts.total || overridesList.length})` },
                      { id: 'pending', label: `⏳ Pending (${overrideCounts.pending || 0})`, color: 'text-amber-400 border-amber-500/40 bg-amber-500/15 font-bold' },
                      { id: 'approved', label: `✅ Approved (${overrideCounts.approved || 0})`, color: 'text-emerald-400 border-emerald-500/40 bg-emerald-500/15 font-bold' },
                      { id: 'rejected', label: `❌ Rejected (${overrideCounts.rejected || 0})`, color: 'text-rose-400 border-rose-500/40 bg-rose-500/15 font-bold' }
                    ].map(tab => (
                      <button
                        key={tab.id}
                        onClick={() => setOverrideStatusFilter(tab.id)}
                        className={`px-2.5 py-1 rounded-md text-[11px] font-semibold border transition-all ${
                          overrideStatusFilter === tab.id
                            ? (tab.color || 'bg-blue-600 text-white border-blue-500 shadow-sm')
                            : `${t.muted} ${t.borderDim} hover:bg-slate-800/40`
                        }`}
                      >
                        {tab.label}
                      </button>
                    ))}
                  </div>

                  <span className={`text-[11px] ${t.muted}`}>
                    Showing {filteredOverrides.length} of {overridesList.length} aircraft
                  </span>
                </div>

                <div className="overflow-x-auto max-h-[520px] custom-scrollbar">
                  <table className="w-full text-left border-collapse">
                    <thead className={`sticky top-0 z-10 ${t.thead}`}>
                      <tr className={`border-b text-[10px] font-bold uppercase tracking-wider ${t.borderDim} ${t.muted}`}>
                        <th className="py-3 px-4">Aircraft (HEX / Tail)</th>
                        <th className="py-3 px-4">Country</th>
                        <th className="py-3 px-4">Category</th>
                        <th className="py-3 px-4">Model & Owner</th>
                        <th className="py-3 px-4">Verification Notes</th>
                        <th className="py-3 px-4">Status</th>
                        <th className="py-3 px-4">Submitted By & Track</th>
                        <th className="py-3 px-4 text-right">Actions</th>
                      </tr>
                    </thead>
                    <tbody className={`divide-y text-xs ${t.divide}`}>
                      {loadingOverrides ? (
                        <tr>
                          <td colSpan={8} className={`text-center py-12 ${t.muted}`}>
                            Loading verified overrides...
                          </td>
                        </tr>
                      ) : filteredOverrides.length === 0 ? (
                        <tr>
                          <td colSpan={8} className={`text-center py-12 ${t.muted2}`}>
                            {overridesList.length === 0
                              ? "No user-verified overrides yet. Select any live flight from 'All Live Flights' or use the form on the left to add verified aircraft."
                              : "No verified aircraft match your filter criteria."}
                          </td>
                        </tr>
                      ) : (
                        filteredOverrides.map((item) => (
                          <tr
                            key={item.request_id ? `req-${item.request_id}` : `hex-${item.hex}`}
                            onClick={() => handleSelectAircraftForOverride(item)}
                            className={`transition-colors cursor-pointer ${t.rowHover30} ${
                              item.status === 'pending' ? 'bg-amber-500/5' : ''
                            }`}
                          >
                            <td className="py-3 px-4">
                              <div className="font-bold text-blue-400 font-mono text-xs flex items-center gap-1.5">
                                {item.hex}
                                {item.status === 'pending' && (
                                  <span className="w-2 h-2 rounded-full bg-amber-400 animate-ping inline-block" title="Awaiting Admin Review" />
                                )}
                              </div>
                              <div className={`text-[10px] font-mono mt-0.5 ${t.muted}`}>{item.registration || 'No Reg'}</div>
                            </td>
                            <td className="py-3 px-4">
                              <span className={`inline-flex items-center gap-1 font-medium ${t.body}`}>
                                {item.reg_country || 'Unknown'}
                              </span>
                            </td>
                            <td className="py-3 px-4">
                              <span className={`px-2 py-0.5 rounded text-[10px] font-bold uppercase ${
                                item.aircraft_category?.toLowerCase() === 'military' ? 'bg-red-500/20 text-red-400 border border-red-500/30' :
                                item.aircraft_category?.toLowerCase() === 'vip' ? 'bg-purple-500/20 text-purple-400 border border-purple-500/30' :
                                'bg-blue-500/20 text-blue-400 border border-blue-500/30'
                              }`}>
                                {item.aircraft_category || 'Commercial'}
                              </span>
                            </td>
                            <td className="py-3 px-4">
                              <div className={`text-xs font-medium ${t.body}`}>{item.aircraft_model || '—'}</div>
                              <div className={`text-[10px] mt-0.5 max-w-[160px] truncate ${t.muted}`}>{item.registered_owner || '—'}</div>
                            </td>
                            <td className="py-3 px-4 max-w-[200px]">
                              <div className={`text-[11px] italic truncate ${t.body2}`} title={item.verification_notes}>
                                {item.verification_notes || '—'}
                              </div>
                            </td>
                            <td className="py-3 px-4 whitespace-nowrap">
                              {item.status === 'pending' ? (
                                <span className="px-2 py-0.5 rounded text-[10px] font-bold uppercase bg-amber-500/20 text-amber-400 border border-amber-500/40 inline-flex items-center gap-1">
                                  ⏳ Pending
                                </span>
                              ) : item.status === 'approved' ? (
                                <span className="px-2 py-0.5 rounded text-[10px] font-bold uppercase bg-emerald-500/20 text-emerald-400 border border-emerald-500/40 inline-flex items-center gap-1">
                                  ✅ Approved
                                </span>
                              ) : item.status === 'rejected' ? (
                                <span className="px-2 py-0.5 rounded text-[10px] font-bold uppercase bg-rose-500/20 text-rose-400 border border-rose-500/40 inline-flex items-center gap-1" title={item.rejection_reason ? `Reason: ${item.rejection_reason}` : 'Rejected'}>
                                  ❌ Rejected
                                </span>
                              ) : (
                                <span className="px-2 py-0.5 rounded text-[10px] font-bold uppercase bg-slate-500/20 text-slate-400 border border-slate-500/40 inline-flex items-center gap-1">
                                  ↩️ Reverted
                                </span>
                              )}
                            </td>
                            <td className="py-3 px-4">
                              <div className="flex flex-col gap-0.5 min-w-[140px]">
                                <div className="flex items-center gap-1.5 text-xs font-semibold text-blue-400">
                                  <span>{item.submitted_by_username || item.verified_by || 'Operator'}</span>
                                  {item.submitted_by_role && (
                                    <span className="text-[8.5px] px-1 py-0.2 rounded bg-slate-700/60 text-slate-300 font-mono">
                                      {item.submitted_by_role}
                                    </span>
                                  )}
                                  {item.is_own_submission && (
                                    <span className="text-[8.5px] px-1.5 py-0.2 rounded bg-blue-500/20 text-blue-300 font-bold border border-blue-500/30">
                                      You
                                    </span>
                                  )}
                                </div>
                                <div className={`text-[9.5px] ${t.muted}`}>
                                  {item.submitted_at ? formatDate(item.submitted_at) : (item.verified_at ? formatDate(item.verified_at) : '—')}
                                </div>
                                {item.status === 'approved' && item.reviewed_by && (
                                  <div className="text-[9px] text-emerald-400/90 font-medium flex items-center gap-1 mt-0.5" title={`Approved by ${item.reviewed_by}`}>
                                    <span>✓ By {item.reviewed_by}</span>
                                    {item.reviewed_at && <span className={t.muted2}>({formatDate(item.reviewed_at)})</span>}
                                  </div>
                                )}
                                {item.status === 'rejected' && item.rejection_reason && (
                                  <div className="text-[9px] text-rose-400/90 italic truncate max-w-[150px]" title={item.rejection_reason}>
                                    ✕ {item.rejection_reason}
                                  </div>
                                )}
                              </div>
                            </td>
                            <td className="py-3 px-4 text-right">
                              <div className="flex items-center justify-end gap-1.5">
                                {item.status === 'pending' && isAdmin && (
                                  <>
                                    <button
                                      onClick={(e) => {
                                        e.stopPropagation();
                                        handleApproveRequest(item);
                                      }}
                                      disabled={actionLoadingId === item.request_id}
                                      className="px-2 py-1 rounded bg-emerald-500/20 border border-emerald-500/40 text-emerald-300 hover:bg-emerald-500/30 text-[10px] font-bold flex items-center gap-1 transition-all"
                                      title="Approve and commit to Master Registry"
                                    >
                                      <CheckCircleIcon className="w-3.5 h-3.5 text-emerald-400" />
                                      Approve
                                    </button>
                                    <button
                                      onClick={(e) => {
                                        e.stopPropagation();
                                        handleRejectRequest(item);
                                      }}
                                      disabled={actionLoadingId === item.request_id}
                                      className="px-2 py-1 rounded bg-rose-500/20 border border-rose-500/40 text-rose-300 hover:bg-rose-500/30 text-[10px] font-bold flex items-center gap-1 transition-all"
                                      title="Reject verification request"
                                    >
                                      <XCircleIcon className="w-3.5 h-3.5 text-rose-400" />
                                      Reject
                                    </button>
                                  </>
                                )}
                                <button
                                  onClick={(e) => {
                                    e.stopPropagation();
                                    handleEditOverrideInForm(item);
                                  }}
                                  className="p-1.5 rounded-lg bg-blue-500/10 border border-blue-500/30 text-blue-400 hover:bg-blue-500/20 transition-colors"
                                  title="Edit in form"
                                >
                                  <EditIcon className="w-3.5 h-3.5" />
                                </button>
                                <button
                                  onClick={(e) => {
                                    e.stopPropagation();
                                    if (item.status === 'pending') {
                                      handleRejectRequest(item);
                                    } else {
                                      handleDeleteOverride(item.hex);
                                    }
                                  }}
                                  className="p-1.5 rounded-lg bg-rose-500/10 border border-rose-500/30 text-rose-400 hover:bg-rose-500/20 transition-colors"
                                  title={item.status === 'pending' ? 'Dismiss / Reject request' : 'Revert user override'}
                                >
                                  <TrashIcon className="w-3.5 h-3.5" />
                                </button>
                              </div>
                            </td>
                          </tr>
                        ))
                      )}
                    </tbody>
                  </table>
                </div>
              </div>
            )}

          </div>
        </div>
      )}

    </div>
  );
}
