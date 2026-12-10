"""
Hex Metadata Cache & Flight Enrichment Utility

Provides shared hex-to-metadata cache across scrapers (FR24, OpenSky, ADS-B Exchange),
US N-number hex decoding, military hex range checks, callsign prefix detection,
and emitter category mapping.
"""

import json
import os
from pathlib import Path
from typing import Dict, Optional, Tuple

# In-memory lookup map for known aircraft hexes
hex_metadata_cache: Dict[str, Dict] = {}

# Load aircraft database
aircraft_db = {}
try:
    data_path = Path(__file__).parent.parent / 'data' / 'aircraft.json'
    if not data_path.exists():
        data_path = Path(__file__).parent.parent.parent.parent / 'data' / 'aircraft.json'
    with open(data_path, 'r', encoding='utf-8') as f:
        aircraft_db = json.load(f)
except Exception:
    pass

# US N-Number Mode-S Hex Decoder
CHARSET = "ABCDEFGHJKLMNPQRSTUVWXYZ"  # 24 letters (no I, O)

def char35(val: int) -> str:
    if val == 0:
        return ''
    if val <= 9:
        return str(val)
    return CHARSET[val - 10] if val - 10 < len(CHARSET) else ''

def suffix(val: int) -> str:
    if val == 0:
        return ''
    if val <= 24:
        return CHARSET[val - 1]
    c1 = (val - 25) // 25
    c2 = (val - 25) % 25
    return (CHARSET[c1] if c1 < len(CHARSET) else '') + ('' if c2 == 0 else (CHARSET[c2 - 1] if c2 - 1 < len(CHARSET) else ''))

def hex_to_n_number(hex_code: str) -> Optional[str]:
    """Decode US N-number from Mode-S hex code"""
    if not hex_code:
        return None
    try:
        code = int(hex_code, 16)
        if code < 0xA00001 or code > 0xADF7C7:
            return None
        
        val = code - 0xA00001
        d1 = val // 101711 + 1
        val %= 101711
        
        d2 = val // 10111
        val %= 10111
        
        if d2 == 0:
            return f"N{d1}{suffix(val)}"
        
        val -= 1
        d3 = val // 951
        val %= 951
        
        if d3 == 0:
            return f"N{d1}{d2}{suffix(val)}"
        
        val -= 1
        d4 = val // 35
        val %= 35
        
        if d4 == 0:
            return f"N{d1}{d2}{d3}{suffix(val)}"
        
        val -= 1
        return f"N{d1}{d2}{d3}{d4}{char35(val + 1)}"
    except Exception:
        return None

def is_military_hex(hex_code: str) -> Optional[Dict[str, str]]:
    """Check if hex code is in military range"""
    if not hex_code:
        return None
    try:
        code = int(hex_code, 16)
        
        # US Military: AE0000 - AFFFFF
        if 0xAE0000 <= code <= 0xAFFFFF:
            return {'country': 'USA', 'operator': 'US Military'}
        # UK Military: 43C000 - 43CFFF
        if 0x43C000 <= code <= 0x43CFFF:
            return {'country': 'UK', 'operator': 'Royal Air Force / UK Military'}
        # German Military: 3F0000 - 3FFFFF
        if 0x3F0000 <= code <= 0x3FFFFF:
            return {'country': 'Germany', 'operator': 'German Air Force'}
        # French Military: 3B0000 - 3BFFFF or 380000 - 38FFFF
        if (0x3B0000 <= code <= 0x3BFFFF) or (0x380000 <= code <= 0x38FFFF):
            return {'country': 'France', 'operator': 'French Air Force / Military'}
        # Italian Military: 4A0000 - 4A7FFF
        if 0x4A0000 <= code <= 0x4A7FFF:
            return {'country': 'Italy', 'operator': 'Italian Air Force'}
        # Canadian Military: C80000 - C8FFFF
        if 0xC80000 <= code <= 0xC8FFFF:
            return {'country': 'Canada', 'operator': 'Royal Canadian Air Force'}
        # Australian Military: 7CF000 - 7CFFFF or 700000 - 707FFF
        if (0x7CF000 <= code <= 0x7CFFFF) or (0x700000 <= code <= 0x707FFF):
            return {'country': 'Australia', 'operator': 'Royal Australian Air Force'}
        
        return None
    except Exception:
        return None

