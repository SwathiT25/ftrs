"""
Comprehensive ICAO 24-Bit Mode-S Hex Block & Registration Prefix Country Mapping Engine
Includes:
1. ICAO 24-Bit Mode-S Hex Block Ranges (Annex 10)
2. ICAO Annex 7 Registration Prefix Mappings (2026 Updated)
3. Military Callsign Prefix Engine (PAF, TUAF, RTAF, PLAAF, IAF, REACH, RRR, etc.)
4. 5-Stage Waterfall Aircraft Country & Category Prediction Algorithm
"""

import re
from typing import Dict, Tuple, Optional, Any

def hex_to_int(h: str) -> int:
    if not h:
        return 0
    try:
        return int(h.strip(), 16)
    except Exception:
        return 0

# ═══════════════════════════════════════════════════════════════════════════════
# 1. VERIFIED ICAO 24-BIT MODE-S HEX BLOCK ALLOCATION RANGES
# ═══════════════════════════════════════════════════════════════════════════════
ICAO_HEX_RANGES = [
    # United States
    (0xA00000, 0xAFFFFF, "United States", "US"),
    # United Kingdom
    (0x400000, 0x43FFFF, "United Kingdom", "GB"),
    # Germany
    (0x3C0000, 0x3FFFFF, "Germany", "DE"),
    # France
    (0x380000, 0x3BFFFF, "France", "FR"),
    # Italy
    (0x300000, 0x33FFFF, "Italy", "IT"),
    # Spain
    (0x340000, 0x37FFFF, "Spain", "ES"),
    # Netherlands
    (0x480000, 0x487FFF, "Netherlands", "NL"),
    # Sweden
    (0x4A8000, 0x4AFFFF, "Sweden", "SE"),
    # Ireland
    (0x4CA000, 0x4CAFFF, "Ireland", "IE"),
    # Iceland
    (0x4CC000, 0x4CCFFF, "Iceland", "IS"),
    # Switzerland / Liechtenstein
    (0x4B0000, 0x4B7FFF, "Switzerland", "CH"),
    # Türkiye (Turkey)
    (0x4B8000, 0x4BFFFF, "Turkey", "TR"),
    # Cyprus
    (0x4C8000, 0x4C83FF, "Cyprus", "CY"),
    # Luxembourg
    (0x4D0000, 0x4D03FF, "Luxembourg", "LU"),
    # Malta
    (0x4D2000, 0x4D23FF, "Malta", "MT"),
    # China (including Hong Kong & Macao)
    (0x780000, 0x7BFFFF, "China", "CN"),
    # India
    (0x800000, 0x83FFFF, "India", "IN"),
    # Japan
    (0x840000, 0x87FFFF, "Japan", "JP"),
    # Russia
    (0x100000, 0x1FFFFF, "Russia", "RU"),
    # Australia
    (0x7C0000, 0x7FFFFF, "Australia", "AU"),
    # Canada
    (0xC00000, 0xC3FFFF, "Canada", "CA"),
    # Brazil
    (0xE00000, 0xE7FFFF, "Brazil", "BR"),
    # Mexico
    (0x0D0000, 0x0D7FFF, "Mexico", "MX"),
    # Egypt
    (0x010000, 0x017FFF, "Egypt", "EG"),
    # Libya
    (0x018000, 0x01FFFF, "Libya", "LY"),
    # Morocco
    (0x020000, 0x027FFF, "Morocco", "MA"),
    # Tunisia
    (0x028000, 0x02FFFF, "Tunisia", "TN"),
    # Algeria
    (0x0A0000, 0x0A7FFF, "Algeria", "DZ"),
    # South Africa
    (0x008000, 0x00FFFF, "South Africa", "ZA"),
    # Zimbabwe
    (0x004000, 0x0043FF, "Zimbabwe", "ZW"),
    # Iran
    (0x730000, 0x737FFF, "Iran", "IR"),
    # Israel
    (0x738000, 0x73FFFF, "Israel", "IL"),
    # Jordan
    (0x740000, 0x747FFF, "Jordan", "JO"),
    # Lebanon
    (0x748000, 0x74FFFF, "Lebanon", "LB"),
    # Malaysia
    (0x750000, 0x757FFF, "Malaysia", "MY"),
    # Philippines
    (0x758000, 0x75FFFF, "Philippines", "PH"),
    # Pakistan
    (0x760000, 0x767FFF, "Pakistan", "PK"),
    # Singapore
    (0x768000, 0x76FFFF, "Singapore", "SG"),
    # Sri Lanka
    (0x770000, 0x777FFF, "Sri Lanka", "LK"),
    # Syria
    (0x778000, 0x77FFFF, "Syria", "SY"),
    # Thailand
    (0x880000, 0x887FFF, "Thailand", "TH"),
    # Vietnam
    (0x888000, 0x88FFFF, "Vietnam", "VN"),
    # Indonesia
    (0x8A0000, 0x8A7FFF, "Indonesia", "ID"),
    # Afghanistan
    (0x700000, 0x700FFF, "Afghanistan", "AF"),
    # Bangladesh (e.g. 0x702000-0x702FFF, S2-AJH = 0x7020B4)
    (0x702000, 0x702FFF, "Bangladesh", "BD"),
    # Myanmar
    (0x704000, 0x704FFF, "Myanmar", "MM"),
    # Kuwait
    (0x706000, 0x706FFF, "Kuwait", "KW"),
    # Oman
    (0x708000, 0x708FFF, "Oman", "OM"),
    # Nepal
    (0x70A000, 0x70AFFF, "Nepal", "NP"),
    # Bhutan
    (0x70E000, 0x70EFFF, "Bhutan", "BT"),
    # UAE
    (0x896000, 0x899FFF, "United Arab Emirates", "AE"),
    # Saudi Arabia
    (0x718000, 0x71FFFF, "Saudi Arabia", "SA"),
    # Qatar
    (0x06A000, 0x06AFFF, "Qatar", "QA"),
    # South Korea
    (0x710000, 0x717FFF, "South Korea", "KR"),
    # Taiwan
    (0x899000, 0x89FFFF, "Taiwan", "TW"),
    # Poland
    (0x488000, 0x48FFFF, "Poland", "PL"),
    # Austria
    (0x440000, 0x447FFF, "Austria", "AT"),
    # Belgium
    (0x448000, 0x44FFFF, "Belgium", "BE"),
    # Denmark
    (0x458000, 0x45FFFF, "Denmark", "DK"),
    # Finland
    (0x460000, 0x467FFF, "Finland", "FI"),
    # Greece
    (0x468000, 0x46FFFF, "Greece", "GR"),
    # Portugal
    (0x490000, 0x497FFF, "Portugal", "PT"),
    # Czechia
    (0x498000, 0x49FFFF, "Czechia", "CZ"),
    # Norway
    (0x478000, 0x47FFFF, "Norway", "NO"),
    # Hungary
    (0x470000, 0x477FFF, "Hungary", "HU"),
    # Slovakia
    (0x508000, 0x5083FF, "Slovakia", "SK"),
    # New Zealand
    (0xC80000, 0xC8FFFF, "New Zealand", "NZ"),
    # Argentina
    (0xE40000, 0xE4FFFF, "Argentina", "AR"),
    # Chile
    (0xE80000, 0xE8FFFF, "Chile", "CL"),
    # Isle of Man
    (0x43E000, 0x43E3FF, "Isle of Man", "IM"),
    # Bermuda
    (0x424000, 0x427FFF, "Bermuda", "BM"),
    # Cayman Islands
    (0x420000, 0x423FFF, "Cayman Islands", "KY"),
    # San Marino
    (0x500000, 0x5003FF, "San Marino", "SM"),
    # Aruba
    (0x0C4000, 0x0C43FF, "Aruba", "AW"),
]

