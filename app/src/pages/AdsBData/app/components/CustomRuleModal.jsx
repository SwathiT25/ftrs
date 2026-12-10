import { useState, useEffect } from 'react';
import { useTheme } from '../context/ThemeContext';

const FIELD_OPTIONS = [
  { value: 'takeoff_country', label: '🛫 Take Off Country (Origin Country)' },
  { value: 'landing_country', label: '🛬 Landing Country (Destination Country)' },
  { value: 'takeoff_airport', label: '🛫 Take Off Airport (Origin ICAO / IATA)' },
  { value: 'landing_airport', label: '🛬 Landing Airport (Destination ICAO / IATA)' },
  { value: 'callsign', label: '✈️ Aircraft Callsign / Flight Number' },
  { value: 'alt_baro', label: '🏔️ Barometric Altitude (ft)' },
  { value: 'gs', label: '⚡ Ground Speed (kts)' },
  { value: 'vertical_rate', label: '📈 Climb / Descent Rate (ft/min)' },
  { value: 'squawk', label: '📻 Transponder Squawk Code' },
  { value: 'category', label: '🗂️ Aircraft Mission Category' },
  { value: 'reg_country', label: '🚩 Registration Country' },
  { value: 'operator', label: '🏢 Operating Airline / Entity' },
  { value: 'hex', label: '🔢 ICAO Hex (24-bit address)' },
  { value: 'registration', label: '🏷️ Tail Number / Registration' },
  { value: 'distance_to_border', label: '🛡️ Distance to Land Border (km)' },
  { value: 'geo_point', label: '📍 Distance to Target Coordinate (Lat, Lon)' }
];

const POPULAR_COUNTRIES = [
  'Pakistan', 'China', 'Iran', 'Afghanistan', 'Russia', 'United Arab Emirates', 'Saudi Arabia',
  'Turkey', 'Bangladesh', 'Myanmar', 'India', 'United States', 'United Kingdom', 'France',
  'Germany', 'Japan', 'Qatar', 'Oman', 'Kuwait', 'Bahrain', 'Iraq', 'Syria', 'Lebanon',
  'Israel', 'Jordan', 'Egypt', 'Yemen', 'Kazakhstan', 'Uzbekistan', 'Turkmenistan',
  'Tajikistan', 'Kyrgyzstan', 'Azerbaijan', 'Armenia', 'Georgia', 'Nepal', 'Sri Lanka',
  'Bhutan', 'Maldives', 'Thailand', 'Vietnam', 'Singapore', 'Malaysia', 'Indonesia',
  'Philippines', 'South Korea', 'North Korea', 'Australia', 'Canada', 'Italy', 'Spain',
  'Greece', 'Poland', 'Ukraine', 'Belarus', 'Switzerland', 'Netherlands', 'Belgium', 'Sweden', 'Norway'
];

const QUICK_COUNTRIES = [
  { label: '🇵🇰 Pakistan', val: 'Pakistan' },
  { label: '🇨🇳 China', val: 'China' },
  { label: '🇮🇷 Iran', val: 'Iran' },
  { label: '🇦🇫 Afghanistan', val: 'Afghanistan' },
  { label: '🇷🇺 Russia', val: 'Russia' },
  { label: '🇦🇪 UAE', val: 'United Arab Emirates' },
  { label: '🇸🇦 Saudi', val: 'Saudi Arabia' },
  { label: '🇹🇷 Turkey', val: 'Turkey' },
  { label: '🇧🇩 Bangladesh', val: 'Bangladesh' },
  { label: '🇲🇲 Myanmar', val: 'Myanmar' },
  { label: '🇮🇳 India', val: 'India' }
];