# Military Callsign Prefix Check
MILITARY_CALLSIGN_PREFIXES = {
    'RCH', 'PAT', 'SAM', 'CNV', 'ASCOT', 'GAF', 'FAF', 'IAM', 'RRR', 'VKG',
    'JAKE', 'TOPCAT', 'REACH', 'NAVY', 'ARMY', 'AIRFORCE', 'COASTGUARD', 'C2',
    'FORTE', 'NCHO', 'GORDO', 'EVAC', 'KAPTON', 'BOXER', 'TEAL', 'BONE', 'DECEE',
    'DOOM', 'DEATH', 'PYTHON', 'VIPER', 'HAWK', 'SENTRY', 'MAGIC', 'NIGHT',
    'DARK', 'SHADOW', 'DRAGON', 'HEAVY', 'TROOP', 'TIGER', 'ROGUE',
    'RIDER', 'KNIGHT', 'GHOST', 'REAPER', 'SHUCK', 'COBRA', 'BISON', 'STRIKER'
}

def is_military_callsign(callsign: str) -> Optional[str]:
    """Check if callsign has military prefix"""
    if not callsign:
        return None
    clean = callsign.strip().upper()
    for prefix in MILITARY_CALLSIGN_PREFIXES:
        if clean.startswith(prefix):
            return prefix
    return None

# Known Commercial Airline Callsign Prefixes
COMMERCIAL_CALLSIGN_PREFIXES = {
    'AAL','UAL','DAL','SWA','JBU','ASA','NKS','FFT','SKW','RPA','BAW','EZY','RYR',
    'VIR','TOM','WZZ','DLH','EWG','AUA','SWR','BEL','AFR','KLM','HOP','TAP','VLG',
    'IBE','IBS','SAS','FIN','NAX','ICE','THY','PGT','AEE','ROT','LOT','UAE','ETD',
    'QTR','GIA','SIA','CPA','MAS','ANA','JAL','APJ','JJP','CCA','CES','CSN','HXA',
    'CSZ','CQH','KAL','AAR','JNA','TWB','IGO','AIC','SEJ','AXB','VTI','QFA','VOZ',
    'JST','ANZ','TAM','GLO','AZU','AVA','LAN','SKU','ETH','SAA','KQA','ACA','WJA',
    'TSC','WEN','RAM','MSR','SVA','MEA','KAC','GFA','OMA','AFL','SBI','THA','VJC',
    'AXM','AZQ','TVF','FDX','UPS','GTI','BOX','CLX'
}

def is_commercial_callsign(callsign: str) -> Optional[str]:
    """Check if callsign has commercial airline prefix"""
    if not callsign:
        return None
    clean = callsign.strip().upper()
    prefix = clean[:3]
    if prefix in COMMERCIAL_CALLSIGN_PREFIXES:
        return prefix
    # Pattern match for 3-letter + digits
    import re
    if re.match(r'^[A-Z]{3}\d+[A-Z]?$', clean) and not is_military_callsign(clean):
        return prefix
    return None

def get_category_from_emitter(emitter_cat: Optional[int]) -> Optional[Dict]:
    """Map OpenSky emitter category to classification"""
    if emitter_cat is None:
        return None
    
    mapping = {
        1: {'classification': 'Private', 'type': 'Light / Small Aircraft', 'code': 'GA'},
        2: {'classification': 'Private', 'type': 'Light / Small Aircraft', 'code': 'GA'},
        3: {'classification': 'Commercial', 'type': 'Large / Heavy Aircraft', 'code': 'HEAVY'},
        4: {'classification': 'Commercial', 'type': 'Large / Heavy Aircraft', 'code': 'HEAVY'},
        5: {'classification': 'Commercial', 'type': 'Large / Heavy Aircraft', 'code': 'HEAVY'},
        6: {'classification': 'Military', 'type': 'High Performance Jet', 'code': 'JET'},
        7: {'classification': 'Helicopter', 'type': 'Rotorcraft / Helicopter', 'code': 'ROTOR'},
        8: {'classification': 'Private', 'type': 'Glider / Ultralight / Airship', 'code': 'GA-LIGHT'},
        9: {'classification': 'Private', 'type': 'Glider / Ultralight / Airship', 'code': 'GA-LIGHT'},
        10: {'classification': 'Private', 'type': 'Glider / Ultralight / Airship', 'code': 'GA-LIGHT'},
        11: {'classification': 'Private', 'type': 'Glider / Ultralight / Airship', 'code': 'GA-LIGHT'},
        13: {'classification': 'UAV', 'type': 'Unmanned Aerial Vehicle', 'code': 'UAV'},
    }
    return mapping.get(emitter_cat)