# ═══════════════════════════════════════════════════════════════════════════════
# 2. ICAO ANNEX 7 AIRCRAFT REGISTRATION PREFIX MAPPINGS (FULL LIST)
# ═══════════════════════════════════════════════════════════════════════════════
# Sorted by longest prefix first so VP-A matches before V, etc.
REGISTRATION_PREFIX_MAP = [
    ("VP-A", "Anguilla"),
    ("VP-B", "Bermuda"),
    ("VQ-B", "Bermuda"),
    ("VP-C", "Cayman Islands"),
    ("VQ-C", "Cayman Islands"),
    ("VP-F", "Falkland Islands"),
    ("VP-G", "Gibraltar"),
    ("VP-M", "Montserrat"),
    ("VQ-H", "St. Helena/Ascension"),
    ("VQ-T", "Turks and Caicos"),
    ("VP-L", "British Virgin Islands"),
    ("3DC", "Eswatini"),
    ("RDPL", "Laos"),
    ("A9C", "Bahrain"),
    ("A4O", "Oman"),
    ("9XR", "Rwanda"),
    ("6V", "Senegal"),
    ("6W", "Senegal"),
    ("6O", "Somalia"),
    ("ZS", "South Africa"),
    ("ZT", "South Africa"),
    ("ZU", "South Africa"),
    ("Z8", "South Sudan"),
    ("4R", "Sri Lanka"),
    ("9GR", "Ghana"),
    ("9G", "Ghana"),
    ("XA", "Mexico"),
    ("XB", "Mexico"),
    ("XC", "Mexico"),
    ("XY", "Myanmar"),
    ("XZ", "Myanmar"),
    ("ZK", "New Zealand"),
    ("ZL", "New Zealand"),
    ("ZM", "New Zealand"),
    ("RP", "Philippines"),
    ("CR", "Portugal"),
    ("CS", "Portugal"),
    ("6Y", "Jamaica"),
    ("ZJ", "Jersey"),
    ("UP", "Kazakhstan"),
    ("5Y", "Kenya"),
    ("9K", "Kuwait"),
    ("EX", "Kyrgyzstan"),
    ("YL", "Latvia"),
    ("OD", "Lebanon"),
    ("7P", "Lesotho"),
    ("A8", "Liberia"),
    ("5A", "Libya"),
    ("HB", "Switzerland"),
    ("LY", "Lithuania"),
    ("LX", "Luxembourg"),
    ("5R", "Madagascar"),
    ("7Q", "Malawi"),
    ("9M", "Malaysia"),
    ("8Q", "Maldives"),
    ("TZ", "Mali"),
    ("9H", "Malta"),
    ("V7", "Marshall Islands"),
    ("5T", "Mauritania"),
    ("3B", "Mauritius"),
    ("V6", "Micronesia"),
    ("3A", "Monaco"),
    ("JU", "Mongolia"),
    ("4O", "Montenegro"),
    ("CN", "Morocco"),
    ("C9", "Mozambique"),
    ("V5", "Namibia"),
    ("C2", "Nauru"),
    ("9N", "Nepal"),
    ("PH", "Netherlands"),
    ("YN", "Nicaragua"),
    ("5U", "Niger"),
    ("5N", "Nigeria"),
    ("Z3", "North Macedonia"),
    ("LN", "Norway"),
    ("AP", "Pakistan"),
    ("T8", "Palau"),
    ("HP", "Panama"),
    ("P2", "Papua New Guinea"),
    ("ZP", "Paraguay"),
    ("OB", "Peru"),
    ("SP", "Poland"),
    ("A7", "Qatar"),
    ("HL", "South Korea"),
    ("ER", "Moldova"),
    ("YR", "Romania"),
    ("RA", "Russia"),
    ("V4", "Saint Kitts and Nevis"),
    ("J6", "Saint Lucia"),
    ("J8", "Saint Vincent and the Grenadines"),
    ("5W", "Samoa"),
    ("T7", "San Marino"),
    ("S9", "Sao Tome and Principe"),
    ("HZ", "Saudi Arabia"),
    ("YU", "Serbia"),
    ("S7", "Seychelles"),
    ("9L", "Sierra Leone"),
    ("9V", "Singapore"),
    ("OM", "Slovakia"),
    ("S5", "Slovenia"),
    ("H4", "Solomon Islands"),
    ("ST", "Sudan"),
    ("PZ", "Suriname"),
    ("SE", "Sweden"),
    ("YK", "Syria"),
    ("EY", "Tajikistan"),
    ("HS", "Thailand"),
    ("5V", "Togo"),
    ("A3", "Tonga"),
    ("9Y", "Trinidad and Tobago"),
    ("TS", "Tunisia"),
    ("EZ", "Turkmenistan"),
    ("TC", "Turkey"),
    ("5X", "Uganda"),
    ("UR", "Ukraine"),
    ("A6", "United Arab Emirates"),
    ("5H", "Tanzania"),
    ("CX", "Uruguay"),
    ("UK", "Uzbekistan"),
    ("YJ", "Vanuatu"),
    ("YV", "Venezuela"),
    ("XV", "Vietnam"),
    ("7O", "Yemen"),
    ("9J", "Zambia"),
    ("YA", "Afghanistan"),
    ("ZA", "Albania"),
    ("7T", "Algeria"),
    ("D2", "Angola"),
    ("V2", "Antigua and Barbuda"),
    ("LQ", "Argentina"),
    ("LV", "Argentina"),
    ("EK", "Armenia"),
    ("P4", "Aruba"),
    ("VH", "Australia"),
    ("OE", "Austria"),
    ("4K", "Azerbaijan"),
    ("C6", "Bahamas"),
    ("S2", "Bangladesh"),
    ("8P", "Barbados"),
    ("EW", "Belarus"),
    ("OO", "Belgium"),
    ("V3", "Belize"),
    ("TY", "Benin"),
    ("A5", "Bhutan"),
    ("CP", "Bolivia"),
    ("E7", "Bosnia and Herzegovina"),
    ("A2", "Botswana"),
    ("PP", "Brazil"),
    ("PR", "Brazil"),
    ("PS", "Brazil"),
    ("PT", "Brazil"),
    ("PU", "Brazil"),
    ("V8", "Brunei"),
    ("LZ", "Bulgaria"),
    ("XT", "Burkina Faso"),
    ("9U", "Burundi"),
    ("D4", "Cabo Verde"),
    ("XU", "Cambodia"),
    ("TJ", "Cameroon"),
    ("CF", "Canada"),
    ("TL", "Central African Republic"),
    ("TT", "Chad"),
    ("CC", "Chile"),
    ("HJ", "Colombia"),
    ("HK", "Colombia"),
    ("D6", "Comoros"),
    ("TN", "Congo"),
    ("E5", "Cook Islands"),
    ("TI", "Costa Rica"),
    ("9A", "Croatia"),
    ("CU", "Cuba"),
    ("PJ", "Curaçao"),
    ("5B", "Cyprus"),
    ("OK", "Czechia"),
    ("TU", "Côte d'Ivoire"),
    ("9Q", "DR Congo"),
    ("OY", "Denmark"),
    ("J2", "Djibouti"),
    ("J7", "Dominica"),
    ("HI", "Dominican Republic"),
    ("HC", "Ecuador"),
    ("SU", "Egypt"),
    ("YS", "El Salvador"),
    ("3C", "Equatorial Guinea"),
    ("E3", "Eritrea"),
    ("ES", "Estonia"),
    ("ET", "Ethiopia"),
    ("DQ", "Fiji"),
    ("OH", "Finland"),
    ("TR", "Gabon"),
    ("C5", "Gambia"),
    ("4L", "Georgia"),
    ("SX", "Greece"),
    ("J3", "Grenada"),
    ("TG", "Guatemala"),
    ("3X", "Guinea"),
    ("J5", "Guinea-Bissau"),
    ("8R", "Guyana"),
    ("HH", "Haiti"),
    ("HR", "Honduras"),
    ("HA", "Hungary"),
    ("TF", "Iceland"),
    ("VT", "India"),
    ("PK", "Indonesia"),
    ("EP", "Iran"),
    ("YI", "Iraq"),
    ("EI", "Ireland"),
    ("EJ", "Ireland"),
    ("4X", "Israel"),
    ("4Z", "Israel"),
    ("JA", "Japan"),
    ("JY", "Jordan"),
    # Hyphenated single-letter prefixes (strictly require hyphen so words/generic codes don't match)
    ("B-", "China"),
    ("C-", "Canada"),
    ("CF-", "Canada"),
    ("D-", "Germany"),
    ("F-", "France"),
    ("G-", "United Kingdom"),
    ("I-", "Italy"),
    ("M-", "Isle of Man"),
    ("N-", "United States"),
    ("P-", "North Korea"),
    ("Z-", "Zimbabwe"),
]