const STRATEGIC_AIRPORTS = [
  // Pakistan Airbases & Major Hubs
  { code: 'OPIS', label: 'OPIS — Islamabad International / PAF Nur Khan (Pakistan)' },
  { code: 'OPRN', label: 'OPRN — Rawalpindi / PAF Chaklala (Pakistan)' },
  { code: 'OPKC', label: 'OPKC — Karachi Jinnah International (Pakistan)' },
  { code: 'OPLA', label: 'OPLA — Lahore Allama Iqbal International (Pakistan)' },
  { code: 'OPPS', label: 'OPPS — Peshawar Bacha Khan / PAF Base (Pakistan)' },
  { code: 'OPJA', label: 'OPJA — Jacobabad / PAF Shahbaz (Pakistan)' },
  { code: 'OPQS', label: 'OPQS — Quetta / PAF Samungli (Pakistan)' },
  { code: 'OPSS', label: 'OPSS — Sargodha / PAF Base Mushaf (Pakistan)' },
  { code: 'OPMT', label: 'OPMT — Mianwali / PAF Base (Pakistan)' },
  { code: 'OPRK', label: 'OPRK — Rahim Yar Khan / Shaikh Zayed (Pakistan)' },
  { code: 'OPGD', label: 'OPGD — Gwadar International (Pakistan)' },
  { code: 'OPSN', label: 'OPSN — Sehwan Sharif / PAF (Pakistan)' },
  { code: 'OPSR', label: 'OPSR — Sukkur Begum Nusrat Bhutto (Pakistan)' },
  { code: 'OPMR', label: 'OPMR — Mirpur Khas / Sindh (Pakistan)' },
  // China Strategic Airbases & Hubs
  { code: 'ZBAD', label: 'ZBAD — Beijing Daxing International (China)' },
  { code: 'ZBAA', label: 'ZBAA — Beijing Capital International (China)' },
  { code: 'ZSHC', label: 'ZSHC — Hangzhou Xiaoshan (China)' },
  { code: 'ZWKL', label: 'ZWKL — Korla Airport / Airbase (China)' },
  { code: 'ZWSH', label: 'ZWSH — Kashgar Airport / Airbase (China)' },
  { code: 'ZWTN', label: 'ZWTN — Hotan Airport / Airbase (China)' },
  { code: 'ZWWW', label: 'ZWWW — Urumqi Diwopu (China)' },
  { code: 'ZWSS', label: 'ZWSS — Shache / Yarkant (China)' },
  { code: 'ZULS', label: 'ZULS — Lhasa Gonggar / Tibet (China)' },
  { code: 'ZUNZ', label: 'ZUNZ — Nyingchi Mainling / Tibet (China)' },
  { code: 'ZUAR', label: 'ZUAR — Ngari Gunsa / Tibet (China)' },
  { code: 'ZURK', label: 'ZURK — Shigatse Peace / Tibet (China)' },
  { code: 'ZLXY', label: 'ZLXY — Xi\'an Xianyang (China)' },
  { code: 'ZUCK', label: 'ZUCK — Chongqing Jiangbei (China)' },
  { code: 'ZUUU', label: 'ZUUU — Chengdu Shuangliu (China)' },
  { code: 'ZGSZ', label: 'ZGSZ — Shenzhen Bao\'an (China)' },
  { code: 'ZGGG', label: 'ZGGG — Guangzhou Baiyun (China)' },
  { code: 'ZSPD', label: 'ZSPD — Shanghai Pudong (China)' },
  { code: 'ZSSS', label: 'ZSSS — Shanghai Hongqiao (China)' },
  // Afghanistan & Iran
  { code: 'OAKB', label: 'OAKB — Kabul International (Afghanistan)' },
  { code: 'OAKN', label: 'OAKN — Kandahar International (Afghanistan)' },
  { code: 'OAMN', label: 'OAMN — Bagram Airfield (Afghanistan)' },
  { code: 'OIIE', label: 'OIIE — Tehran Imam Khomeini (Iran)' },
  { code: 'OIII', label: 'OIII — Tehran Mehrabad (Iran)' },
  // Middle East
  { code: 'OMDB', label: 'OMDB — Dubai International (UAE)' },
  { code: 'OMAA', label: 'OMAA — Abu Dhabi International (UAE)' },
  { code: 'OMAM', label: 'OMAM — Al Dhafra Airbase (UAE)' },
  { code: 'OERK', label: 'OERK — Riyadh King Khalid (Saudi Arabia)' },
  { code: 'OEJN', label: 'OEJN — Jeddah King Abdulaziz (Saudi Arabia)' },
  { code: 'OTBD', label: 'OTBD — Doha International (Qatar)' },
  { code: 'OTHH', label: 'OTHH — Hamad International (Qatar)' },
  { code: 'OBBI', label: 'OBBI — Bahrain International' },
  { code: 'OKBK', label: 'OKBK — Kuwait International' },
  { code: 'OOMS', label: 'OOMS — Muscat International (Oman)' },
  // Regional Neighbors
  { code: 'VGHS', label: 'VGHS — Dhaka Hazrat Shahjalal (Bangladesh)' },
  { code: 'VGEG', label: 'VGEG — Chittagong Shah Amanat (Bangladesh)' },
  { code: 'VYYY', label: 'VYYY — Yangon International (Myanmar)' },
  { code: 'VYMD', label: 'VYMD — Mandalay International (Myanmar)' },
  { code: 'VNKT', label: 'VNKT — Kathmandu Tribhuvan (Nepal)' },
  { code: 'VCBI', label: 'VCBI — Colombo Bandaranaike (Sri Lanka)' },
  { code: 'VIDP', label: 'VIDP — Delhi Indira Gandhi (India)' },
  { code: 'VABB', label: 'VABB — Mumbai Chhatrapati Shivaji (India)' },
  { code: 'VOBL', label: 'VOBL — Bengaluru Kempegowda (India)' },
  { code: 'VOMM', label: 'VOMM — Chennai International (India)' },
  { code: 'VOHS', label: 'VOHS — Hyderabad Rajiv Gandhi (India)' },
  { code: 'VECC', label: 'VECC — Kolkata Netaji Subhash (India)' }
];

const REGIONAL_AIRPORT_PREFIXES = [
  { code: 'OP', label: 'OP — All Pakistan Airbases & Airports' },
  { code: 'ZB', label: 'ZB — Beijing & North China Region' },
  { code: 'ZW', label: 'ZW — Xinjiang & Western China Region' },
  { code: 'ZU', label: 'ZU — Chengdu & Tibet Autonomous Region' },
  { code: 'ZS', label: 'ZS — Shanghai & East China Region' },
  { code: 'ZG', label: 'ZG — Guangzhou & South China Region' },
  { code: 'ZH', label: 'ZH — Wuhan & Central China Region' },
  { code: 'ZL', label: 'ZL — Lanzhou & Northwest China Region' },
  { code: 'OA', label: 'OA — All Afghanistan Airports' },
  { code: 'OI', label: 'OI — All Iran Airports' },
  { code: 'OM', label: 'OM — All UAE Airports' },
  { code: 'OE', label: 'OE — All Saudi Arabia Airports' },
  { code: 'VA', label: 'VA — India Western Region (Mumbai FIR)' },
  { code: 'VE', label: 'VE — India Eastern Region (Kolkata FIR)' },
  { code: 'VI', label: 'VI — India Northern Region (Delhi FIR)' },
  { code: 'VO', label: 'VO — India Southern Region (Chennai FIR)' }
];

const CATEGORY_OPTIONS = [
  { value: 'military', label: '🪖 Military / Defense' },
  { value: 'commercial', label: '✈️ Commercial / Passenger' },
  { value: 'cargo', label: '📦 Cargo / Logistics Transport' },
  { value: 'government', label: '🏛️ Government / State VIP' },
  { value: 'general', label: '🛩️ General Aviation / Private' },
  { value: 'uav', label: '🛸 UAV / Drone' },
  { value: 'helicopter', label: '🚁 Helicopter / Rotorcraft' },
  { value: 'special_mission', label: '🎯 Special Mission / ISR Reconnaissance' }
];

const SQUAWK_PRESETS = [
  { code: '7700', label: '🚨 7700 — General Emergency' },
  { code: '7600', label: '📻 7600 — Radio Communication Failure' },
  { code: '7500', label: '⚠️ 7500 — Unlawful Interference / Hijacking' },
  { code: '2000', label: '🌐 2000 — Oceanic / Unassigned IFR' },
  { code: '1200', label: '🧭 1200 — Standard VFR (International)' },
  { code: '7000', label: '🇪🇺 7000 — Standard VFR (Europe)' }
];

const CALLSIGN_PRESETS = [
  { code: 'PAF', label: '🇵🇰 PAF — Pakistan Air Force' },
  { code: 'PLAAF', label: '🇨🇳 PLAAF — PLA Air Force' },
  { code: 'BAF', label: '🇧🇩 BAF — Bangladesh Air Force' },
  { code: 'IRAF', label: '🇮🇷 IRAF — Islamic Republic of Iran Air Force' },
  { code: 'RFF', label: '🇷🇺 RFF — Russian Federation Air Force' },
  { code: 'CCA', label: '🇨🇳 CCA — Air China' },
  { code: 'CSN', label: '🇨🇳 CSN — China Southern' },
  { code: 'CES', label: '🇨🇳 CES — China Eastern' },
  { code: 'PIA', label: '🇵🇰 PIA — Pakistan International Airlines' }
];