def enrich_flight_object(flight_obj: Dict, emitter_category: Optional[int] = None) -> Dict:
    """Enrich flight object with metadata from cache and heuristics"""
    hex_code = (flight_obj.get('icao_hex', '') or '').strip().lower()
    callsign = (flight_obj.get('callsign', '') or '').strip().upper()
    
    # 1. Check existing cache
    cached = hex_metadata_cache.get(hex_code)
    if cached:
        flight_obj['aircraft_code'] = flight_obj.get('aircraft_code') or cached.get('aircraft_code', '')
        flight_obj['registration'] = flight_obj.get('registration') or cached.get('registration', '')
        flight_obj['airline_name'] = flight_obj.get('airline_name') or cached.get('airline_name', '')
        flight_obj['airline_icao'] = flight_obj.get('airline_icao') or cached.get('airline_icao', '')
    
    # 2. Decode US N-Number if hex is in US civil range and registration is empty
    if not flight_obj.get('registration') and hex_code:
        n_num = hex_to_n_number(hex_code)
        if n_num:
            flight_obj['registration'] = n_num
            if not flight_obj.get('airline_name'):
                flight_obj['airline_name'] = 'General Aviation (US)'
    
    # 3. Check Military Hex Range
    mil_hex = is_military_hex(hex_code)
    if mil_hex:
        flight_obj['airline_name'] = flight_obj.get('airline_name') or mil_hex['operator']
        flight_obj['aircraft_code'] = flight_obj.get('aircraft_code') or 'MIL'
        flight_obj['classification'] = 'Military'
        flight_obj['reasons'] = [f"Military ICAO Hex Block ({mil_hex['country']})"]
    
    # 4. Check Military Callsign Prefix
    mil_callsign = is_military_callsign(callsign)
    if mil_callsign and not mil_hex:
        flight_obj['airline_name'] = flight_obj.get('airline_name') or f'Military Operator ({mil_callsign})'
        flight_obj['aircraft_code'] = flight_obj.get('aircraft_code') or 'MIL'
        flight_obj['classification'] = 'Military'
        flight_obj['reasons'] = [f'Military Callsign Prefix "{mil_callsign}"']
    
    # 5. Check Commercial Callsign Prefix
    comm_prefix = is_commercial_callsign(callsign)
    if comm_prefix and not flight_obj.get('classification') and not mil_hex and not mil_callsign:
        flight_obj['airline_icao'] = flight_obj.get('airline_icao') or comm_prefix
        flight_obj['airline_name'] = flight_obj.get('airline_name') or f'Airline ({comm_prefix})'
        flight_obj['classification'] = 'Commercial'
    
    # 6. Check Emitter Category (OpenSky sv[17])
    if emitter_category is not None:
        cat_info = get_category_from_emitter(emitter_category)
        if cat_info:
            if not flight_obj.get('aircraft_code'):
                flight_obj['aircraft_code'] = cat_info['code']
            if not flight_obj.get('classification'):
                flight_obj['classification'] = cat_info['classification']
                flight_obj['reasons'] = [f"ADS-B Emitter Category: {cat_info['type']}"]
    
    # 7. General Aviation Registration Pattern
    if not flight_obj.get('classification') and callsign:
        import re
        if re.match(r'^N[0-9][0-9A-Z]{1,4}$', callsign) or re.match(r'^[A-Z]{1,2}-[A-Z]{3,4}$', callsign):
            flight_obj['registration'] = flight_obj.get('registration') or callsign
            flight_obj['airline_name'] = flight_obj.get('airline_name') or 'General Aviation'
            flight_obj['aircraft_code'] = flight_obj.get('aircraft_code') or 'GA'
            flight_obj['classification'] = 'Private'
            flight_obj['reasons'] = ['Civil Tail Registration Callsign']
    
    # 8. If aircraft_code present, format model description from aircraftDb
    if flight_obj.get('aircraft_code') and aircraft_db.get(flight_obj['aircraft_code']):
        flight_obj['aircraft_description'] = aircraft_db[flight_obj['aircraft_code']]
    
    # 9. Country Classification
    try:
        from app.services.country_classifier import get_country_info
        c_info = get_country_info(flight_obj)
        flight_obj['origin_country'] = c_info['country']
        flight_obj['country_code']   = c_info['country_code']
        flight_obj['country_flag']   = c_info['country_flag']
    except Exception:
        pass


    # 10. Update cache with enriched info
    if hex_code:
        hex_metadata_cache[hex_code] = {
            'aircraft_code': flight_obj.get('aircraft_code'),
            'registration': flight_obj.get('registration'),
            'airline_name': flight_obj.get('airline_name'),
            'airline_icao': flight_obj.get('airline_icao'),
            'classification': flight_obj.get('classification'),
            'reasons': flight_obj.get('reasons'),
            'origin_country': flight_obj.get('origin_country'),
            'country_code': flight_obj.get('country_code'),
            'country_flag': flight_obj.get('country_flag'),
        }
    
    return flight_obj