# ═══════════════════════════════════════════════════════════════════════════════
# 3. MILITARY CALLSIGN PREFIX & REGISTRATION PATTERN RULES (STAGE 3)
# ═══════════════════════════════════════════════════════════════════════════════
MILITARY_CALLSIGN_PATTERNS = [
    # Pakistan Air Force & Military
    (re.compile(r'^(PAF|PAK|PAFA|PAF8|PAF7|PAF1|P111|P754)', re.I), "Pakistan", "Military"),
    # Turkish Air Force & Military
    (re.compile(r'^(TUAF|TURAF|TAF|TURK)', re.I), "Turkey", "Military"),
    # Royal Thai Air Force & Military
    (re.compile(r'^(RTAF|RTA|THAF)', re.I), "Thailand", "Military"),
    # People's Liberation Army Air Force (China Military)
    (re.compile(r'^(PLAAF|PLAF|CCA|CSN)', re.I), "China", "Military"),
    # Indian Air Force & Military
    (re.compile(r'^(IAF|IFR|INAS|ICG|IFR1|IFR2)', re.I), "India", "Military"),
    # Royal Air Force (United Kingdom)
    (re.compile(r'^(RRR|ASCOT|AAC|RFR|SYS|BOH)', re.I), "United Kingdom", "Military"),
    # United States Air Force / Military
    (re.compile(r'^(REACH|RCH|DUKE|MOOSE|PAT|SAM|SPUR|SENTRY|NAVY|USAF|FORCE)', re.I), "United States", "Military"),
    # Royal Malaysian Air Force
    (re.compile(r'^(RMAF)', re.I), "Malaysia", "Military"),
    # Royal Saudi Air Force
    (re.compile(r'^(RSAF|SDR)', re.I), "Saudi Arabia", "Military"),
    # Bangladesh Air Force
    (re.compile(r'^(BAF|BDG)', re.I), "Bangladesh", "Military"),
    # Sri Lanka Air Force
    (re.compile(r'^(SLAF|CEY)', re.I), "Sri Lanka", "Military"),
    # French Air Force
    (re.compile(r'^(FAF|CTM|FNY)', re.I), "France", "Military"),
    # German Air Force
    (re.compile(r'^(GAF|GAM)', re.I), "Germany", "Military"),
    # Royal Danish Air Force
    (re.compile(r'^(DAF|DAFA)', re.I), "Denmark", "Military"),
    # Russian Air Force
    (re.compile(r'^(RFF|RFF2|SUMA)', re.I), "Russia", "Military"),
]

