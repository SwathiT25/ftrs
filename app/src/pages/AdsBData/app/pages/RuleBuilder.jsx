import { useState, useEffect } from 'react';
import { useTheme } from '../context/ThemeContext';
import { api } from '../lib/api';
import { ADSB_API_BASE, adsbAuthHeaders } from '../apiBase';
import CustomRuleModal from '../components/CustomRuleModal';
import { getRuleDoc } from '../lib/ruleDocs';
import { formatMetricLabel } from '../lib/displayFormat';
import { useAuth } from '../../../../auth/AuthContext';
import UserCoreRules from '../components/UserRules/UserCoreRules';
import { RuleDocPanel } from '../components/UserRules/RuleDoc';
import AdminOverridesReview from '../components/UserRules/AdminOverridesReview';

const SEVERITY_COLORS = {
  critical: { bg: 'bg-red-500/10', border: 'border-red-500/40', text: 'text-red-400', badge: 'bg-red-500/20 text-red-400 border-red-500/40' },
  high: { bg: 'bg-amber-500/10', border: 'border-amber-500/40', text: 'text-amber-400', badge: 'bg-amber-500/20 text-amber-400 border-amber-500/40' },
  medium: { bg: 'bg-blue-500/10', border: 'border-blue-500/40', text: 'text-blue-400', badge: 'bg-blue-500/20 text-blue-400 border-blue-500/40' },
  low: { bg: 'bg-slate-500/10', border: 'border-slate-500/40', text: 'text-slate-400', badge: 'bg-slate-500/20 text-slate-400 border-slate-500/40' }
};

// Comprehensive list of World Countries with flags & codes for suggestion datalist
const ALL_WORLD_COUNTRIES = [
  { code: 'pakistan', label: '🇵🇰 Pakistan' },
  { code: 'china', label: '🇨🇳 China' },
  { code: 'nepal', label: '🇳🇵 Nepal' },
  { code: 'bhutan', label: '🇧🇹 Bhutan' },
  { code: 'bangladesh', label: '🇧🇩 Bangladesh' },
  { code: 'myanmar', label: '🇲🇲 Myanmar' },
  { code: 'sri lanka', label: '🇱🇰 Sri Lanka' },
  { code: 'iran', label: '🇮🇷 Iran' },
  { code: 'turkey', label: '🇹🇷 Turkey' },
  { code: 'afghanistan', label: '🇦🇫 Afghanistan' },
  { code: 'russia', label: '🇷🇺 Russia' },
  { code: 'united arab emirates', label: '🇦🇪 United Arab Emirates' },
  { code: 'saudi arabia', label: '🇸🇦 Saudi Arabia' },
  { code: 'united states', label: '🇺🇸 United States' },
  { code: 'united kingdom', label: '🇬🇧 United Kingdom' },
  { code: 'france', label: '🇫🇷 France' },
  { code: 'germany', label: '🇩🇪 Germany' },
  { code: 'japan', label: '🇯🇵 Japan' },
  { code: 'north korea', label: '🇰🇵 North Korea' },
  { code: 'south korea', label: '🇰🇷 South Korea' },
  { code: 'malaysia', label: '🇲🇾 Malaysia' },
  { code: 'indonesia', label: '🇮🇩 Indonesia' },
  { code: 'singapore', label: '🇸🇬 Singapore' },
  { code: 'thailand', label: '🇹🇭 Thailand' },
  { code: 'vietnam', label: '🇻🇳 Vietnam' }
];

// Operational threshold metadata & validation rules
const THRESHOLD_META = {
  duration_mins: { label: 'Circling Duration Limit', unit: 'mins', example: 'e.g. 55 mins (Range: 5 to 300)', min: 5, max: 300, type: 'number' },
  max_altitude_ft: { label: 'Maximum Altitude Ceiling', unit: 'ft', example: 'e.g. 8000 ft (Range: 500 to 60000)', min: 500, max: 60000, type: 'number' },
  max_speed_kts: { label: 'Maximum Speed Threshold', unit: 'kts', example: 'e.g. 180 kts (Range: 30 to 1500)', min: 30, max: 1500, type: 'number' },
  circular_variance_R: { label: 'Circular Fit Variance (R)', unit: 'R ratio', example: 'e.g. 0.8 (Range: 0.10 to 1.00)', min: 0.1, max: 1.0, step: 0.05, type: 'number' },
  min_displacement_km: { label: 'Minimum Displacement Distance', unit: 'km', example: 'e.g. 50 km (Range: 5 to 1000)', min: 5, max: 1000, type: 'number' },
  min_alt_baro_ft: { label: 'Min Barometric Altitude', unit: 'ft', example: 'e.g. 1000 ft (Range: 0 to 50000)', min: 0, max: 50000, type: 'number' },
  min_alt_geom_ft: { label: 'Min Geometric Altitude', unit: 'ft', example: 'e.g. 1000 ft (Range: 0 to 50000)', min: 0, max: 50000, type: 'number' },
  max_mismatch_ft: { label: 'Max Altitude Discrepancy', unit: 'ft', example: 'e.g. 4000 ft (Range: 500 to 20000)', min: 500, max: 20000, type: 'number' },
  corridor_offset_deg: { label: 'PoL Corridor Offset Angle', unit: 'deg (~10km/deg)', example: 'e.g. 0.15 deg (Range: 0.01 to 2.00)', min: 0.01, max: 2.0, step: 0.01, type: 'number' },
  hour_offset_hrs: { label: 'Temporal Departure Window', unit: 'hrs', example: 'e.g. 3 hrs (Range: 1 to 24)', min: 1, max: 24, type: 'number' },
  min_cruise_speed_kts: { label: 'Min Cruising Speed Envelope', unit: 'kts', example: 'e.g. 120 kts (Range: 40 to 800)', min: 40, max: 800, type: 'number' },
  std_dev_multiplier: { label: 'Kinematic Deviation Sigma', unit: 'x σ', example: 'e.g. 2.0 (Range: 1.0 to 5.0)', min: 1.0, max: 5.0, step: 0.5, type: 'number' },
  gap_minutes: { label: 'Telemetry Signal Loss Gap', unit: 'mins', example: 'e.g. 15 mins (Range: 2 to 120)', min: 2, max: 120, type: 'number' },
  min_alt_ft: { label: 'High-Altitude IFF Threshold', unit: 'ft', example: 'e.g. 20000 ft (Range: 1000 to 50000)', min: 1000, max: 50000, type: 'number' },
  border_proximity_km: { label: 'Border Proximity Alert Buffer', unit: 'km', example: 'e.g. 50 km (Range: 5 to 300)', min: 5, max: 300, type: 'number' },
  min_incursions: { label: 'Minimum Incursion Track Count', unit: 'count', example: 'e.g. 2 incursions (Range: 1 to 10)', min: 1, max: 10, type: 'number' },
  rapid_delta_ft: { label: 'Rapid Altitude Delta', unit: 'ft', example: 'e.g. 3000 ft (Range: 500 to 15000)', min: 500, max: 15000, type: 'number' },
  extreme_delta_ft: { label: 'Extreme Altitude Delta', unit: 'ft', example: 'e.g. 5000 ft (Range: 1000 to 25000)', min: 1000, max: 25000, type: 'number' },
  within_minutes: { label: 'Time Window Duration', unit: 'mins', example: 'e.g. 5 mins (Range: 1 to 30)', min: 1, max: 30, type: 'number' },
  squawks: { label: 'Emergency Transponder Squawk Codes', unit: 'ICAO Squawks', example: 'Toggle default emergency squawks or type custom 4-digit octal codes', type: 'squawks_select' }
};