const getOperatorsForField = (field) => {
  if (['takeoff_country', 'landing_country', 'reg_country'].includes(field)) {
    return [
      { value: 'equals', label: 'Equals (=)' },
      { value: 'in_list', label: 'In Multiple Countries (Allowed List)' },
      { value: 'not_equals', label: 'Not Equals (!=)' }
    ];
  }
  if (['takeoff_airport', 'landing_airport'].includes(field)) {
    return [
      { value: 'equals', label: 'Equals (=)' },
      { value: 'in_list', label: 'In Multiple Airports (Allowed List)' },
      { value: 'starts_with', label: 'Starts With Prefix (e.g. OP for Pakistan)' },
      { value: 'not_equals', label: 'Not Equals (!=)' }
    ];
  }
  if (field === 'category') {
    return [
      { value: 'equals', label: 'Equals (=)' },
      { value: 'not_equals', label: 'Not Equals (!=)' }
    ];
  }
  if (field === 'squawk') {
    return [
      { value: 'equals', label: 'Equals (=)' },
      { value: 'in_list', label: 'In Allowed List' },
      { value: 'not_equals', label: 'Not Equals (!=)' }
    ];
  }
  if (['alt_baro', 'gs', 'vertical_rate', 'distance_to_border'].includes(field)) {
    return [
      { value: '>', label: 'Greater Than (>)' },
      { value: '<', label: 'Less Than (<)' },
      { value: '>=', label: 'Greater or Equal (>=)' },
      { value: '<=', label: 'Less or Equal (<=)' },
      { value: 'equals', label: 'Equals (=)' },
      { value: 'not_equals', label: 'Not Equals (!=)' }
    ];
  }
  if (field === 'geo_point') {
    return [
      { value: 'within_radius_km', label: 'Within Radius (km) of Coordinate' }
    ];
  }
  // Default for text identifiers (callsign, hex, registration, operator)
  return [
    { value: 'starts_with', label: 'Starts With' },
    { value: 'equals', label: 'Equals (=)' },
    { value: 'contains', label: 'Contains Substring' },
    { value: 'in_list', label: 'In Allowed List (comma-separated)' },
    { value: 'not_equals', label: 'Not Equals (!=)' }
  ];
};