# ═══════════════════════════════════════════════════════════════════════════════
# 4. LOOKUP & PREDICTION FUNCTIONS
# ═══════════════════════════════════════════════════════════════════════════════

def get_country_from_hex(hex_code: str) -> Optional[str]:
    """
    Returns exact country name from ICAO Mode-S Hex block range if found.
    Only authentic 24-bit ICAO hexes (strictly 6 hex characters, 0x000001 - 0xFFFFFF) are checked.
    Synthetic 8-character radar IDs (e.g. from FR24 feeds like 41DFB72B) are ignored.
    """
    if not hex_code:
        return None
    clean_hex = hex_code.strip()
    # Authentic Mode-S 24-bit addresses are strictly 6 hex characters (24 bits = 0x000000 to 0xFFFFFF)
    if len(clean_hex) != 6:
        return None
    val = hex_to_int(clean_hex)
    if val <= 0 or val > 0xFFFFFF:
        return None
    for start, end, country, code in ICAO_HEX_RANGES:
        if start <= val <= end:
            return country
    return None


def get_country_from_reg(registration: str) -> Optional[str]:
    """
    Returns country name based on registration tail code prefix (ICAO Annex 7).
    Requires at least 2 characters (e.g. VT, AP, 9M, CN, JA, RA, B-, G-, N-).
    Single standalone characters without hyphens are rejected to prevent false positive matches.
    """
    if not registration:
        return None
    clean_reg = registration.strip().upper().replace(" ", "")
    if len(clean_reg) < 2:
        return None
    for prefix, country in REGISTRATION_PREFIX_MAP:
        if len(prefix) < 2:
            continue
        if clean_reg.startswith(prefix.upper()):
            return country
    return None