export default function RuleBuilder() {
  const { isDark } = useTheme();
  const { user: platformUser } = useAuth();
  const isAdmin = platformUser?.role === 'admin';      // everyone may open the builder; only admins change core rules and shared custom rules
  const [activeTab, setActiveTab] = useState('core'); // 'core' (default) vs 'custom'
  const [rules, setRules] = useState([]);
  const [customRules, setCustomRules] = useState([]);
  const [loading, setLoading] = useState(true);
  const [savingRuleCode, setSavingRuleCode] = useState(null);
  const [searchQuery, setSearchQuery] = useState('');
  const [selectedCategory, setSelectedCategory] = useState('All');
  const [selectedSeverity, setSelectedSeverity] = useState('All');
  const [saveStatus, setSaveStatus] = useState(null);

  const [countryInputs, setCountryInputs] = useState({});
  const [customSquawkInput, setCustomSquawkInput] = useState('');
  const [expandedDetails, setExpandedDetails] = useState({});
  const [validationErrors, setValidationErrors] = useState({});
  const [isModalOpen, setIsModalOpen] = useState(false);
  const [editingCustomRule, setEditingCustomRule] = useState(null);

  const AIRPORT_CATEGORIES = [
    { value: 'all', label: '🌐 All Airports & Airbases (Global Database Search)', icon: '🌐' },
    { value: 'priority', label: '⭐ Priority Airbases / Airports', icon: '⭐' },
    { value: 'military', label: '🛡️ Military Airbases & Stations', icon: '🛡️' },
    { value: 'large', label: '✈️ Large International Airports', icon: '✈️' },
    { value: 'medium', label: '🛩️ Medium Regional Airports', icon: '🛩️' },
    { value: 'small', label: '🛩️ Small Local Airfields', icon: '🛩️' },
    { value: 'heliport', label: '🚁 Heliports & Helipads', icon: '🚁' },
    { value: 'other', label: '⚓ Other / Seaplane & Local Strips', icon: '⚓' }
  ];

  const [selectedAirportCategory, setSelectedAirportCategory] = useState('priority');
  const [categoryAirports, setCategoryAirports] = useState([]);
  const [loadingAirports, setLoadingAirports] = useState(false);
  const [airportFilterTerm, setAirportFilterTerm] = useState('');
  const [airportMetaCache, setAirportMetaCache] = useState({});

  useEffect(() => {
    fetchAirportsForCategory(selectedAirportCategory);
  }, [selectedAirportCategory]);

  const fetchAirportsForCategory = async (cat) => {
    setLoadingAirports(true);
    try {
      const res = await fetch(`${ADSB_API_BASE}/airports/by-type?category=${cat}`, { headers: adsbAuthHeaders() });
      const data = await res.json();
      const list = Array.isArray(data) ? data : [];
      setCategoryAirports(list);

      setAirportMetaCache(prev => {
        const next = { ...prev };
        list.forEach(item => {
          if (item && item.ident) {
            next[item.ident.toUpperCase()] = item;
          }
        });
        return next;
      });
    } catch (e) {
      console.error('Error loading category airports:', e);
    } finally {
      setLoadingAirports(false);
    }
  };

  useEffect(() => { fetchAllRules(); }, []);

  const fetchAllRules = async ({ strict = false } = {}) => {
    setLoading(true);
    try {
      // 1. Fetch Core System Rules from api.rules.getAll()
      let rawCore = [];
      const res = await api.rules.getAll();
      if (Array.isArray(res)) rawCore = res;
      else if (res && Array.isArray(res.rules)) rawCore = res.rules;
      else if (res && Array.isArray(res.data)) rawCore = res.data;

      const coreOnly = (rawCore || []).filter(r => r && r.rule_code && !r.rule_code.startsWith('CUSTOM-'));
      const normalizedCore = coreOnly.map(r => ({
        ...r,
        name: r.name || r.rule_name || r.rule_code,
        severity_level: r.severity_level || r.severity || 'critical',
        enabled: r.enabled !== undefined ? Boolean(r.enabled) : Boolean(r.is_active),
        send_email: r.send_email !== undefined ? Boolean(r.send_email) : true,
        send_notification: r.send_notification !== undefined ? Boolean(r.send_notification) : true,
        thresholds: r.thresholds || r.parameters || {},
        monitored_countries: r.monitored_countries || [],
        monitored_airports: r.monitored_airports || [],
        monitored_geofences: r.monitored_geofences || [],
      }));
      setRules(normalizedCore);

      // 2. Fetch Custom Rules from api.rules.getCustom()
      let rawCustom = [];
      try {
        const res = await api.rules.getCustom();
        if (Array.isArray(res)) rawCustom = res;
        else if (res && Array.isArray(res.custom_rules)) rawCustom = res.custom_rules;
        else if (res && Array.isArray(res.rules)) rawCustom = res.rules;
      } catch (ce) {
        console.error('Fetch custom rules failed:', ce);
      }

      // Fallback to api client helper if direct fetch returned empty
      if (!rawCustom || rawCustom.length === 0) {
        try {
          const apiRes = await api.rules.getCustom();
          if (Array.isArray(apiRes)) rawCustom = apiRes;
          else if (apiRes && Array.isArray(apiRes.custom_rules)) rawCustom = apiRes.custom_rules;
          else if (apiRes && Array.isArray(apiRes.rules)) rawCustom = apiRes.rules;
        } catch (apiErr) {
          console.error('api.rules.getCustom fallback failed:', apiErr);
        }
      }

      // Extra Safety Net: If rawCustom is still empty, check if rawCore had any CUSTOM- rules
      if (!rawCustom || rawCustom.length === 0) {
        rawCustom = (rawCore || []).filter(r => r && r.rule_code && r.rule_code.startsWith('CUSTOM-'));
      }

      const normalizedCustom = (rawCustom || []).map(r => {
        let conds = r.conditions;
        while (typeof conds === 'string') {
          try {
            conds = JSON.parse(conds);
          } catch (e) {
            break;
          }
        }
        if (!Array.isArray(conds)) conds = [];
        return {
          ...r,
          conditions: conds,
          name: r.name || r.rule_name || r.rule_code,
          severity_level: r.severity_level || r.severity || 'critical',
          enabled: r.enabled !== undefined ? Boolean(r.enabled) : Boolean(r.is_active),
          send_email: r.send_email !== undefined ? Boolean(r.send_email) : true,
          send_notification: r.send_notification !== undefined ? Boolean(r.send_notification) : true,
          thresholds: r.thresholds || r.parameters || {},
          monitored_countries: r.monitored_countries || [],
        };
      });

      console.log('[RuleBuilder] Loaded Core Rules:', normalizedCore.length, 'Loaded Custom Rules:', normalizedCustom.length);
      setCustomRules(normalizedCustom);
    } catch (err) {
      console.error('Failed to load rules:', err);
      if (strict) throw err;
    } finally {
      setLoading(false);
    }
  };

  const toggleDetailsExpand = (ruleCode) => {
    setExpandedDetails(prev => ({
      ...prev,
      [ruleCode]: !prev[ruleCode]
    }));
  };

  const handleToggle = (ruleCode, field) => {
    setRules(prev => prev.map(r => {
      if (r.rule_code === ruleCode) {
        return { ...r, [field]: !r[field] };
      }
      return r;
    }));
  };

  const handleCustomToggle = async (ruleCode, field) => {
    const target = customRules.find(c => c.rule_code === ruleCode);
    if (!target) return;

    const newVal = !target[field];
    setCustomRules(prev => prev.map(c => c.rule_code === ruleCode ? { ...c, [field]: newVal } : c));

    try {
      if (api.rules && typeof api.rules.updateCustom === 'function') {
        await api.rules.updateCustom(ruleCode, { [field]: newVal });
      } else {
        await fetch(`${ADSB_API_BASE}/rules/custom/${ruleCode}`, {
          method: 'PUT',
          headers: { 'Content-Type': 'application/json', ...adsbAuthHeaders() },
          body: JSON.stringify({ [field]: newVal })
        });
      }
    } catch (err) {
      console.error('Failed to update custom rule toggle:', err);
      await fetchAllRules();
    }
  };

  const handleSeverityChange = (ruleCode, newSeverity) => {
    setRules(prev => prev.map(r => {
      if (r.rule_code === ruleCode) {
        return { ...r, severity_level: newSeverity };
      }
      return r;
    }));
  };

  const validateField = (key, value) => {
    const meta = THRESHOLD_META[key];
    if (!meta) return null;

    if (meta.type === 'number') {
      if (value === '' || value === null || value === undefined) {
        return `${meta.label} cannot be empty. ${meta.example}`;
      }
      const num = Number(value);
      if (isNaN(num)) {
        return `"${value}" is invalid. Please enter a number (${meta.example})`;
      }
      if (meta.min !== undefined && num < meta.min) {
        return `Value must be at least ${meta.min} ${meta.unit}. (${meta.example})`;
      }
      if (meta.max !== undefined && num > meta.max) {
        return `Value cannot exceed ${meta.max} ${meta.unit}. (${meta.example})`;
      }
    }
    return null;
  };

  const handleThresholdChange = (ruleCode, key, value) => {
    const errorMsg = validateField(key, value);

    setValidationErrors(prev => {
      const ruleErrors = { ...(prev[ruleCode] || {}) };
      if (errorMsg) {
        ruleErrors[key] = errorMsg;
      } else {
        delete ruleErrors[key];
      }
      return { ...prev, [ruleCode]: ruleErrors };
    });

    setRules(prev => prev.map(r => {
      if (r.rule_code === ruleCode) {
        const numVal = isNaN(Number(value)) || value === '' ? value : Number(value);
        return {
          ...r,
          thresholds: { ...r.thresholds, [key]: numVal }
        };
      }
      return r;
    }));
  };

  const handleSquawkToggle = (ruleCode, squawkCode) => {
    setRules(prev => prev.map(r => {
      if (r.rule_code === ruleCode) {
        const curSquawks = r.thresholds.squawks || [];
        const newSquawks = curSquawks.includes(squawkCode)
          ? curSquawks.filter(s => s !== squawkCode)
          : [...curSquawks, squawkCode];

        return {
          ...r,
          thresholds: { ...r.thresholds, squawks: newSquawks }
        };
      }
      return r;
    }));
  };

  const handleAddCustomSquawk = (ruleCode) => {
    const code = customSquawkInput.trim();
    if (!code) return;

    if (!/^\d{1,4}$/.test(code)) {
      alert('Squawk code must be a valid numeric code (e.g. 7000, 1200)');
      return;
    }

    setRules(prev => prev.map(r => {
      if (r.rule_code === ruleCode) {
        const curSquawks = r.thresholds.squawks || [];
        if (!curSquawks.includes(code)) {
          return {
            ...r,
            thresholds: { ...r.thresholds, squawks: [...curSquawks, code] }
          };
        }
      }
      return r;
    }));

    setCustomSquawkInput('');
  };

  const handleRemoveCountry = (ruleCode, countryToRemove) => {
    setRules(prev => prev.map(r => {
      if (r.rule_code === ruleCode) {
        return {
          ...r,
          monitored_countries: r.monitored_countries.filter(c => c.toLowerCase() !== countryToRemove.toLowerCase())
        };
      }
      return r;
    }));
  };

  const handleAddCountry = (ruleCode) => {
    let rawVal = (countryInputs[ruleCode] || '').trim();
    if (!rawVal) return;

    const matched = ALL_WORLD_COUNTRIES.find(
      c => c.label.toLowerCase() === rawVal.toLowerCase() || c.code.toLowerCase() === rawVal.toLowerCase()
    );
    const countryToAdd = matched ? matched.code : rawVal.toLowerCase();

    setRules(prev => prev.map(r => {
      if (r.rule_code === ruleCode) {
        if (!r.monitored_countries.map(c => c.toLowerCase()).includes(countryToAdd)) {
          return {
            ...r,
            monitored_countries: [...r.monitored_countries, countryToAdd]
          };
        }
      }
      return r;
    }));

    setCountryInputs(prev => ({ ...prev, [ruleCode]: '' }));
  };

  const handleRemoveAirport = (ruleCode, airportToRemove) => {
    const upIdent = airportToRemove.toUpperCase();
    const isPriority = airportMetaCache[upIdent]?.is_priority || categoryAirports.some(a => a.ident.toUpperCase() === upIdent && a.is_priority);

    if (ruleCode === 'AIR-001' && isPriority) {
      setSaveStatus({ type: 'error', msg: `⭐ Priority Airbase ${upIdent} is a mandatory monitoring target for AIR-001 and cannot be removed.` });
      setTimeout(() => setSaveStatus(null), 4000);
      return;
    }

    setRules(prev => prev.map(r => {
      if (r.rule_code === ruleCode) {
        return {
          ...r,
          monitored_airports: (r.monitored_airports || []).filter(a => a.toUpperCase() !== upIdent)
        };
      }
      return r;
    }));
  };

  const handleToggleAirport = (ruleCode, airportObj) => {
    const ident = airportObj.ident.toUpperCase();
    setAirportMetaCache(prev => ({ ...prev, [ident]: airportObj }));

    if (ruleCode === 'AIR-001' && airportObj.is_priority) {
      setSaveStatus({ type: 'error', msg: `⭐ Priority Airbase ${ident} is mandatory for AIR-001 and remains selected.` });
      setTimeout(() => setSaveStatus(null), 3000);
      return;
    }

    setRules(prev => prev.map(r => {
      if (r.rule_code === ruleCode) {
        const curList = r.monitored_airports || [];
        const exists = curList.map(a => a.toUpperCase()).includes(ident);
        const newList = exists
          ? curList.filter(a => a.toUpperCase() !== ident)
          : [...curList, ident];
        return { ...r, monitored_airports: newList };
      }
      return r;
    }));
  };

  const handleSelectAllPriorityAirbases = (ruleCode) => {
    const priorityIdents = categoryAirports.filter(a => a.is_priority || selectedAirportCategory === 'priority').map(a => a.ident.toUpperCase());
    setRules(prev => prev.map(r => {
      if (r.rule_code === ruleCode) {
        const curSet = new Set((r.monitored_airports || []).map(a => a.toUpperCase()));
        priorityIdents.forEach(id => curSet.add(id));
        return { ...r, monitored_airports: Array.from(curSet) };
      }
      return r;
    }));
  };

  const handleClearAllAirbases = (ruleCode) => {
    setRules(prev => prev.map(r => {
      if (r.rule_code === ruleCode) {
        // Keep priority airbases intact, clear only non-priority custom additions
        const prioritySet = new Set(
          categoryAirports.filter(a => a.is_priority).map(a => a.ident.toUpperCase())
        );
        const retainedPriority = (r.monitored_airports || []).filter(a => {
          const up = a.toUpperCase();
          return prioritySet.has(up) || airportMetaCache[up]?.is_priority;
        });

        const finalAirports = retainedPriority.length > 0
          ? retainedPriority
          : Array.from(prioritySet);

        return { ...r, monitored_airports: finalAirports };
      }
      return r;
    }));

    if (ruleCode === 'AIR-001') {
      setSaveStatus({ type: 'success', msg: 'Cleared non-priority custom additions. Mandatory Priority Airbases remain protected.' });
      setTimeout(() => setSaveStatus(null), 3500);
    }
  };

  const handleSaveRule = async (rule) => {
    const errorsObj = validationErrors[rule.rule_code];
    if (errorsObj && Object.keys(errorsObj).length > 0) {
      const firstErr = Object.values(errorsObj)[0];
      setSaveStatus({ type: 'error', msg: `Cannot save ${rule.rule_code}: ${firstErr}` });
      return;
    }

    setSavingRuleCode(rule.rule_code);
    setSaveStatus(null);
    try {
      await api.rules.update(rule.rule_code, {
        severity_level: rule.severity_level,
        enabled: rule.enabled,
        send_email: rule.send_email,
        send_notification: rule.send_notification,
        thresholds: rule.thresholds,
        monitored_countries: rule.monitored_countries,
        monitored_airports: rule.monitored_airports,
      });
      setSaveStatus({ type: 'success', msg: `Saved ${rule.rule_code} to database successfully!` });
      setTimeout(() => setSaveStatus(null), 4000);
    } catch (err) {
      console.error(`Error saving rule ${rule.rule_code}:`, err);
      setSaveStatus({ type: 'error', msg: `Failed to save ${rule.rule_code}: ${err.message}` });
    } finally {
      setSavingRuleCode(null);
    }
  };

  const handleResetRule = async (ruleCode) => {
    if (!window.confirm(`Are you sure you want to reset ${ruleCode} to its baseline default configuration?`)) return;
    setSavingRuleCode(ruleCode);
    setSaveStatus(null);
    try {
      const result = await api.rules.resetSingle(ruleCode);
      if (result?.status !== 'success') throw new Error('The server did not confirm the rule reset.');
      await fetchAllRules({ strict: true });
      setValidationErrors(prev => {
        const c = { ...prev };
        delete c[ruleCode];
        return c;
      });
      setSaveStatus({ type: 'success', msg: `Reset ${ruleCode} to default settings successfully!` });
      setTimeout(() => setSaveStatus(null), 4000);
    } catch (err) {
      console.error(`Error resetting rule ${ruleCode}:`, err);
      setSaveStatus({ type: 'error', msg: `Reset failed for ${ruleCode}: ${err.message}` });
    } finally {
      setSavingRuleCode(null);
    }
  };

  const handleResetAll = async () => {
    if (!window.confirm('Are you sure you want to reset all system rules to baseline default settings?')) return;
    setLoading(true);
    try {
      const result = await api.rules.resetAll();
      if (result?.status !== 'success') throw new Error('The server did not confirm the rule reset.');
      await fetchAllRules({ strict: true });
      setValidationErrors({});
      setSaveStatus({ type: 'success', msg: 'All system rules reset to defaults successfully!' });
      setTimeout(() => setSaveStatus(null), 4000);
    } catch (err) {
      console.error('Reset rules failed:', err);
      setSaveStatus({ type: 'error', msg: `Reset failed: ${err.message}` });
    } finally {
      setLoading(false);
    }
  };

  // Save Custom Rule from Modal with direct fetch fallback
  const handleSaveCustomRuleModal = async (customData) => {
    if (customData.rule_code) {
      // Edit existing
      if (api.rules && typeof api.rules.updateCustom === 'function') {
        await api.rules.updateCustom(customData.rule_code, customData);
      } else {
        await fetch(`${ADSB_API_BASE}/rules/custom/${customData.rule_code}`, {
          method: 'PUT',
          headers: { 'Content-Type': 'application/json', ...adsbAuthHeaders() },
          body: JSON.stringify(customData)
        });
      }
      setSaveStatus({ type: 'success', msg: `Updated custom rule ${customData.rule_code} successfully!` });
    } else {
      // Create new
      let resData;
      if (api.rules && typeof api.rules.createCustom === 'function') {
        resData = await api.rules.createCustom(customData);
      } else {
        const resp = await fetch(`${ADSB_API_BASE}/rules/custom`, {
          method: 'POST',
          headers: { 'Content-Type': 'application/json', ...adsbAuthHeaders() },
          body: JSON.stringify(customData)
        });
        resData = await resp.json();
      }
      const newCode = resData?.rule?.rule_code || '';
      setSaveStatus({ type: 'success', msg: `Created custom rule ${newCode} successfully!` });
    }
    await fetchAllRules();
    setTimeout(() => setSaveStatus(null), 4000);
  };

  const handleDeleteCustomRule = async (ruleCode) => {
    if (!window.confirm(`Are you sure you want to delete custom rule ${ruleCode}?`)) return;
    try {
      if (api.rules && typeof api.rules.deleteCustom === 'function') {
        await api.rules.deleteCustom(ruleCode);
      } else {
        await fetch(`${ADSB_API_BASE}/rules/custom/${ruleCode}`, { method: 'DELETE', headers: adsbAuthHeaders() });
      }
      setSaveStatus({ type: 'success', msg: `Deleted custom rule ${ruleCode}!` });
      await fetchAllRules();
      setTimeout(() => setSaveStatus(null), 4000);
    } catch (err) {
      console.error('Delete custom rule error:', err);
      setSaveStatus({ type: 'error', msg: `Failed to delete ${ruleCode}: ${err.message}` });
    }
  };

  const categories = ['All', ...new Set(rules.map(r => r.category))];
  const severities = ['All', 'critical', 'high', 'medium', 'low'];

  const filteredRules = rules.filter(r => {
    if (!r) return false;
    const matchesCategory = selectedCategory === 'All' || r.category === selectedCategory;
    const matchesSeverity = selectedSeverity === 'All' || r.severity_level === selectedSeverity;
    const q = (searchQuery || '').toLowerCase().trim();
    const matchesSearch = !q ||
      (r.rule_code || '').toLowerCase().includes(q) ||
      (r.name || '').toLowerCase().includes(q) ||
      (r.description || '').toLowerCase().includes(q) ||
      (r.anomaly_type || '').toLowerCase().includes(q);
    return matchesCategory && matchesSeverity && matchesSearch;
  });

  const activeCount = rules.filter(r => r.enabled).length;
  const emailCount = rules.filter(r => r.enabled && r.send_email).length;
  const notifCount = rules.filter(r => r.enabled && r.send_notification).length;

  return (
    <div className={`h-full w-full overflow-y-auto p-6 font-sans scrollbar-thin ${isDark ? 'bg-[#060814] text-[#EEEEF5]' : 'bg-slate-50 text-slate-900'}`}>
      <datalist id="world-country-list">
        {ALL_WORLD_COUNTRIES.map(c => (
          <option key={c.code} value={c.label} />
        ))}
      </datalist>

      {/* ── HEADER TITLE & TAB SWITCHER ── */}
      <div className={`flex flex-col md:flex-row md:items-center justify-between gap-4 pb-6 border-b ${isDark ? 'border-[#16223A]' : 'border-slate-200'}`}>
        <div>
          <div className="flex items-center gap-3">
            <div className={`p-2.5 rounded-xl border text-[#3B82F6] shadow-lg shadow-[#3B82F6]/10 ${isDark ? 'bg-[#0A112B] border-[#3B82F6]/40' : 'bg-white border-[#3B82F6]/40'}`}>
              ⚙️
            </div>
            <div>
              <h1 className={`text-xl font-extrabold tracking-tight uppercase font-display ${isDark ? 'text-white' : 'text-slate-900'}`}>
                Rule Builder & Anomaly Engine
              </h1>
              <p className={`text-xs font-mono mt-0.5 ${isDark ? 'text-[#A6B0D0]' : 'text-slate-500'}`}>
                Customize operational thresholds, baseline rules, or define zero-code custom anomaly rules.
              </p>
            </div>
          </div>

          {/* Switchable Tabs Bar */}
          <div className="flex items-center gap-2 mt-4">
            <button
              onClick={() => setActiveTab('core')}
              className={`px-4 py-2 rounded-xl text-xs font-mono font-bold transition-all cursor-pointer flex items-center gap-2 ${
                activeTab === 'core'
                  ? 'bg-[#3B82F6]/20 border border-[#3B82F6]/60 text-[#3B82F6] shadow-md shadow-[#3B82F6]/10'
                  : (isDark ? 'bg-[#0A112B] border border-[#16223A] text-[#A6B0D0] hover:text-white' : 'bg-white border border-slate-300 text-slate-500 hover:text-slate-900')
              }`}
            >
              <span>⚙️ Core System Rules ({rules.length})</span>
            </button>

            <button
              onClick={() => setActiveTab('custom')}
              className={`px-4 py-2 rounded-xl text-xs font-mono font-bold transition-all cursor-pointer flex items-center gap-2 ${
                activeTab === 'custom'
                  ? 'bg-[#3B82F6]/20 border border-[#3B82F6]/60 text-[#3B82F6] shadow-md shadow-[#3B82F6]/10'
                  : (isDark ? 'bg-[#0A112B] border border-[#16223A] text-[#A6B0D0] hover:text-white' : 'bg-white border border-slate-300 text-slate-500 hover:text-slate-900')
              }`}
            >
              <span>✨ Custom User-Defined Rules ({customRules.length})</span>
            </button>
          </div>
        </div>

        <div className="flex items-center gap-3 self-end md:self-auto">
          {activeTab === 'custom' ? (
            <button
              onClick={() => { setEditingCustomRule(null); setIsModalOpen(true); }}
              className="px-4 py-2 rounded-xl bg-[#3B82F6] text-black hover:bg-[#3B82F6]/80 font-mono font-bold text-xs transition-all cursor-pointer flex items-center gap-2 shadow-lg shadow-[#3B82F6]/20"
            >
              <span>➕ Create Custom Rule</span>
            </button>
          ) : isAdmin && (
            <button
              onClick={handleResetAll}
              className={`px-3.5 py-2 rounded-xl hover:bg-red-500/20 border hover:border-red-500/50 text-xs font-mono font-bold transition-all cursor-pointer flex items-center gap-2 ${isDark ? 'bg-[#16223A] border-[#233558] text-[#A6B0D0] hover:text-red-400' : 'bg-slate-100 border-slate-300 text-slate-500 hover:text-red-400'}`}
            >
              🔄 Reset Defaults
            </button>
          )}
        </div>
      </div>

      {/* ── SUMMARY STATS BANNER ── */}
      <div className="grid grid-cols-2 sm:grid-cols-4 gap-5 my-6">
        <div className={`p-5 rounded-2xl border min-h-[96px] flex flex-col justify-between shadow-lg ${isDark ? 'bg-[#0A112B] border-[#16223A]' : 'bg-white border-slate-200'}`}>
          <div className={`text-[10px] font-mono font-bold uppercase tracking-wider ${isDark ? 'text-[#A6B0D0]' : 'text-slate-500'}`}>Total System Rules</div>
          <div className={`text-2xl font-black font-display mt-1.5 ${isDark ? 'text-white' : 'text-slate-900'}`}>{rules.length + customRules.length}</div>
          <div className="text-[10px] font-mono text-emerald-400 mt-1">{rules.length} Core + {customRules.length} Custom</div>
        </div>
        <div className={`p-5 rounded-2xl border min-h-[96px] flex flex-col justify-between shadow-lg ${isDark ? 'bg-[#0A112B] border-[#16223A]' : 'bg-white border-slate-200'}`}>
          <div className={`text-[10px] font-mono font-bold uppercase tracking-wider ${isDark ? 'text-[#A6B0D0]' : 'text-slate-500'}`}>Active Engine Rules</div>
          <div className="text-2xl font-black font-display text-emerald-400 mt-1.5">
            {activeCount + customRules.filter(c => c.enabled).length}
          </div>
          <div className={`text-[10px] font-mono mt-1 ${isDark ? 'text-[#A6B0D0]' : 'text-slate-500'}`}>Real-Time Evaluation Active</div>
        </div>
        <div className={`p-5 rounded-2xl border min-h-[96px] flex flex-col justify-between shadow-lg ${isDark ? 'bg-[#0A112B] border-[#16223A]' : 'bg-white border-slate-200'}`}>
          <div className={`text-[10px] font-mono font-bold uppercase tracking-wider ${isDark ? 'text-[#A6B0D0]' : 'text-slate-500'}`}>Email Alert Toggles</div>
          <div className="text-2xl font-black font-display text-amber-400 mt-1.5">
            {emailCount + customRules.filter(c => c.enabled && c.send_email).length}
          </div>
          <div className={`text-[10px] font-mono mt-1 ${isDark ? 'text-[#A6B0D0]' : 'text-slate-500'}`}>SMTP Gateway Active</div>
        </div>
        <div className={`p-5 rounded-2xl border min-h-[96px] flex flex-col justify-between shadow-lg ${isDark ? 'bg-[#0A112B] border-[#16223A]' : 'bg-white border-slate-200'}`}>
          <div className={`text-[10px] font-mono font-bold uppercase tracking-wider ${isDark ? 'text-[#A6B0D0]' : 'text-slate-500'}`}>In-App Notifications</div>
          <div className="text-2xl font-black font-display text-blue-400 mt-1.5">
            {notifCount + customRules.filter(c => c.enabled && c.send_notification).length}
          </div>
          <div className={`text-[10px] font-mono mt-1 ${isDark ? 'text-[#A6B0D0]' : 'text-slate-500'}`}>Feed Active</div>
        </div>
      </div>

      {/* ── NOTIFICATION ALERT BANNER ── */}
      {saveStatus && (
        <div className={`p-3 mb-6 rounded-xl border text-xs font-mono font-bold flex items-center justify-between transition-all ${
          saveStatus.type === 'success'
            ? 'bg-emerald-500/10 border-emerald-500/40 text-emerald-400'
            : 'bg-red-500/10 border-red-500/40 text-red-400'
        }`}>
          <span>{saveStatus.msg}</span>
          <button onClick={() => setSaveStatus(null)} className={isDark ? 'text-white hover:opacity-75' : 'text-slate-900 hover:opacity-75'}>✕</button>
        </div>
      )}

      {/* ── TAB 1: CORE SYSTEM RULES (DEFAULT) ── */}
      {activeTab === 'core' && (
        <>
          {isAdmin && <AdminOverridesReview isDark={isDark} />}
          {/* Filters Bar */}
          <div className={`p-4 rounded-xl border mb-6 flex flex-col md:flex-row gap-4 items-center justify-between ${isDark ? 'bg-[#0A112B] border-[#16223A]' : 'bg-white border-slate-200'}`}>
            <div className="w-full md:w-80">
              <input
                type="text"
                placeholder="🔍 Search rule code, name, or metric..."
                value={searchQuery}
                onChange={e => setSearchQuery(e.target.value)}
                className={`w-full border rounded-xl px-3.5 py-2 text-xs focus:outline-none focus:border-[#3B82F6] font-mono ${isDark ? 'bg-[#060814] border-[#16223A] text-white' : 'bg-slate-50 border-slate-300 text-slate-900'}`}
              />
            </div>

            <div className="flex flex-wrap items-center gap-3 w-full md:w-auto">
              <div className="flex items-center gap-2">
                <span className={`text-[10px] font-mono uppercase ${isDark ? 'text-[#A6B0D0]' : 'text-slate-500'}`}>Category:</span>
                <select
                  value={selectedCategory}
                  onChange={e => setSelectedCategory(e.target.value)}
                  className={`text-xs font-mono text-[#3B82F6] rounded-xl px-3 py-1.5 focus:outline-none cursor-pointer border ${isDark ? 'bg-[#060814] border-[#16223A]' : 'bg-slate-50 border-slate-300'}`}
                >
                  {categories.map(cat => (
                    <option key={cat} value={cat}>{cat}</option>
                  ))}
                </select>
              </div>

              <div className="flex items-center gap-2">
                <span className={`text-[10px] font-mono uppercase ${isDark ? 'text-[#A6B0D0]' : 'text-slate-500'}`}>Severity:</span>
                <select
                  value={selectedSeverity}
                  onChange={e => setSelectedSeverity(e.target.value)}
                  className={`text-xs font-mono text-amber-400 rounded-xl px-3 py-1.5 focus:outline-none cursor-pointer uppercase border ${isDark ? 'bg-[#060814] border-[#16223A]' : 'bg-slate-50 border-slate-300'}`}
                >
                  {severities.map(sev => (
                    <option key={sev} value={sev}>{sev}</option>
                  ))}
                </select>
              </div>
            </div>
          </div>

          {/* Cards Grid */}
          {loading ? (
            <div className={`py-20 text-center font-mono text-xs animate-pulse ${isDark ? 'text-[#A6B0D0]' : 'text-slate-500'}`}>
              Loading system rules configuration from ShaktiDB...
            </div>
          ) : filteredRules.length === 0 ? (
            <div className={`py-20 text-center font-mono text-xs border border-dashed rounded-2xl ${isDark ? 'text-[#A6B0D0] border-[#16223A]' : 'text-slate-500 border-slate-300'}`}>
              No rules matched your search or category filter.
            </div>
          ) : !isAdmin ? (
            <UserCoreRules codes={new Set(filteredRules.map(r => r.rule_code))} isDark={isDark} />
          ) : (
            <fieldset disabled={!isAdmin} style={{ border: 0, margin: 0, padding: 0, minWidth: 0 }} className="space-y-4">
              {filteredRules.map(rule => {
                const sevStyle = SEVERITY_COLORS[rule.severity_level] || SEVERITY_COLORS.medium;
                const isSaving = savingRuleCode === rule.rule_code;
                const ruleErrors = validationErrors[rule.rule_code] || {};
                const hasErrors = Object.keys(ruleErrors).length > 0;
                const isExpanded = !!expandedDetails[rule.rule_code];

                return (
                  <div
                    key={rule.rule_code}
                    className={`p-5 rounded-2xl border transition-all ${
                      rule.enabled
                        ? (isDark ? 'bg-[#0A112B]/90 border-[#16223A] hover:border-[#233558]' : 'bg-white border-slate-200 hover:border-slate-300')
                        : (isDark ? 'bg-[#060814]/60 border-[#16223A]/50 opacity-60' : 'bg-slate-50/60 border-slate-200/50 opacity-60')
                    }`}
                  >
                    {/* Top Bar */}
                    <div className={`flex flex-col sm:flex-row sm:items-start justify-between gap-3 border-b pb-4 mb-4 ${isDark ? 'border-[#16223A]' : 'border-slate-200'}`}>
                      <div className="flex items-start gap-3 flex-1">
                        <span className={`font-mono text-sm font-black text-[#3B82F6] px-2.5 py-1 rounded-lg border border-[#3B82F6]/30 mt-0.5 shrink-0 ${isDark ? 'bg-[#060814]' : 'bg-slate-50'}`}>
                          {rule.rule_code}
                        </span>
                        <div className="flex-1">
                          <h3 className={`font-bold text-sm font-display flex flex-wrap items-center gap-2 ${isDark ? 'text-white' : 'text-slate-900'}`}>
                            <span>{rule.name}</span>
                            <span className={`text-[10px] font-mono font-normal px-2 py-0.5 rounded ${isDark ? 'text-[#A6B0D0] bg-[#16223A]' : 'text-slate-500 bg-slate-100'}`}>
                              {rule.category}
                            </span>
                          </h3>
                          <p
                            onClick={() => toggleDetailsExpand(rule.rule_code)}
                            className={`text-xs font-mono mt-0.5 cursor-pointer transition-colors flex items-center gap-1.5 ${isDark ? 'text-[#A6B0D0] hover:text-white' : 'text-slate-500 hover:text-slate-900'}`}
                          >
                            <span>{rule.description}</span>
                            <span className="text-[10px] text-[#3B82F6] font-bold underline shrink-0">
                              {isExpanded ? '▲ Hide Explanation' : '📖 Read Rule Logic & Example'}
                            </span>
                          </p>

                          {/* Expandable Detailed Explanation & Real-World Example */}
                          {isExpanded && <RuleDocPanel rule={rule} isDark={isDark} />}
                        </div>
                      </div>

                      <div className="flex items-center gap-2.5 self-end sm:self-center">
                        <select
                          value={rule.severity_level}
                          onChange={e => handleSeverityChange(rule.rule_code, e.target.value)}
                          className={`text-xs font-mono font-bold uppercase rounded-xl px-3 py-1.5 border cursor-pointer ${sevStyle.badge}`}
                        >
                          <option value="critical" className={`text-red-400 ${isDark ? 'bg-[#060814]' : 'bg-white'}`}>CRITICAL</option>
                          <option value="high" className={`text-amber-400 ${isDark ? 'bg-[#060814]' : 'bg-white'}`}>HIGH</option>
                          <option value="medium" className={`text-blue-400 ${isDark ? 'bg-[#060814]' : 'bg-white'}`}>MEDIUM</option>
                          <option value="low" className={`text-slate-400 ${isDark ? 'bg-[#060814]' : 'bg-white'}`}>LOW</option>
                        </select>

                        <button
                          onClick={() => handleResetRule(rule.rule_code)}
                          disabled={isSaving}
                          className={`px-3 py-1.5 rounded-xl border hover:border-amber-500/50 font-mono font-bold text-xs transition-all cursor-pointer disabled:opacity-50 flex items-center gap-1 ${isDark ? 'bg-[#16223A] border-[#233558] text-[#A6B0D0] hover:text-amber-400' : 'bg-slate-100 border-slate-300 text-slate-500 hover:text-amber-600'}`}
                        >
                          🔄 Reset Default
                        </button>

                        <button
                          onClick={() => handleSaveRule(rule)}
                          disabled={isSaving || hasErrors}
                          className={`px-4 py-1.5 rounded-xl border font-mono font-bold text-xs transition-all flex items-center gap-1.5 ${
                            hasErrors
                              ? 'bg-red-500/10 border-red-500/40 text-red-400 opacity-60 cursor-not-allowed'
                              : 'bg-[#3B82F6]/10 border-[#3B82F6]/40 hover:bg-[#3B82F6] text-[#3B82F6] hover:text-black cursor-pointer'
                          }`}
                        >
                          {isSaving ? 'Saving...' : '💾 Save Rule'}
                        </button>
                      </div>
                    </div>

                    {/* Switches */}
                    <div className={`grid grid-cols-1 sm:grid-cols-3 gap-4 mb-4 p-3.5 rounded-xl border ${isDark ? 'bg-[#060814] border-[#16223A]' : 'bg-slate-50 border-slate-200'}`}>
                      <div className="flex items-center justify-between">
                        <div className="flex flex-col">
                          <div className="flex items-center gap-1.5">
                            <span className={`w-2.5 h-2.5 rounded-full ${rule.enabled ? 'bg-emerald-400 animate-pulse' : 'bg-slate-600'}`} />
                            <span className={`text-xs font-mono font-bold ${isDark ? 'text-[#EEEEF5]' : 'text-slate-900'}`}>Rule Status</span>
                          </div>
                          <span className={`text-[10px] font-mono mt-0.5 ${isDark ? 'text-[#A6B0D0]' : 'text-slate-500'}`}>
                            {rule.enabled ? '🟢 Active' : '🔴 Inactive'}
                          </span>
                        </div>
                        <label className="relative inline-flex items-center cursor-pointer">
                          <input
                            type="checkbox"
                            checked={rule.enabled}
                            onChange={() => handleToggle(rule.rule_code, 'enabled')}
                            className="sr-only peer"
                          />
                          <div className={`w-10 h-5 rounded-full peer peer-checked:bg-emerald-500 after:content-[''] after:absolute after:top-[2px] after:left-[2px] after:bg-white after:rounded-full after:h-4 after:w-4 after:transition-all peer-checked:after:translate-x-full ${isDark ? 'bg-[#16223A]' : 'bg-slate-300'}`}></div>
                        </label>
                      </div>

                      <div className={`flex items-center justify-between border-t sm:border-t-0 sm:border-l pt-2 sm:pt-0 sm:pl-4 ${isDark ? 'border-[#16223A]' : 'border-slate-200'}`}>
                        <div className="flex flex-col">
                          <div className="flex items-center gap-1.5">
                            <span className="text-xs">✉️</span>
                            <span className={`text-xs font-mono font-bold ${isDark ? 'text-[#EEEEF5]' : 'text-slate-900'}`}>Send Email Alert</span>
                          </div>
                          <span className={`text-[10px] font-mono mt-0.5 ${isDark ? 'text-[#A6B0D0]' : 'text-slate-500'}`}>
                            {rule.send_email ? 'Email Dispatch ON' : 'Email Dispatch OFF'}
                          </span>
                        </div>
                        <label className="relative inline-flex items-center cursor-pointer">
                          <input
                            type="checkbox"
                            checked={rule.send_email}
                            onChange={() => handleToggle(rule.rule_code, 'send_email')}
                            className="sr-only peer"
                          />
                          <div className={`w-10 h-5 rounded-full peer peer-checked:bg-amber-500 after:content-[''] after:absolute after:top-[2px] after:left-[2px] after:bg-white after:rounded-full after:h-4 after:w-4 after:transition-all peer-checked:after:translate-x-full ${isDark ? 'bg-[#16223A]' : 'bg-slate-300'}`}></div>
                        </label>
                      </div>

                      <div className={`flex items-center justify-between border-t sm:border-t-0 sm:border-l pt-2 sm:pt-0 sm:pl-4 ${isDark ? 'border-[#16223A]' : 'border-slate-200'}`}>
                        <div className="flex flex-col">
                          <div className="flex items-center gap-1.5">
                            <span className="text-xs">🔔</span>
                            <span className={`text-xs font-mono font-bold ${isDark ? 'text-[#EEEEF5]' : 'text-slate-900'}`}>In-App Alert</span>
                          </div>
                          <span className={`text-[10px] font-mono mt-0.5 ${isDark ? 'text-[#A6B0D0]' : 'text-slate-500'}`}>
                            {rule.send_notification ? 'Notification Feed ON' : 'Notification Feed OFF'}
                          </span>
                        </div>
                        <label className="relative inline-flex items-center cursor-pointer">
                          <input
                            type="checkbox"
                            checked={rule.send_notification}
                            onChange={() => handleToggle(rule.rule_code, 'send_notification')}
                            className="sr-only peer"
                          />
                          <div className={`w-10 h-5 rounded-full peer peer-checked:bg-blue-500 after:content-[''] after:absolute after:top-[2px] after:left-[2px] after:bg-white after:rounded-full after:h-4 after:w-4 after:transition-all peer-checked:after:translate-x-full ${isDark ? 'bg-[#16223A]' : 'bg-slate-300'}`}></div>
                        </label>
                      </div>
                    </div>

                    {/* Metrics / Bounds */}
                    {rule.thresholds && Object.keys(rule.thresholds).length > 0 && (
                      <div className={`p-3.5 rounded-xl border mb-3 ${isDark ? 'bg-[#060814] border-[#16223A]' : 'bg-slate-50 border-slate-200'}`}>
                        <div className={`text-[10px] font-mono uppercase font-bold mb-2.5 ${isDark ? 'text-[#A6B0D0]' : 'text-slate-500'}`}>
                          Rule Operational Metrics & Bounds
                        </div>
                        <div className="grid grid-cols-1 sm:grid-cols-2 md:grid-cols-3 gap-3.5">
                          {Object.entries(rule.thresholds).map(([key, val]) => {
                            const meta = THRESHOLD_META[key] || { label: formatMetricLabel(key), unit: '', example: `e.g. ${val}`, type: 'number' };
                            const fieldError = ruleErrors[key];

                            if (meta.type === 'squawks_select') {
                              const squawksList = Array.isArray(val) ? val : [];
                              const presetSquawks = [
                                { code: '7700', label: '7700 Emergency' },
                                { code: '7500', label: '7500 Hijack' },
                                { code: '7600', label: '7600 Radio Loss' },
                                { code: '7400', label: '7400 Unmanned' }
                              ];

                              return (
                                <div key={key} className={`col-span-full flex flex-col gap-2 p-3 rounded-lg border ${isDark ? 'bg-[#0A112B] border-[#16223A]' : 'bg-white border-slate-200'}`}>
                                  <label className="text-[11px] font-mono font-bold text-[#3B82F6]">
                                    Emergency Squawk Codes
                                  </label>
                                  <div className="flex flex-wrap gap-2 items-center">
                                    {squawksList.map(sq => (
                                      <span key={sq} className="inline-flex items-center gap-1.5 px-3 py-1 rounded-lg text-xs font-mono font-bold bg-red-500/20 border border-red-500/60 text-red-400">
                                        <span>✅ {sq}</span>
                                        <button type="button" onClick={() => handleSquawkToggle(rule.rule_code, sq)} className="text-red-300 ml-1">✕</button>
                                      </span>
                                    ))}
                                    {presetSquawks.filter(p => !squawksList.includes(p.code)).map(p => (
                                      <button key={p.code} type="button" onClick={() => handleSquawkToggle(rule.rule_code, p.code)} className={`px-3 py-1 rounded-lg text-xs font-mono font-bold border ${isDark ? 'border-[#16223A] text-[#A6B0D0]' : 'border-slate-300 text-slate-500'}`}>
                                        + {p.label}
                                      </button>
                                    ))}
                                  </div>
                                  <div className="flex items-center gap-2 max-w-sm mt-1">
                                    <input
                                      type="text"
                                      maxLength={4}
                                      placeholder="Type custom squawk (e.g. 7000)..."
                                      value={customSquawkInput}
                                      onChange={e => setCustomSquawkInput(e.target.value)}
                                      className={`flex-1 border text-xs font-mono rounded-lg px-3 py-1 focus:border-[#3B82F6] focus:outline-none ${isDark ? 'bg-[#060814] border-[#16223A] text-white' : 'bg-slate-50 border-slate-300 text-slate-900'}`}
                                    />
                                    <button type="button" onClick={() => handleAddCustomSquawk(rule.rule_code)} className="px-3 py-1 bg-[#3B82F6]/20 border border-[#3B82F6]/40 text-[#3B82F6] rounded-lg text-xs font-bold">
                                      + Add Code
                                    </button>
                                  </div>
                                </div>
                              );
                            }

                            return (
                              <div key={key} className="flex flex-col gap-1">
                                <label className="text-[10px] font-mono font-bold text-[#3B82F6]" title={key}>{meta.label}</label>
                                <input
                                  type="number"
                                  step={meta.step || 1}
                                  value={val}
                                  onChange={e => handleThresholdChange(rule.rule_code, key, e.target.value)}
                                  className={`border rounded-lg px-2.5 py-1 text-xs font-mono focus:outline-none ${isDark ? 'bg-[#0A112B] text-white' : 'bg-white text-slate-900'} ${
                                    fieldError ? 'border-red-500 bg-red-500/10' : (isDark ? 'border-[#16223A] focus:border-[#3B82F6]' : 'border-slate-300 focus:border-[#3B82F6]')
                                  }`}
                                />
                                {fieldError && <span className="text-[9px] text-red-400 font-bold">⚠️ {fieldError}</span>}
                              </div>
                            );
                          })}
                        </div>
                      </div>
                    )}

                    {/* Monitored Countries */}
                    {rule.category === 'Military Boundary' && (
                      <div className="p-3.5 rounded-xl bg-[#060814] border border-[#16223A]">
                        <div className="text-[10px] font-mono uppercase text-[#A6B0D0] font-bold mb-2">
                          Monitored Airspace Countries ({(rule.monitored_countries || []).length})
                        </div>
                        <div className="flex flex-wrap gap-2 mb-2">
                          {(rule.monitored_countries || []).map(c => (
                            <span key={c} className="inline-flex items-center gap-1 px-2.5 py-1 rounded-lg bg-[#0A112B] border border-[#233558] text-xs font-mono text-white capitalize">
                              <span>{c}</span>
                              <button onClick={() => handleRemoveCountry(rule.rule_code, c)} className="text-red-400 ml-1">✕</button>
                            </span>
                          ))}
                        </div>
                        <div className="flex items-center gap-2 max-w-lg">
                          <input
                            type="text"
                            list="world-country-list"
                            placeholder="Type or select country (e.g. Pakistan, Qatar...)"
                            value={countryInputs[rule.rule_code] || ''}
                            onChange={e => setCountryInputs({ ...countryInputs, [rule.rule_code]: e.target.value })}
                            className={`flex-1 border text-xs font-mono rounded-lg px-3 py-1.5 focus:border-[#3B82F6] focus:outline-none ${isDark ? 'bg-[#0A112B] border-[#16223A] text-white' : 'bg-white border-slate-300 text-slate-900'}`}
                          />
                          <button onClick={() => handleAddCountry(rule.rule_code)} className="px-3.5 py-1.5 bg-[#3B82F6]/20 border border-[#3B82F6]/40 text-[#3B82F6] rounded-lg text-xs font-bold">
                            + Add Country
                          </button>
                        </div>
                      </div>
                    )}

                    {/* Monitored Priority Airbases / Airports (STRICTLY FOR AIR-001 ONLY) */}
                    {rule.rule_code === 'AIR-001' && (() => {
                      const filteredCategoryAirports = categoryAirports.filter(apt => {
                        if (!airportFilterTerm) return true;
                        const term = airportFilterTerm.toLowerCase();
                        return (
                          apt.ident.toLowerCase().includes(term) ||
                          (apt.name || '').toLowerCase().includes(term) ||
                          (apt.iso_country || '').toLowerCase().includes(term) ||
                          (apt.municipality || '').toLowerCase().includes(term)
                        );
                      });

                      return (
                        <div className="p-4 rounded-xl bg-[#060814] border border-[#16223A] mt-4 space-y-3.5">
                          {/* Title & Current Count Header */}
                          <div className="flex flex-col sm:flex-row sm:items-center justify-between gap-2 border-b border-[#16223A] pb-3">
                            <div>
                              <div className="text-xs font-mono uppercase text-white font-bold flex items-center gap-2">
                                <span>✈️ MONITORED PRIORITY AIRBASES / AIRPORTS</span>
                                <span className="px-2.5 py-0.5 rounded-full bg-[#3B82F6]/20 border border-[#3B82F6]/40 text-[#3B82F6] font-mono text-[11px] font-bold">
                                  ({(rule.monitored_airports || []).length})
                                </span>
                              </div>
                              <p className="text-[10px] text-[#A6B0D0] font-sans mt-0.5">
                                Choose a category, filter the list and click airports to include or remove them for this rule.
                              </p>
                            </div>

                            <div className="flex items-center gap-2">
                              <button
                                type="button"
                                onClick={() => handleSelectAllPriorityAirbases(rule.rule_code)}
                                className="px-2.5 py-1 bg-[#EC4899]/20 border border-[#EC4899]/40 text-[#EC4899] hover:bg-[#EC4899]/30 rounded-lg text-xs font-bold transition-all flex items-center gap-1 cursor-pointer"
                              >
                                <span>⭐ Select All Priority</span>
                              </button>
                              <button
                                type="button"
                                onClick={() => handleClearAllAirbases(rule.rule_code)}
                                className="px-2.5 py-1 bg-red-500/20 border border-red-500/40 text-red-400 hover:bg-red-500/30 rounded-lg text-xs font-bold transition-all cursor-pointer"
                              >
                                Clear All
                              </button>
                            </div>
                          </div>

                          {/* Active Selected Airbases Tag Chips */}
                          {(rule.monitored_airports || []).length > 0 && (
                            <div className="p-2.5 rounded-lg bg-[#0A112B] border border-[#16223A]">
                              <div className="text-[10px] font-mono text-[#A6B0D0] uppercase font-bold mb-1.5 flex items-center justify-between">
                                <span>Currently Monitored Airbases ({(rule.monitored_airports || []).length}):</span>
                                <span className="text-[9px] text-[#3B82F6]">Click ✕ on any chip to remove</span>
                              </div>
                              <div className="flex flex-wrap gap-1.5 max-h-32 overflow-y-auto pr-1 custom-scrollbar">
                                {(rule.monitored_airports || []).map(ident => {
                                  const upIdent = ident.toUpperCase();
                                  const meta = airportMetaCache[upIdent] || {};
                                  const name = meta.name ? `${meta.name}` : upIdent;
                                  const country = meta.iso_country ? ` (${meta.iso_country})` : '';
                                  return (
                                    <span key={upIdent} className="inline-flex items-center gap-1 px-2.5 py-1 rounded-lg bg-[#16223A] border border-[#2A3E66] text-xs font-mono text-white">
                                      <span className="font-bold text-[#3B82F6]">{upIdent}</span>
                                      <span className="text-[#A6B0D0] text-[11px] truncate max-w-[180px]">{name}{country}</span>
                                      <button
                                        type="button"
                                        onClick={() => handleRemoveAirport(rule.rule_code, upIdent)}
                                        className="text-red-400 hover:text-red-300 ml-1 font-bold"
                                        title="Remove Airbase"
                                      >
                                        ✕
                                      </button>
                                    </span>
                                  );
                                })}
                              </div>
                            </div>
                          )}

                          {/* 2-Level Selection Controls */}
                          <div className="grid grid-cols-1 md:grid-cols-3 gap-3">
                            {/* Dropdown 1: Select Airport Category/Type */}
                            <div>
                              <label className="block text-[10px] font-mono uppercase text-[#A6B0D0] font-bold mb-1">
                                1. Select Airport Category / Type:
                              </label>
                              <select
                                value={selectedAirportCategory}
                                onChange={e => setSelectedAirportCategory(e.target.value)}
                                className="w-full bg-[#0A112B] border border-[#16223A] text-xs font-mono text-white rounded-lg px-3 py-2 focus:border-[#3B82F6] focus:outline-none cursor-pointer"
                              >
                                {AIRPORT_CATEGORIES.map(cat => (
                                  <option key={cat.value} value={cat.value} className="bg-[#0A112B] text-white">
                                    {cat.label}
                                  </option>
                                ))}
                              </select>
                            </div>

                            {/* Dropdown 2: Filter Input within Category */}
                            <div className="md:col-span-2">
                              <label className="block text-[10px] font-mono uppercase text-[#A6B0D0] font-bold mb-1">
                                2. Search & Filter Airports in "{AIRPORT_CATEGORIES.find(c => c.value === selectedAirportCategory)?.label || selectedAirportCategory}":
                              </label>
                              <input
                                type="text"
                                placeholder="Type ICAO code, Airport Name, or Country (e.g. Nur Khan, OPRN, PK)..."
                                value={airportFilterTerm}
                                onChange={e => setAirportFilterTerm(e.target.value)}
                                className="w-full bg-[#0A112B] border border-[#16223A] text-xs font-mono text-white rounded-lg px-3 py-2 focus:border-[#3B82F6] focus:outline-none"
                              />
                            </div>
                          </div>

                          {/* Dropdown 2 Selection List Checklist */}
                          <div className="rounded-lg border border-[#16223A] bg-[#0A112B] overflow-hidden">
                            <div className="p-2 bg-[#060814] border-b border-[#16223A] text-[10px] font-mono text-[#A6B0D0] flex items-center justify-between">
                              <span>Click any row or checkbox to include or remove airport</span>
                              <span>
                                {loadingAirports ? 'Loading airports...' : `Showing ${filteredCategoryAirports.length} airports`}
                              </span>
                            </div>

                            {loadingAirports ? (
                              <div className="p-6 text-center text-xs font-mono text-[#A6B0D0] animate-pulse">
                                ⏳ Fetching master airport database records...
                              </div>
                            ) : (
                              <div className="max-h-56 overflow-y-auto custom-scrollbar divide-y divide-[#16223A]">
                                {filteredCategoryAirports.length === 0 ? (
                                  <div className="p-4 text-center text-xs font-mono text-[#A6B0D0]">
                                    No airports match filter "{airportFilterTerm}"
                                  </div>
                                ) : (
                                  filteredCategoryAirports.map(apt => {
                                    const upIdent = apt.ident.toUpperCase();
                                    const isSelected = (rule.monitored_airports || []).map(a => a.toUpperCase()).includes(upIdent);
                                    return (
                                      <div
                                        key={upIdent}
                                        onClick={() => handleToggleAirport(rule.rule_code, apt)}
                                        className={`px-3 py-2 text-xs flex items-center justify-between cursor-pointer transition-colors ${
                                          isSelected ? 'bg-[#3B82F6]/20 text-white font-medium' : 'hover:bg-[#16223A]/60 text-[#CBD5E1]'
                                        }`}
                                      >
                                        <div className="flex items-center gap-2 truncate pr-2">
                                          <input
                                            type="checkbox"
                                            checked={isSelected}
                                            onChange={() => {}}
                                            className="cursor-pointer accent-[#3B82F6]"
                                          />
                                          <span className={`font-mono text-xs px-1.5 py-0.5 rounded ${isSelected ? 'bg-[#3B82F6] text-white font-bold' : 'bg-[#16223A] text-[#93C5FD]'}`}>
                                            {upIdent}
                                          </span>
                                          <span className="truncate">{apt.name}</span>
                                          {apt.municipality && <span className="text-[11px] text-[#A6B0D0]">({apt.municipality})</span>}
                                        </div>

                                        <div className="flex items-center gap-2 font-mono text-[11px] shrink-0">
                                          <span className="text-[#94A3B8]">{apt.iso_country}</span>
                                          {apt.is_priority && <span className="text-pink-400 font-bold" title="Priority Airbase">⭐ Priority</span>}
                                          {apt.is_military && <span className="text-red-400 font-bold" title="Military Airbase">🛡️ Military</span>}
                                        </div>
                                      </div>
                                    );
                                  })
                                )}
                              </div>
                            )}
                          </div>
                        </div>
                      );
                    })()}

                    {/* Monitored Circular Geofences (STRICTLY FOR GEO-001 ONLY) */}
                    {rule.rule_code === 'GEO-001' && (() => {
                      const geofences = rule.monitored_geofences || [];
                      return (
                        <div className="p-4 rounded-xl bg-[#060814] border border-[#16223A] mt-4 space-y-3.5">
                          <div className="flex flex-col sm:flex-row sm:items-center justify-between gap-2 border-b border-[#16223A] pb-3">
                            <div>
                              <div className="text-xs font-mono uppercase text-white font-bold flex items-center gap-2">
                                <span>📍 MONITORED CIRCULAR GEOFENCES</span>
                                <span className="px-2.5 py-0.5 rounded-full bg-[#3B82F6]/20 border border-[#3B82F6]/40 text-[#3B82F6] font-mono text-[11px] font-bold">
                                  ({geofences.length})
                                </span>
                              </div>
                              <p className="text-[10px] text-amber-300 font-sans mt-0.5">
                                Geofences use atomic per-zone operations; general rule saves never replace this list.
                              </p>
                            </div>
                          </div>

                          {/* Active Monitored Geofences List */}
                          {geofences.length > 0 && (
                            <div className="p-2.5 rounded-lg bg-[#0A112B] border border-[#16223A]">
                              <div className="text-[10px] font-mono text-[#A6B0D0] uppercase font-bold mb-2 flex items-center justify-between">
                                <span>Active Monitored Geofence Zones ({geofences.length}):</span>
                                <span className="text-[9px] text-slate-400">Each removal is an atomic server operation</span>
                              </div>
                              <div className="grid grid-cols-1 sm:grid-cols-2 gap-2 max-h-48 overflow-y-auto pr-1 custom-scrollbar">
                                {geofences.map(gf => (
                                  <div key={gf.id || `${gf.lat}_${gf.lon}`} className="flex items-center justify-between p-2 rounded-lg bg-[#16223A] border border-[#2A3E66] text-xs font-mono text-white">
                                    <div className="truncate pr-2">
                                      <div className="font-bold text-[#60A5FA] truncate">{gf.name || 'Geofence Zone'}</div>
                                      <div className="text-[10px] text-[#A6B0D0]">
                                        Lat: {gf.lat?.toFixed(4)}°, Lon: {gf.lon?.toFixed(4)}° | R: {gf.radius_km} km
                                      </div>
                                    </div>
                                    <button
                                      type="button"
                                      onClick={async () => {
                                        if (!gf.id || !window.confirm(`Delete geofence “${gf.name || gf.id}”?`)) return;
                                        try {
                                          const result = await api.rules.deleteGeofence(gf.id);
                                          if (result?.status !== 'success' || !Array.isArray(result.monitored_geofences)) {
                                            throw new Error('The server did not confirm the geofence deletion.');
                                          }
                                          setRules(prev => prev.map(item => item.rule_code === 'GEO-001'
                                            ? { ...item, monitored_geofences: result.monitored_geofences }
                                            : item));
                                          window.dispatchEvent(new Event('geofencesUpdated'));
                                          setSaveStatus(result.cache_refreshed === false
                                            ? { type: 'error', msg: `Geofence deleted, but alert cache refresh failed (${result.cache_refresh_action || 'automatic refresh pending'}). The deletion is saved; do not retry.` }
                                            : { type: 'success', msg: 'Geofence deleted.' });
                                        } catch (error) {
                                          setSaveStatus({ type: 'error', msg: `Could not delete geofence: ${error.message}` });
                                        }
                                      }}
                                      className="ml-2 shrink-0 rounded border border-red-500/40 px-2 py-1 text-[9px] font-bold text-red-300 hover:bg-red-500/10"
                                    >Remove</button>
                                  </div>
                                ))}
                              </div>
                            </div>
                          )}
                        </div>
                      );
                    })()}
                  </div>
                );
              })}
            </fieldset>
          )}
        </>
      )}

      {/* ── TAB 2: CUSTOM USER-DEFINED RULES ── */}
      {activeTab === 'custom' && (
        <div className="space-y-4">
          <div className={`p-4 rounded-xl border flex items-center justify-between ${isDark ? 'bg-[#0A112B] border-[#16223A]' : 'bg-white border-slate-200'}`}>
            <div>
              <h3 className={`text-sm font-bold font-display ${isDark ? 'text-white' : 'text-slate-900'}`}>✨ Custom User-Defined Rules Engine</h3>
              <p className={`text-xs font-mono mt-0.5 ${isDark ? 'text-[#A6B0D0]' : 'text-slate-500'}`}>
                {isAdmin
                  ? 'Rules created by administrators (shared, alert everyone) and by users (private to their owner; shown with the owner). Evaluated in real time.'
                  : 'Rules set by administrators alert everyone and are read-only. Rules you create here alert only you.'}
              </p>
            </div>
            <button
              onClick={() => { setEditingCustomRule(null); setIsModalOpen(true); }}
              className="px-4 py-2 rounded-xl bg-[#3B82F6] text-black font-mono font-bold text-xs hover:bg-[#3B82F6]/80 transition-all cursor-pointer"
            >
              + Create Custom Rule
            </button>
          </div>

          {customRules.length === 0 ? (
            <div className={`py-20 text-center font-mono text-xs border border-dashed rounded-2xl ${isDark ? 'text-[#A6B0D0] border-[#16223A]' : 'text-slate-500 border-slate-300'}`}>
              <p className={`text-sm font-bold mb-1 ${isDark ? 'text-white' : 'text-slate-900'}`}>No Custom Rules Defined Yet</p>
              <p className={`text-xs mb-4 ${isDark ? 'text-[#A6B0D0]' : 'text-slate-500'}`}>Click the "+ Create Custom Rule" button to define your first dynamic condition rule without writing code.</p>
              <button
                onClick={() => { setEditingCustomRule(null); setIsModalOpen(true); }}
                className="px-4 py-2 rounded-xl bg-[#3B82F6]/20 border border-[#3B82F6]/40 text-[#3B82F6] hover:bg-[#3B82F6] hover:text-black font-mono font-bold text-xs transition-all cursor-pointer"
              >
                + Create Custom Rule Now
              </button>
            </div>
          ) : (
            <div className="space-y-4">
              {customRules.map(cRule => {
                const sevStyle = SEVERITY_COLORS[cRule.severity_level] || SEVERITY_COLORS.high;
                return (
                  <div key={cRule.rule_code} className={`p-5 rounded-2xl border transition-all ${isDark ? 'bg-[#0A112B]/90 border-[#3B82F6]/30 hover:border-[#3B82F6]/60' : 'bg-white border-[#3B82F6]/30 hover:border-[#3B82F6]/60'}`}>
                    {/* Header */}
                    <div className={`flex flex-col sm:flex-row sm:items-start justify-between gap-3 border-b pb-4 mb-4 ${isDark ? 'border-[#16223A]' : 'border-slate-200'}`}>
                      <div className="flex items-start gap-3 flex-1">
                        <span className={`font-mono text-sm font-black text-purple-400 px-2.5 py-1 rounded-lg border border-purple-500/40 shrink-0 ${isDark ? 'bg-[#060814]' : 'bg-slate-50'}`}>
                          {cRule.rule_code}
                        </span>
                        <div className="flex-1">
                          <h3 className={`font-bold text-sm font-display flex flex-wrap items-center gap-2 ${isDark ? 'text-white' : 'text-slate-900'}`}>
                            <span>{cRule.name}</span>
                            <span className="text-[10px] font-mono text-purple-300 font-normal px-2 py-0.5 rounded bg-purple-950/60 border border-purple-800/40">
                              {cRule.category || 'Custom Rule'}
                            </span>
                            <span className={`text-[10px] font-mono text-[#3B82F6] font-bold px-2 py-0.5 rounded ${isDark ? 'bg-[#060814]' : 'bg-slate-50'}`}>
                              Logic: {cRule.logic_operator || 'AND'}
                            </span>
                            {cRule.set_by_admin ? (
                              <span className="text-[10px] font-mono font-bold px-2 py-0.5 rounded border border-purple-500/50 text-purple-300">Set by admin (everyone)</span>
                            ) : (
                              <span className="text-[10px] font-mono font-bold px-2 py-0.5 rounded border border-emerald-500/50 text-emerald-300">
                                {cRule.owner_email && cRule.owner_email !== (platformUser?.email || '').toLowerCase() ? `Private · owner ${cRule.owner_email}` : 'Private · only you'}
                              </span>
                            )}
                          </h3>
                          <p
                            onClick={() => toggleDetailsExpand(cRule.rule_code)}
                            className={`text-xs font-mono mt-0.5 cursor-pointer transition-colors flex items-center gap-1.5 ${isDark ? 'text-[#A6B0D0] hover:text-white' : 'text-slate-500 hover:text-slate-900'}`}
                          >
                            <span>{cRule.description || 'Custom user anomaly rule'}</span>
                            <span className="text-[10px] text-[#3B82F6] font-bold underline shrink-0">
                              {expandedDetails[cRule.rule_code] ? '▲ Hide Explanation' : '📖 Read Rule Logic & Example'}
                            </span>
                          </p>

                          {/* Expandable Detailed Explanation & Real-World Example */}
                          {expandedDetails[cRule.rule_code] && (() => {
                            const doc = getRuleDoc(cRule.rule_code, cRule.name, cRule.category, cRule.description);
                            return (
                              <div className={`mt-3.5 p-4 rounded-xl border border-[#3B82F6]/40 space-y-3.5 animate-fadeIn ${isDark ? 'bg-[#060814]' : 'bg-slate-50'}`}>
                                <div>
                                  <div className="text-[10px] font-mono font-bold uppercase tracking-wider text-[#3B82F6] flex items-center gap-1.5 mb-1">
                                    <span>📘 Rule Trigger & Technical Logic</span>
                                  </div>
                                  <p className={`text-xs font-mono leading-relaxed p-2.5 rounded-lg border ${isDark ? 'text-[#E2E8F0] bg-[#0A112B] border-[#16223A]' : 'text-slate-700 bg-white border-slate-200'}`}>
                                    {doc.logic}
                                  </p>
                                </div>

                                <div>
                                  <div className="text-[10px] font-mono font-bold uppercase tracking-wider text-amber-400 flex items-center gap-1.5 mb-1">
                                    <span>⚡ Severity Scoring Framework</span>
                                  </div>
                                  <p className="text-xs font-mono text-amber-200/90 leading-relaxed bg-amber-950/20 p-2.5 rounded-lg border border-amber-500/30">
                                    {doc.severity_rationale}
                                  </p>
                                </div>

                                <div>
                                  <div className="text-[10px] font-mono font-bold uppercase tracking-wider text-emerald-400 flex items-center gap-1.5 mb-1.5">
                                    <span>🎯 Real-World Tactical Example Scenario</span>
                                  </div>
                                  <div className={`p-3 rounded-xl border border-emerald-500/40 text-xs font-mono space-y-2 ${isDark ? 'bg-[#0A112B]' : 'bg-white'}`}>
                                    <div className={`flex flex-wrap items-center gap-3 text-[11px] font-bold border-b pb-2 ${isDark ? 'text-white border-[#16223A]' : 'text-slate-900 border-slate-200'}`}>
                                      <span className="px-2 py-0.5 rounded bg-emerald-500/20 text-emerald-400 border border-emerald-500/40">
                                        Target: {doc.example.callsign} ({doc.example.hex})
                                      </span>
                                      <span className={isDark ? 'text-[#A6B0D0]' : 'text-slate-500'}>Type: <span className={isDark ? 'text-white' : 'text-slate-900'}>{doc.example.type}</span></span>
                                    </div>
                                    <div className={isDark ? 'text-[#A6B0D0]' : 'text-slate-500'}>
                                      <span className="text-[#3B82F6] font-bold">Location / State: </span>
                                      <span>{doc.example.location}</span>
                                    </div>
                                    <div className={`leading-relaxed pt-1 ${isDark ? 'text-slate-200' : 'text-slate-700'}`}>
                                      <span className="text-emerald-400 font-bold">Scenario Outcome: </span>
                                      <span>{doc.example.scenario}</span>
                                    </div>
                                  </div>
                                </div>
                              </div>
                            );
                          })()}
                        </div>
                      </div>

                      <div className="flex items-center gap-2 self-end sm:self-center">
                        <span className={`text-xs font-mono font-bold uppercase rounded-xl px-3 py-1 border ${sevStyle.badge}`}>
                          {cRule.severity_level}
                        </span>

                        {cRule.editable !== false && <button
                          onClick={() => { setEditingCustomRule(cRule); setIsModalOpen(true); }}
                          className={`px-3 py-1.5 rounded-xl border hover:border-[#3B82F6] text-[#3B82F6] font-mono font-bold text-xs transition-all cursor-pointer ${isDark ? 'bg-[#16223A] border-[#233558]' : 'bg-slate-100 border-slate-300'}`}
                        >
                          ✏️ Edit
                        </button>}

                        {cRule.editable !== false && <button
                          onClick={() => handleDeleteCustomRule(cRule.rule_code)}
                          className="px-3 py-1.5 rounded-xl bg-red-500/10 border border-red-500/40 text-red-400 hover:bg-red-500/20 font-mono font-bold text-xs transition-all cursor-pointer"
                        >
                          🗑️ Delete
                        </button>}
                      </div>
                    </div>

                    {/* Switches */}
                    <fieldset disabled={cRule.editable === false} style={{ border: 0, margin: 0, padding: 0, minWidth: 0 }}>
                    <div className={`grid grid-cols-1 sm:grid-cols-3 gap-4 mb-4 p-3.5 rounded-xl border ${isDark ? 'bg-[#060814] border-[#16223A]' : 'bg-slate-50 border-slate-200'}`}>
                      <div className="flex items-center justify-between">
                        <div className="flex flex-col">
                          <span className={`text-xs font-mono font-bold ${isDark ? 'text-[#EEEEF5]' : 'text-slate-900'}`}>Rule Status</span>
                          <span className={`text-[10px] font-mono mt-0.5 ${isDark ? 'text-[#A6B0D0]' : 'text-slate-500'}`}>
                            {cRule.enabled ? '🟢 Active' : '🔴 Inactive'}
                          </span>
                        </div>
                        <label className="relative inline-flex items-center cursor-pointer">
                          <input
                            type="checkbox"
                            checked={cRule.enabled}
                            onChange={() => handleCustomToggle(cRule.rule_code, 'enabled')}
                            className="sr-only peer"
                          />
                          <div className={`w-10 h-5 rounded-full peer peer-checked:bg-emerald-500 after:content-[''] after:absolute after:top-[2px] after:left-[2px] after:bg-white after:rounded-full after:h-4 after:w-4 after:transition-all peer-checked:after:translate-x-full ${isDark ? 'bg-[#16223A]' : 'bg-slate-300'}`}></div>
                        </label>
                      </div>

                      <div className={`flex items-center justify-between border-t sm:border-t-0 sm:border-l pt-2 sm:pt-0 sm:pl-4 ${isDark ? 'border-[#16223A]' : 'border-slate-200'}`}>
                        <div className="flex flex-col">
                          <span className={`text-xs font-mono font-bold ${isDark ? 'text-[#EEEEF5]' : 'text-slate-900'}`}>Send Email Alert</span>
                          <span className={`text-[10px] font-mono mt-0.5 ${isDark ? 'text-[#A6B0D0]' : 'text-slate-500'}`}>
                            {cRule.send_email ? 'Email ON' : 'Email OFF'}
                          </span>
                        </div>
                        <label className="relative inline-flex items-center cursor-pointer">
                          <input
                            type="checkbox"
                            checked={cRule.send_email}
                            onChange={() => handleCustomToggle(cRule.rule_code, 'send_email')}
                            className="sr-only peer"
                          />
                          <div className={`w-10 h-5 rounded-full peer peer-checked:bg-amber-500 after:content-[''] after:absolute after:top-[2px] after:left-[2px] after:bg-white after:rounded-full after:h-4 after:w-4 after:transition-all peer-checked:after:translate-x-full ${isDark ? 'bg-[#16223A]' : 'bg-slate-300'}`}></div>
                        </label>
                      </div>

                      <div className={`flex items-center justify-between border-t sm:border-t-0 sm:border-l pt-2 sm:pt-0 sm:pl-4 ${isDark ? 'border-[#16223A]' : 'border-slate-200'}`}>
                        <div className="flex flex-col">
                          <span className={`text-xs font-mono font-bold ${isDark ? 'text-[#EEEEF5]' : 'text-slate-900'}`}>In-App Alert</span>
                          <span className={`text-[10px] font-mono mt-0.5 ${isDark ? 'text-[#A6B0D0]' : 'text-slate-500'}`}>
                            {cRule.send_notification ? 'Feed ON' : 'Feed OFF'}
                          </span>
                        </div>
                        <label className="relative inline-flex items-center cursor-pointer">
                          <input
                            type="checkbox"
                            checked={cRule.send_notification}
                            onChange={() => handleCustomToggle(cRule.rule_code, 'send_notification')}
                            className="sr-only peer"
                          />
                          <div className={`w-10 h-5 rounded-full peer peer-checked:bg-blue-500 after:content-[''] after:absolute after:top-[2px] after:left-[2px] after:bg-white after:rounded-full after:h-4 after:w-4 after:transition-all peer-checked:after:translate-x-full ${isDark ? 'bg-[#16223A]' : 'bg-slate-300'}`}></div>
                        </label>
                      </div>
                    </div>
                    </fieldset>

                    {/* Condition Tags */}
                    <div className={`p-3.5 rounded-xl border ${isDark ? 'bg-[#060814] border-[#16223A]' : 'bg-slate-50 border-slate-200'}`}>
                      <div className="text-[10px] font-mono uppercase text-[#3B82F6] font-bold mb-2">
                        Visual Conditions ({Array.isArray(cRule.conditions) ? cRule.conditions.length : 0}) — Evaluates when {cRule.logic_operator || 'AND'} conditions match:
                      </div>
                      <div className="flex flex-wrap gap-2">
                        {(Array.isArray(cRule.conditions) ? cRule.conditions : []).map((cond, idx) => {
                          const FIELD_LABELS = {
                            takeoff_country: '🛫 Take Off Country',
                            origin_country: '🛫 Take Off Country',
                            landing_country: '🛬 Landing Country',
                            dest_country: '🛬 Landing Country',
                            takeoff_airport: '🛫 Take Off Airport',
                            origin_airport: '🛫 Take Off Airport',
                            landing_airport: '🛬 Landing Airport',
                            dest_airport: '🛬 Landing Airport',
                            callsign: '✈️ Callsign',
                            hex: '🔢 Hex',
                            registration: '🏷️ Reg',
                            alt_baro: '🏔️ Altitude',
                            gs: '⚡ Speed',
                            vertical_rate: '📈 Climb Rate',
                            squawk: '📻 Squawk',
                            reg_country: '🚩 Reg Country',
                            operator: '🏢 Operator',
                            distance_to_border: '🛡️ Border Dist',
                            geo_point: '📍 Geo Target'
                          };
                          const fieldDisplay = FIELD_LABELS[cond.field] || cond.field;

                          return (
                            <span key={idx} className={`inline-flex items-center gap-1.5 px-3 py-1.5 rounded-lg border text-xs font-mono ${isDark ? 'bg-[#0A112B] border-[#233558] text-white' : 'bg-white border-slate-300 text-slate-900'}`}>
                              <span className="text-[#3B82F6] font-bold">{fieldDisplay}</span>
                              <span className="text-blue-400 font-black">{cond.operator}</span>
                              <span className="text-amber-300 font-bold">
                                {cond.operator === 'within_radius_km'
                                  ? `${cond.value}km from (${cond.target_lat}, ${cond.target_lon})`
                                  : String(cond.value)}
                              </span>
                            </span>
                          );
                        })}
                      </div>
                    </div>
                  </div>
                );
              })}
            </div>
          )}
        </div>
      )}

      {/* Visual Custom Rule Builder Modal */}
      <CustomRuleModal
        isOpen={isModalOpen}
        onClose={() => setIsModalOpen(false)}
        onSave={handleSaveCustomRuleModal}
        editingRule={editingCustomRule}
      />
    </div>
  );
}