export default function CustomRuleModal({ isOpen, onClose, onSave, editingRule = null }) {
  const { isDark } = useTheme();
  const [name, setName] = useState('');
  const [category, setCategory] = useState('Custom Geofence');
  const [description, setDescription] = useState('');
  const [severityLevel, setSeverityLevel] = useState('high');
  const [logicOperator, setLogicOperator] = useState('AND');
  const [enabled, setEnabled] = useState(true);
  const [sendEmail, setSendEmail] = useState(true);
  const [sendNotification, setSendNotification] = useState(true);
  const [conditions, setConditions] = useState([
    { field: 'takeoff_country', operator: 'equals', value: 'China', target_lat: '', target_lon: '' },
    { field: 'landing_country', operator: 'equals', value: 'Pakistan', target_lat: '', target_lon: '' }
  ]);
  const [saving, setSaving] = useState(false);
  const [errorMsg, setErrorMsg] = useState(null);

  useEffect(() => {
    if (editingRule) {
      setName(editingRule.name || '');
      setCategory(editingRule.category || 'Custom Geofence');
      setDescription(editingRule.description || '');
      setSeverityLevel(editingRule.severity_level || 'high');
      setLogicOperator(editingRule.logic_operator || 'AND');
      setEnabled(editingRule.enabled !== false);
      setSendEmail(editingRule.send_email !== false);
      setSendNotification(editingRule.send_notification !== false);
      let parsedConds = editingRule.conditions;
      while (typeof parsedConds === 'string') {
        try {
          parsedConds = JSON.parse(parsedConds);
        } catch (e) {
          break;
        }
      }
      setConditions(Array.isArray(parsedConds) && parsedConds.length > 0 ? parsedConds : [
        { field: 'takeoff_country', operator: 'equals', value: 'China', target_lat: '', target_lon: '' },
        { field: 'landing_country', operator: 'equals', value: 'Pakistan', target_lat: '', target_lon: '' }
      ]);
    } else {
      setName('');
      setCategory('Custom Geofence');
      setDescription('');
      setSeverityLevel('high');
      setLogicOperator('AND');
      setEnabled(false);
      setSendEmail(false);
      setSendNotification(false);
      setConditions([
        { field: 'takeoff_country', operator: 'equals', value: 'China', target_lat: '', target_lon: '' },
        { field: 'landing_country', operator: 'equals', value: 'Pakistan', target_lat: '', target_lon: '' }
      ]);
    }
    setErrorMsg(null);
  }, [editingRule, isOpen]);

  if (!isOpen) return null;

  const handleAddCondition = () => {
    setConditions(prev => [
      ...prev,
      { field: 'landing_country', operator: 'equals', value: 'Pakistan', target_lat: '', target_lon: '' }
    ]);
  };

  const handleRemoveCondition = (index) => {
    if (conditions.length <= 1) {
      alert('A rule must have at least 1 condition row.');
      return;
    }
    setConditions(prev => prev.filter((_, idx) => idx !== index));
  };

  const handleConditionChange = (index, key, val) => {
    setConditions(prev => prev.map((c, idx) => {
      if (idx === index) {
        const updated = { ...c, [key]: val };
        if (key === 'field') {
          const allowedOps = getOperatorsForField(val).map(o => o.value);
          if (!allowedOps.includes(updated.operator)) {
            updated.operator = allowedOps[0];
          }
          // Reset default value appropriately
          if (['takeoff_country', 'landing_country', 'reg_country'].includes(val)) {
            updated.value = val === 'takeoff_country' ? 'China' : 'Pakistan';
          } else if (['takeoff_airport', 'landing_airport'].includes(val)) {
            updated.value = 'OPIS';
          } else if (val === 'category') {
            updated.value = 'military';
          } else if (val === 'squawk') {
            updated.value = '7700';
          } else if (val === 'callsign') {
            updated.value = 'PAF';
          } else if (val === 'alt_baro') {
            updated.value = '25000';
          } else if (val === 'gs') {
            updated.value = '400';
          } else if (val === 'vertical_rate') {
            updated.value = '2000';
          } else if (val === 'distance_to_border') {
            updated.value = '50';
          } else {
            updated.value = '';
          }
        }
        return updated;
      }
      return c;
    }));
  };

  const handleSubmit = async (e) => {
    e.preventDefault();
    if (!name.trim()) {
      setErrorMsg('Please enter a rule name.');
      return;
    }
    if (conditions.length === 0) {
      setErrorMsg('Please add at least one condition row.');
      return;
    }

    // Identity values (hex / callsign / registration / airports) are matched case-insensitively and trimmed
    const IDENTITY = ['hex', 'callsign', 'registration', 'takeoff_airport', 'landing_airport'];
    const COUNTRY_FIELDS = ['takeoff_country', 'landing_country', 'reg_country'];
    const cleaned = [];
    for (const c of conditions) {
      if (c.value == null || typeof c.value !== 'string') { cleaned.push(c); continue; }
      if (IDENTITY.includes(c.field)) {
        const tokens = (c.operator === 'in_list' ? c.value.split(',') : [c.value]).map((t) => t.trim().toUpperCase()).filter(Boolean);
        if (c.field === 'hex' && ['equals', 'not_equals', 'in_list'].includes(c.operator)) {
          const bad = tokens.find((t) => !/^[0-9A-F]{6}$/.test(t));
          if (bad) {
            setErrorMsg(`"${bad}" is not a valid ICAO hex (6 hexadecimal digits, for example 7A385C).`);
            return;
          }
        }
        cleaned.push({ ...c, value: c.operator === 'in_list' ? tokens.join(', ') : (tokens[0] || '') });
      } else if (COUNTRY_FIELDS.includes(c.field)) {
        const tokens = (c.operator === 'in_list' ? c.value.split(',') : [c.value]).map((t) => t.trim()).filter(Boolean);
        cleaned.push({ ...c, value: c.operator === 'in_list' ? tokens.join(', ') : (tokens[0] || '') });
      } else {
        cleaned.push(c);
      }
    }

    setSaving(true);
    setErrorMsg(null);
    try {
      const payload = {
        rule_code: editingRule ? editingRule.rule_code : undefined,
        name: name.trim(),
        category,
        description: description.trim(),
        severity_level: severityLevel,
        logic_operator: logicOperator,
        enabled,
        send_email: sendEmail,
        send_notification: sendNotification,
        conditions: cleaned
      };

      await onSave(payload);
      onClose();
    } catch (err) {
      console.error('Custom rule save error:', err);
      setErrorMsg(err.message || 'Failed to save custom rule.');
    } finally {
      setSaving(false);
    }
  };

  const renderConditionValueInput = (cond, idx) => {
    // 1. Coordinates Radius
    if (cond.operator === 'within_radius_km') {
      return (
        <div className="grid grid-cols-3 gap-1">
          <input
            type="number"
            step="0.0001"
            placeholder="Lat°"
            value={cond.target_lat || ''}
            onChange={e => handleConditionChange(idx, 'target_lat', e.target.value)}
            className={`border rounded-lg px-2 py-1 text-[10px] focus:outline-none ${isDark ? 'bg-[#0A112B] border-[#16223A] text-white' : 'bg-white border-slate-300 text-slate-900'}`}
          />
          <input
            type="number"
            step="0.0001"
            placeholder="Lon°"
            value={cond.target_lon || ''}
            onChange={e => handleConditionChange(idx, 'target_lon', e.target.value)}
            className={`border rounded-lg px-2 py-1 text-[10px] focus:outline-none ${isDark ? 'bg-[#0A112B] border-[#16223A] text-white' : 'bg-white border-slate-300 text-slate-900'}`}
          />
          <input
            type="number"
            placeholder="Radius km"
            value={cond.value || ''}
            onChange={e => handleConditionChange(idx, 'value', e.target.value)}
            className={`border rounded-lg px-2 py-1 text-[10px] focus:outline-none ${isDark ? 'bg-[#0A112B] border-[#16223A] text-white' : 'bg-white border-slate-300 text-slate-900'}`}
          />
        </div>
      );
    }

    // 2. Is Null check
    if (cond.operator === 'is_null') {
      return (
        <div className={`text-[10px] font-italic py-1.5 px-2 rounded-lg border text-slate-500 ${isDark ? 'bg-[#0A112B] border-[#16223A]' : 'bg-white border-slate-200'}`}>
          (Checks if sensor data is missing / undetected)
        </div>
      );
    }

    // 3. Country Fields (Take Off, Landing, Registration)
    if (['takeoff_country', 'landing_country', 'reg_country'].includes(cond.field)) {
      if (['equals', 'not_equals'].includes(cond.operator)) {
        return (
          <select
            value={cond.value || 'Pakistan'}
            onChange={e => handleConditionChange(idx, 'value', e.target.value)}
            className={`w-full border rounded-lg px-2.5 py-1.5 text-[11px] focus:outline-none focus:border-[#3B82F6] cursor-pointer font-bold ${isDark ? 'bg-[#0A112B] border-[#16223A] text-emerald-400' : 'bg-white border-slate-300 text-emerald-700'}`}
          >
            {POPULAR_COUNTRIES.map(c => (
              <option key={c} value={c}>{c}</option>
            ))}
          </select>
        );
      }
      // in_list: multiple countries
      return (
        <div className="space-y-1">
          <input
            type="text"
            placeholder="e.g. Pakistan, China, Iran (or click chips below)"
            value={cond.value || ''}
            onChange={e => handleConditionChange(idx, 'value', e.target.value)}
            className={`w-full border rounded-lg px-2.5 py-1.5 text-[11px] focus:outline-none focus:border-[#3B82F6] ${isDark ? 'bg-[#0A112B] border-[#16223A] text-white' : 'bg-white border-slate-300 text-slate-900'}`}
          />
          <div className="flex items-center gap-1">
            <span className="text-[9px] text-[#A6B0D0]">+ Add Country:</span>
            <select
              value=""
              onChange={e => {
                if (!e.target.value) return;
                const cur = (cond.value || '').split(',').map(s => s.trim()).filter(Boolean);
                if (!cur.includes(e.target.value)) {
                  handleConditionChange(idx, 'value', [...cur, e.target.value].join(', '));
                }
              }}
              className={`border rounded px-1.5 py-0.5 text-[9.5px] cursor-pointer ${isDark ? 'bg-[#16223A] border-[#233558] text-[#A6B0D0]' : 'bg-slate-100 border-slate-300 text-slate-700'}`}
            >
              <option value="">Select country to append...</option>
              {POPULAR_COUNTRIES.map(c => (
                <option key={c} value={c}>{c}</option>
              ))}
            </select>
          </div>
        </div>
      );
    }

    // 4. Airport Fields (Take Off, Landing)
    if (['takeoff_airport', 'landing_airport'].includes(cond.field)) {
      if (['equals', 'not_equals'].includes(cond.operator)) {
        const isKnownAirport = STRATEGIC_AIRPORTS.some(a => a.code === (cond.value || '').toUpperCase());
        const selectValue = isKnownAirport ? (cond.value || '').toUpperCase() : '__CUSTOM__';
        return (
          <div className="space-y-1">
            <select
              value={selectValue}
              onChange={e => {
                if (e.target.value === '__CUSTOM__') {
                  handleConditionChange(idx, 'value', '');
                } else {
                  handleConditionChange(idx, 'value', e.target.value);
                }
              }}
              className={`w-full border rounded-lg px-2.5 py-1.5 text-[11px] focus:outline-none focus:border-[#3B82F6] cursor-pointer font-bold ${isDark ? 'bg-[#0A112B] border-[#16223A] text-cyan-400' : 'bg-white border-slate-300 text-cyan-700'}`}
            >
              <optgroup label="Strategic Airbases & Regional Hubs">
                {STRATEGIC_AIRPORTS.map(a => (
                  <option key={a.code} value={a.code}>{a.label}</option>
                ))}
              </optgroup>
              <option value="__CUSTOM__">✏️ Custom Airport Code (type ICAO / IATA)...</option>
            </select>
            {selectValue === '__CUSTOM__' && (
              <input
                type="text"
                placeholder="Enter ICAO / IATA (e.g. OPIS, ZBAD, KJFK)..."
                value={cond.value || ''}
                onChange={e => handleConditionChange(idx, 'value', e.target.value.toUpperCase())}
                className={`w-full border rounded-lg px-2.5 py-1 text-[10.5px] font-mono uppercase focus:outline-none focus:border-[#3B82F6] ${isDark ? 'bg-[#0A112B] border-[#16223A] text-white' : 'bg-white border-slate-300 text-slate-900'}`}
              />
            )}
          </div>
        );
      }
      if (cond.operator === 'starts_with') {
        const isKnownPrefix = REGIONAL_AIRPORT_PREFIXES.some(p => p.code === (cond.value || '').toUpperCase());
        const prefixSelectValue = isKnownPrefix ? (cond.value || '').toUpperCase() : '__CUSTOM__';
        return (
          <div className="space-y-1">
            <select
              value={prefixSelectValue}
              onChange={e => {
                if (e.target.value === '__CUSTOM__') {
                  handleConditionChange(idx, 'value', '');
                } else {
                  handleConditionChange(idx, 'value', e.target.value);
                }
              }}
              className={`w-full border rounded-lg px-2.5 py-1.5 text-[11px] focus:outline-none focus:border-[#3B82F6] cursor-pointer font-bold ${isDark ? 'bg-[#0A112B] border-[#16223A] text-amber-400' : 'bg-white border-slate-300 text-amber-700'}`}
            >
              <optgroup label="Regional Airbase Prefixes">
                {REGIONAL_AIRPORT_PREFIXES.map(p => (
                  <option key={p.code} value={p.code}>{p.label}</option>
                ))}
              </optgroup>
              <option value="__CUSTOM__">✏️ Custom Regional Prefix...</option>
            </select>
            {prefixSelectValue === '__CUSTOM__' && (
              <input
                type="text"
                placeholder="e.g. OP (Pakistan), ZB (Beijing)..."
                value={cond.value || ''}
                onChange={e => handleConditionChange(idx, 'value', e.target.value.toUpperCase())}
                className={`w-full border rounded-lg px-2.5 py-1 text-[10.5px] font-mono uppercase focus:outline-none focus:border-[#3B82F6] ${isDark ? 'bg-[#0A112B] border-[#16223A] text-white' : 'bg-white border-slate-300 text-slate-900'}`}
              />
            )}
          </div>
        );
      }
      // in_list: multiple airports
      return (
        <div className="space-y-1">
          <input
            type="text"
            placeholder="e.g. OPIS, OPRN, OPKC (or click chips below)"
            value={cond.value || ''}
            onChange={e => handleConditionChange(idx, 'value', e.target.value.toUpperCase())}
            className={`w-full border rounded-lg px-2.5 py-1.5 text-[11px] font-mono uppercase focus:outline-none focus:border-[#3B82F6] ${isDark ? 'bg-[#0A112B] border-[#16223A] text-white' : 'bg-white border-slate-300 text-slate-900'}`}
          />
          <div className="flex items-center gap-1">
            <span className="text-[9px] text-[#A6B0D0]">+ Add Airbase:</span>
            <select
              value=""
              onChange={e => {
                if (!e.target.value) return;
                const cur = (cond.value || '').split(',').map(s => s.trim().toUpperCase()).filter(Boolean);
                if (!cur.includes(e.target.value)) {
                  handleConditionChange(idx, 'value', [...cur, e.target.value].join(', '));
                }
              }}
              className={`border rounded px-1.5 py-0.5 text-[9.5px] cursor-pointer ${isDark ? 'bg-[#16223A] border-[#233558] text-[#A6B0D0]' : 'bg-slate-100 border-slate-300 text-slate-700'}`}
            >
              <option value="">Select airbase to append...</option>
              {STRATEGIC_AIRPORTS.map(a => (
                <option key={a.code} value={a.code}>{a.label}</option>
              ))}
            </select>
          </div>
        </div>
      );
    }

    // 5. Aircraft Category
    if (cond.field === 'category') {
      return (
        <select
          value={cond.value || 'military'}
          onChange={e => handleConditionChange(idx, 'value', e.target.value)}
          className={`w-full border rounded-lg px-2.5 py-1.5 text-[11px] focus:outline-none focus:border-[#3B82F6] cursor-pointer font-bold ${isDark ? 'bg-[#0A112B] border-[#16223A] text-indigo-400' : 'bg-white border-slate-300 text-indigo-700'}`}
        >
          {CATEGORY_OPTIONS.map(c => (
            <option key={c.value} value={c.value}>{c.label}</option>
          ))}
        </select>
      );
    }

    // 6. Transponder Squawk
    if (cond.field === 'squawk') {
      const isPreset = SQUAWK_PRESETS.some(s => s.code === (cond.value || ''));
      const squawkSelectValue = isPreset ? cond.value : (cond.value ? '__CUSTOM__' : '7700');
      return (
        <div className="space-y-1">
          <select
            value={squawkSelectValue}
            onChange={e => {
              if (e.target.value === '__CUSTOM__') {
                handleConditionChange(idx, 'value', '');
              } else {
                handleConditionChange(idx, 'value', e.target.value);
              }
            }}
            className={`w-full border rounded-lg px-2.5 py-1.5 text-[11px] focus:outline-none focus:border-[#3B82F6] cursor-pointer font-bold ${isDark ? 'bg-[#0A112B] border-[#16223A] text-red-400' : 'bg-white border-slate-300 text-red-700'}`}
          >
            <optgroup label="Tactical & Emergency Squawks">
              {SQUAWK_PRESETS.map(s => (
                <option key={s.code} value={s.code}>{s.label}</option>
              ))}
            </optgroup>
            <option value="__CUSTOM__">✏️ Custom Squawk Code...</option>
          </select>
          {squawkSelectValue === '__CUSTOM__' && (
            <input
              type="text"
              placeholder="e.g. 7700, 2000, 1200..."
              value={cond.value || ''}
              onChange={e => handleConditionChange(idx, 'value', e.target.value)}
              className={`w-full border rounded-lg px-2.5 py-1 text-[10.5px] font-mono focus:outline-none focus:border-[#3B82F6] ${isDark ? 'bg-[#0A112B] border-[#16223A] text-white' : 'bg-white border-slate-300 text-slate-900'}`}
            />
          )}
        </div>
      );
    }

    // 7. Callsign (Preset support for starts_with)
    if (cond.field === 'callsign' && cond.operator === 'starts_with') {
      const isPreset = CALLSIGN_PRESETS.some(p => p.code === (cond.value || '').toUpperCase());
      const csSelectValue = isPreset ? (cond.value || '').toUpperCase() : '__CUSTOM__';
      return (
        <div className="space-y-1">
          <select
            value={csSelectValue}
            onChange={e => {
              if (e.target.value === '__CUSTOM__') {
                handleConditionChange(idx, 'value', '');
              } else {
                handleConditionChange(idx, 'value', e.target.value);
              }
            }}
            className={`w-full border rounded-lg px-2.5 py-1.5 text-[11px] focus:outline-none focus:border-[#3B82F6] cursor-pointer font-bold ${isDark ? 'bg-[#0A112B] border-[#16223A] text-sky-400' : 'bg-white border-slate-300 text-sky-700'}`}
          >
            <optgroup label="Strategic Air Force & Airline Callsigns">
              {CALLSIGN_PRESETS.map(p => (
                <option key={p.code} value={p.code}>{p.label}</option>
              ))}
            </optgroup>
            <option value="__CUSTOM__">✏️ Custom Callsign Prefix...</option>
          </select>
          {csSelectValue === '__CUSTOM__' && (
            <input
              type="text"
              placeholder="e.g. PAF, PLAAF, BAF..."
              value={cond.value || ''}
              onChange={e => handleConditionChange(idx, 'value', e.target.value.toUpperCase())}
              className={`w-full border rounded-lg px-2.5 py-1 text-[10.5px] font-mono uppercase focus:outline-none focus:border-[#3B82F6] ${isDark ? 'bg-[#0A112B] border-[#16223A] text-white' : 'bg-white border-slate-300 text-slate-900'}`}
            />
          )}
        </div>
      );
    }

    // 8. Kinematics (Numbers)
    if (['alt_baro', 'gs', 'vertical_rate', 'distance_to_border'].includes(cond.field)) {
      const unitMap = { alt_baro: 'ft', gs: 'kts', vertical_rate: 'ft/min', distance_to_border: 'km' };
      return (
        <div className="relative">
          <input
            type="number"
            placeholder={`Value in ${unitMap[cond.field] || ''}`}
            value={cond.value || ''}
            onChange={e => handleConditionChange(idx, 'value', e.target.value)}
            className={`w-full border rounded-lg px-2.5 py-1.5 text-[11px] font-mono focus:outline-none focus:border-[#3B82F6] ${isDark ? 'bg-[#0A112B] border-[#16223A] text-white' : 'bg-white border-slate-300 text-slate-900'}`}
          />
          <span className="absolute right-2.5 top-1.5 text-[10px] font-mono text-[#A6B0D0] pointer-events-none">
            {unitMap[cond.field]}
          </span>
        </div>
      );
    }

    // 9. Standard Text Input for other fields (e.g. Hex, Registration, Operator)
    return (
      <input
        type="text"
        placeholder="Enter target value..."
        value={cond.value || ''}
        onChange={e => handleConditionChange(idx, 'value', e.target.value)}
        className={`border rounded-lg px-2.5 py-1.5 text-[11px] focus:outline-none focus:border-[#3B82F6] ${isDark ? 'bg-[#0A112B] border-[#16223A] text-white' : 'bg-white border-slate-300 text-slate-900'}`}
      />
    );
  };

  return (
    <div className="fixed inset-0 z-50 flex items-center justify-center bg-black/80 backdrop-blur-sm p-4 font-sans animate-fadeIn">
      <div className={`border border-[#3B82F6]/40 rounded-2xl w-full max-w-2xl max-h-[90vh] overflow-y-auto p-6 shadow-2xl scrollbar-thin ${isDark ? 'bg-[#0A112B] text-[#EEEEF5]' : 'bg-white text-slate-900'}`}>
        {/* Header */}
        <div className={`flex items-center justify-between border-b pb-4 mb-4 ${isDark ? 'border-[#16223A]' : 'border-slate-200'}`}>
          <div className="flex items-center gap-3">
            <span className={`p-2 rounded-xl border border-[#3B82F6]/40 text-[#3B82F6] text-lg ${isDark ? 'bg-[#060814]' : 'bg-slate-50'}`}>
              ✨
            </span>
            <div>
              <h2 className={`text-lg font-black font-display uppercase tracking-tight ${isDark ? 'text-white' : 'text-slate-900'}`}>
                {editingRule ? `Edit Custom Rule ${editingRule.rule_code}` : 'Create Custom Anomaly Rule'}
              </h2>
              <p className={`text-xs font-mono mt-0.5 ${isDark ? 'text-[#A6B0D0]' : 'text-slate-500'}`}>
                Zero-code condition builder with coordinate-aware origin, destination, and airbase detection.
              </p>
            </div>
          </div>
          <button
            onClick={onClose}
            className={`font-mono font-bold text-lg p-1 ${isDark ? 'text-[#A6B0D0] hover:text-white' : 'text-slate-500 hover:text-slate-900'}`}
          >
            ✕
          </button>
        </div>

        {errorMsg && (
          <div className="mb-4 p-3 rounded-xl bg-red-500/20 border border-red-500/40 text-red-400 font-mono text-xs">
            {errorMsg}
          </div>
        )}

        <form onSubmit={handleSubmit} className="space-y-4">
          {/* Rule Name & Category */}
          <div className="grid grid-cols-1 sm:grid-cols-2 gap-4">
            <div>
              <label className="block text-xs font-mono font-bold text-[#A6B0D0] mb-1">
                RULE NAME *
              </label>
              <input
                type="text"
                required
                placeholder="e.g. China-Pak Transport Corridor Monitor"
                value={name}
                onChange={e => setName(e.target.value)}
                className={`w-full border rounded-xl px-3 py-2 text-xs focus:outline-none focus:border-[#3B82F6] ${isDark ? 'bg-[#060814] border-[#16223A] text-white' : 'bg-white border-slate-300 text-slate-900'}`}
              />
            </div>

            <div>
              <label className="block text-xs font-mono font-bold text-[#A6B0D0] mb-1">
                CATEGORY
              </label>
              <select
                value={category}
                onChange={e => setCategory(e.target.value)}
                className={`w-full border rounded-xl px-3 py-2 text-xs focus:outline-none focus:border-[#3B82F6] cursor-pointer ${isDark ? 'bg-[#060814] border-[#16223A] text-white' : 'bg-white border-slate-300 text-slate-900'}`}
              >
                <option value="Custom Geofence">Custom Geofence</option>
                <option value="Tactical Target">Tactical Target</option>
                <option value="Custom Kinematics">Custom Kinematics</option>
                <option value="Custom Telemetry">Custom Telemetry</option>
                <option value="Airspace Breach">Airspace Breach</option>
              </select>
            </div>
          </div>

          {/* Description */}
          <div>
            <label className="block text-xs font-mono font-bold text-[#A6B0D0] mb-1">
              DESCRIPTION
            </label>
            <input
              type="text"
              placeholder="e.g. Triggers when aircraft takes off from China and lands at any Pakistani airbase."
              value={description}
              onChange={e => setDescription(e.target.value)}
              className={`w-full border rounded-xl px-3 py-2 text-xs focus:outline-none focus:border-[#3B82F6] ${isDark ? 'bg-[#060814] border-[#16223A] text-white' : 'bg-white border-slate-300 text-slate-900'}`}
            />
          </div>

          {/* Severity & Logic Mode */}
          <div className="grid grid-cols-1 sm:grid-cols-2 gap-4">
            <div>
              <label className="block text-xs font-mono font-bold text-[#A6B0D0] mb-1">
                SEVERITY LEVEL
              </label>
              <div className="grid grid-cols-4 gap-1.5">
                {['low', 'medium', 'high', 'critical'].map(lvl => (
                  <button
                    key={lvl}
                    type="button"
                    onClick={() => setSeverityLevel(lvl)}
                    className={`py-1.5 rounded-lg text-[10px] font-mono font-bold uppercase transition-all cursor-pointer border ${
                      severityLevel === lvl
                        ? (lvl === 'critical' ? 'bg-red-500/30 border-red-500 text-red-400' :
                           lvl === 'high' ? 'bg-amber-500/30 border-amber-500 text-amber-400' :
                           lvl === 'medium' ? 'bg-blue-500/30 border-blue-500 text-blue-400' :
                           'bg-emerald-500/30 border-emerald-500 text-emerald-400')
                        : (isDark ? 'bg-[#060814] border-[#16223A] text-[#A6B0D0]' : 'bg-slate-100 border-slate-200 text-slate-600')
                    }`}
                  >
                    {lvl}
                  </button>
                ))}
              </div>
            </div>

            <div>
              <label className="block text-xs font-mono font-bold text-[#A6B0D0] mb-1">
                CONDITIONS LOGIC MODE
              </label>
              <div className="flex items-center gap-4 py-1.5">
                <label className="flex items-center gap-2 cursor-pointer text-xs font-mono">
                  <input
                    type="radio"
                    name="logicOperator"
                    value="AND"
                    checked={logicOperator === 'AND'}
                    onChange={() => setLogicOperator('AND')}
                    className="accent-[#3B82F6]"
                  />
                  <span>Match ALL (AND)</span>
                </label>
                <label className="flex items-center gap-2 cursor-pointer text-xs font-mono">
                  <input
                    type="radio"
                    name="logicOperator"
                    value="OR"
                    checked={logicOperator === 'OR'}
                    onChange={() => setLogicOperator('OR')}
                    className="accent-[#3B82F6]"
                  />
                  <span>Match ANY (OR)</span>
                </label>
              </div>
            </div>
          </div>

          {/* Action Flags */}
          <div className="grid grid-cols-3 gap-3 p-3 rounded-xl border border-dashed border-[#16223A] bg-[#060814]/40">
            <label className="flex items-center gap-2 text-xs font-mono cursor-pointer">
              <input
                type="checkbox"
                checked={enabled}
                onChange={e => setEnabled(e.target.checked)}
                className="accent-[#3B82F6]"
              />
              <span>Enabled</span>
            </label>

            <label className="flex items-center gap-2 text-xs font-mono cursor-pointer">
              <input
                type="checkbox"
                checked={sendNotification}
                onChange={e => setSendNotification(e.target.checked)}
                className="accent-[#3B82F6]"
              />
              <span>In-App Alert</span>
            </label>

            <label className="flex items-center gap-2 text-xs font-mono cursor-pointer">
              <input
                type="checkbox"
                checked={sendEmail}
                onChange={e => setSendEmail(e.target.checked)}
                className="accent-[#3B82F6]"
              />
              <span>Email Dispatch</span>
            </label>
          </div>

          {/* Conditions Rows Header */}
          <div className="flex items-center justify-between pt-2">
            <div>
              <h3 className="text-xs font-mono font-bold text-white tracking-wide">
                VISUAL CONDITIONS ({conditions.length})
              </h3>
              <p className="text-[10px] font-mono text-[#A6B0D0]">
                All routes support automatic coordinates reverse-lookup if departure/arrival ICAO is unassigned.
              </p>
            </div>
            <button
              type="button"
              onClick={handleAddCondition}
              className="px-2.5 py-1 rounded-lg bg-[#3B82F6]/20 border border-[#3B82F6]/40 text-[#3B82F6] hover:bg-[#3B82F6] hover:text-black font-mono font-bold text-xs transition-all cursor-pointer"
            >
              + Add Condition Row
            </button>
          </div>

          {/* Condition Rows List */}
          <div className="space-y-3">
            {conditions.map((cond, idx) => {
              const allowedOps = getOperatorsForField(cond.field);
              return (
                <div key={idx} className={`p-3 rounded-xl border space-y-2 ${isDark ? 'bg-[#060814] border-[#16223A]' : 'bg-slate-50 border-slate-200'}`}>
                  <div className="flex items-center justify-between">
                    <span className="text-[10px] font-mono text-[#3B82F6] font-bold">
                      Condition #{idx + 1}
                    </span>
                    {conditions.length > 1 && (
                      <button
                        type="button"
                        onClick={() => handleRemoveCondition(idx)}
                        className="text-red-400 hover:text-red-300 font-mono text-[11px] p-0.5 cursor-pointer"
                      >
                        ✕ Remove
                      </button>
                    )}
                  </div>

                  <div className="grid grid-cols-1 sm:grid-cols-3 gap-2 items-start">
                    {/* Select Field */}
                    <select
                      value={cond.field}
                      onChange={e => handleConditionChange(idx, 'field', e.target.value)}
                      className={`border rounded-lg px-2.5 py-1.5 text-[11px] focus:outline-none focus:border-[#3B82F6] cursor-pointer font-bold ${isDark ? 'bg-[#0A112B] border-[#16223A] text-white' : 'bg-white border-slate-300 text-slate-900'}`}
                    >
                      {FIELD_OPTIONS.map(f => (
                        <option key={f.value} value={f.value}>{f.label}</option>
                      ))}
                    </select>

                    {/* Select Operator (Contextual to field) */}
                    <select
                      value={cond.operator}
                      onChange={e => handleConditionChange(idx, 'operator', e.target.value)}
                      className={`border rounded-lg px-2.5 py-1.5 text-blue-400 font-bold text-[11px] focus:outline-none focus:border-[#3B82F6] cursor-pointer ${isDark ? 'bg-[#0A112B] border-[#16223A]' : 'bg-white border-slate-300'}`}
                    >
                      {allowedOps.map(o => (
                        <option key={o.value} value={o.value}>{o.label}</option>
                      ))}
                    </select>

                    {/* Enter Value / Spatial Controls (Contextual) */}
                    <div>
                      {renderConditionValueInput(cond, idx)}
                    </div>
                  </div>

                  {/* Quick Selection Helper Chips for Countries */}
                  {['takeoff_country', 'landing_country', 'reg_country'].includes(cond.field) && (
                    <div className="flex flex-wrap items-center gap-1.5 pt-1">
                      <span className="text-[9.5px] font-mono text-[#A6B0D0]">Quick Select Country:</span>
                      {QUICK_COUNTRIES.map(c => (
                        <button
                          key={c.val}
                          type="button"
                          onClick={() => {
                            if (cond.operator === 'in_list') {
                              const curList = (cond.value || '').split(',').map(s => s.trim()).filter(Boolean);
                              if (!curList.includes(c.val)) {
                                handleConditionChange(idx, 'value', [...curList, c.val].join(', '));
                              }
                            } else {
                              handleConditionChange(idx, 'value', c.val);
                            }
                          }}
                          className={`px-1.5 py-0.5 rounded text-[9.5px] font-mono transition-colors cursor-pointer border ${
                            (cond.value || '').includes(c.val)
                              ? 'bg-[#3B82F6]/30 border-[#3B82F6] text-white font-bold'
                              : (isDark ? 'bg-[#0A112B] border-[#16223A] text-[#A6B0D0] hover:text-white' : 'bg-white border-slate-200 text-slate-600 hover:text-slate-900')
                          }`}
                        >
                          {c.label}
                        </button>
                      ))}
                    </div>
                  )}

                  {/* Quick Selection Helper Chips for Airports */}
                  {['takeoff_airport', 'landing_airport'].includes(cond.field) && (
                    <div className="flex flex-wrap items-center gap-1.5 pt-1">
                      <span className="text-[9.5px] font-mono text-[#A6B0D0]">Strategic Airbases:</span>
                      {STRATEGIC_AIRPORTS.slice(0, 14).map(a => (
                        <button
                          key={a.code}
                          type="button"
                          onClick={() => {
                            if (cond.operator === 'in_list') {
                              const curList = (cond.value || '').split(',').map(s => s.trim().toUpperCase()).filter(Boolean);
                              if (!curList.includes(a.code)) {
                                handleConditionChange(idx, 'value', [...curList, a.code].join(', '));
                              }
                            } else {
                              handleConditionChange(idx, 'value', a.code);
                            }
                          }}
                          className={`px-1.5 py-0.5 rounded text-[9.5px] font-mono transition-colors cursor-pointer border ${
                            (cond.value || '').toUpperCase().includes(a.code)
                              ? 'bg-[#3B82F6]/30 border-[#3B82F6] text-white font-bold'
                              : (isDark ? 'bg-[#0A112B] border-[#16223A] text-[#A6B0D0] hover:text-white' : 'bg-white border-slate-200 text-slate-600 hover:text-slate-900')
                          }`}
                          title={a.label}
                        >
                          {a.code}
                        </button>
                      ))}
                    </div>
                  )}
                </div>
              );
            })}
          </div>

          {/* Form Actions */}
          <div className={`flex items-center justify-end gap-3 pt-4 border-t ${isDark ? 'border-[#16223A]' : 'border-slate-200'}`}>
            <button
              type="button"
              onClick={onClose}
              className={`px-4 py-2 rounded-xl font-bold transition-all cursor-pointer ${isDark ? 'bg-[#16223A] text-[#A6B0D0] hover:text-white' : 'bg-slate-100 text-slate-500 hover:text-slate-900'}`}
            >
              Cancel
            </button>
            <button
              type="submit"
              disabled={saving}
              className="px-6 py-2 rounded-xl bg-[#3B82F6] text-black font-bold hover:bg-[#3B82F6]/80 transition-all cursor-pointer disabled:opacity-50"
            >
              {saving ? 'Saving Rule...' : editingRule ? 'Update Rule' : 'Create Rule'}
            </button>
          </div>
        </form>
      </div>
    </div>
  );
}