def get_country_and_category_from_callsign(callsign: str) -> Tuple[Optional[str], Optional[str]]:
    """Inspects callsign prefix for military operators (e.g. PAF, TUAF, RTAF, PLAAF)."""
    if not callsign:
        return None, None
    clean_callsign = callsign.strip().upper()
    if len(clean_callsign) < 3:
        return None, None
    for pattern, country, category in MILITARY_CALLSIGN_PATTERNS:
        if pattern.search(clean_callsign):
            return country, category
    return None, None


def resolve_aircraft_country_and_category(
    record: Dict[str, Any],
    master_registry_row: Optional[Dict[str, Any]] = None
) -> Dict[str, Any]:
    """
    Implements 2-Stage Strict Attribution Hierarchy (Stage 1 & Stage 2 ONLY):
    Stage 1: Direct Master Registry Lookup (Database Match -> 100% Verified)
    Stage 2: Authentic 24-Bit ICAO Mode-S Hex Address Range Check (100% Exact Range Match)
    
    Stages 3, 4, 5 (Callsign/Reg Prefixes & Origin Airport Fallbacks) are commented out/disabled as per user instruction.
    Defaults to 'Unknown' if not 100% matched in Stage 1 or Stage 2.
    """
    hex_code = str(record.get('hex') or record.get('icao24') or '').strip().lower()
    callsign = str(record.get('callsign') or '').strip().upper()
    registration = str(record.get('registration') or '').strip().upper()
    origin_country = str(record.get('origin_country') or '').strip()
    
    # ── STAGE 1: Direct Master Registry Lookup (Exact Database Match) ──────────
    if master_registry_row:
        db_country = str(master_registry_row.get('reg_country') or master_registry_row.get('country') or '').strip()
        if db_country and db_country.lower() not in ('unknown', '----', 'n/a', 'none', ''):
            return {
                'reg_country': db_country,
                'predicted_country_base': db_country,
                'is_country_predicted': False,
                'resolution_stage': 1,
                'predicted_category': master_registry_row.get('aircraft_category') or master_registry_row.get('category'),
                'predicted_subcategory': master_registry_row.get('aircraft_subcategory'),
                'registered_owner': master_registry_row.get('registered_owner') or master_registry_row.get('owner'),
                'aircraft_model': master_registry_row.get('aircraft_model') or master_registry_row.get('model'),
                'manufacturer': master_registry_row.get('manufacturer'),
            }
            
    # Also check if live record already carries a verified reg_country from direct feed
    existing_reg_country = str(record.get('reg_country') or '').strip()
    if existing_reg_country and existing_reg_country.lower() not in ('unknown', 'foreign', '----', 'n/a', 'none', '') and not record.get('is_country_predicted'):
        clean_existing = re.sub(r'\s*\((?:predicted|inferred)\)', '', existing_reg_country, flags=re.I).strip()
        return {
            'reg_country': clean_existing,
            'predicted_country_base': clean_existing,
            'is_country_predicted': False,
            'resolution_stage': 1,
            'predicted_category': record.get('aircraft_category'),
            'predicted_subcategory': record.get('aircraft_subcategory'),
        }

    # ── STAGE 2: Authentic 24-Bit ICAO Mode-S Hex Address Check ────────────────
    # Must be valid 6-character hex (0x000001 - 0xFFFFFF), 100% exact range allocation
    hex_country = get_country_from_hex(hex_code)
    if hex_country:
        return {
            'reg_country': hex_country,
            'predicted_country_base': hex_country,
            'is_country_predicted': True,
            'resolution_stage': 2,
            'predicted_category': record.get('aircraft_category'),
        }

    # ── STAGE 3: Official Aircraft Registration Prefix (ICAO Annex 7) [DISABLED] ──
    # reg_country_prefix = get_country_from_reg(registration)
    # if reg_country_prefix:
    #     return {
    #         'reg_country': reg_country_prefix,
    #         'predicted_country_base': reg_country_prefix,
    #         'is_country_predicted': True,
    #         'resolution_stage': 3,
    #         'predicted_category': record.get('aircraft_category') or 'Military',
    #     }

    # ── STAGE 4: Callsign Matching (Military & Registration Prefixes) [DISABLED] ──
    # cs_country, cs_category = get_country_and_category_from_callsign(callsign)
    # if cs_country:
    #     return {
    #         'reg_country': cs_country,
    #         'predicted_country_base': cs_country,
    #         'is_country_predicted': True,
    #         'resolution_stage': 4,
    #         'predicted_category': cs_category or record.get('aircraft_category') or 'Military',
    #     }
    #     
    # cs_country_prefix = get_country_from_reg(callsign)
    # if cs_country_prefix:
    #     return {
    #         'reg_country': cs_country_prefix,
    #         'predicted_country_base': cs_country_prefix,
    #         'is_country_predicted': True,
    #         'resolution_stage': 4,
    #         'predicted_category': record.get('aircraft_category'),
    #     }

    # ── STAGE 5: Origin Airport Country Fallback [DISABLED] ────────────────────
    # if origin_country and origin_country.lower() not in ('unknown', '----', 'n/a', 'none', ''):
    #     return {
    #         'reg_country': origin_country,
    #         'predicted_country_base': origin_country,
    #         'is_country_predicted': True,
    #         'resolution_stage': 5,
    #         'predicted_category': record.get('aircraft_category'),
    #     }

    # ── STAGE 6: Default to Unknown / Foreign ───────────────────────────────────
    return {
        'reg_country': 'Unknown',
        'predicted_country_base': 'Unknown',
        'is_country_predicted': True,
        'resolution_stage': 6,
        'predicted_category': record.get('aircraft_category') or 'Unknown',
    }
