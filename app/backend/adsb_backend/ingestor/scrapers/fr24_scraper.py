"""
FlightRadar24 Scraper Utility

Fetches real-time flight data from FlightRadar24's data cloud endpoint by
sweeping geographic zones. Recursively subdivides zones when FR24 truncates
responses, and filters out commercial flights.
"""

import asyncio
import json
import os
import re
from pathlib import Path
from typing import Dict, List, Optional, Any
import time
import logging

import aiohttp

from .hex_cache import enrich_flight_object

_ICAO_HEX_RE = re.compile(r'^[0-9A-F]{6}$')
try:
    from .classifier import classify_flight
except ImportError:
    classify_flight = lambda x: {}

logger = logging.getLogger(__name__)

FR24_HEADERS = {
    'Accept': 'application/json',
    'User-Agent': 'Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/126.0.0.0 Safari/537.36',
    'Accept-Language': 'en-US,en;q=0.9',
    'Accept-Encoding': 'gzip, deflate, br',
    'Origin': 'https://www.flightradar24.com',
    'Referer': 'https://www.flightradar24.com/',
}

# Max simultaneous FR24 requests. Keep at 6-8 to avoid rate limiting.
CONCURRENCY = 6

# Load airports database
airports_db = {}
try:
    data_path = Path(__file__).parent.parent / 'data' / 'airports.json'
    if not data_path.exists():
        data_path = Path(__file__).parent.parent.parent.parent / 'data' / 'airports.json'
    with open(data_path, 'r', encoding='utf-8') as f:
        airports_db = json.load(f)
    logger.info(f"Loaded {len(airports_db)} airports from database")
except Exception:
    pass


async def fetch_bounds(session: aiohttp.ClientSession, bounds_name: str, bounds: str, abort_state: Dict) -> Optional[Dict]:
    """Fetch a single FR24 bounds URL and return raw data."""
    if not abort_state.get('active', True):
        return None
    
    url = (
        f"https://data-cloud.flightradar24.com/zones/fcgi/feed.js"
        f"?bounds={bounds}&faa=1&satellite=1&mlat=1&flarm=1&adsb=1"
        f"&gnd=1&air=1&vehicles=1&estimated=1&maxage=14400&gliders=1&stats=1"
    )
    
    for attempt in range(3):
        if not abort_state.get('active', True):
            return None
        try:
            async with session.get(url, headers=FR24_HEADERS, timeout=aiohttp.ClientTimeout(total=10)) as response:
                if response.status == 200:
                    return await response.json(content_type=None)
                elif response.status == 429:
                    logger.warning(f"[FR24] Rate limited on {bounds_name}, waiting...")
                    await asyncio.sleep(30)
                    continue
        except asyncio.TimeoutError:
            logger.warning(f"[FR24] Timeout on {bounds_name} attempt {attempt + 1}")
        except Exception as e:
            logger.warning(f"[FR24] Error on {bounds_name} attempt {attempt + 1}: {e}")
        
        if attempt < 2:
            await asyncio.sleep(2 ** (attempt + 1))  # 2s, 4s backoff
    
    logger.error(f"[FR24] Failed to fetch {bounds_name} after 3 attempts")
    return None


async def fetch_zone_recursive(
    session: aiohttp.ClientSession,
    bounds_name: str,
    bounds: str,
    all_flights_map: Dict,
    abort_state: Dict,
    local_airports_db: Dict = None
) -> None:
    """
    Recursively fetch a zone, subdividing into quadrants if FR24 truncates
    the response. Quadrants are fetched in parallel.
    """
    if not abort_state.get('active', True):
        return
    
    if local_airports_db is None:
        local_airports_db = airports_db
    
    data = await fetch_bounds(session, bounds_name, bounds, abort_state)
    if not data or not abort_state.get('active', True):
        return
    
    full_count = data.get('full_count', 0)
    flight_keys = [k for k in data.keys() if k not in ('full_count', 'version', 'stats')]
    
    # If response was truncated, subdivide into 4 quadrants and fetch in parallel
    if full_count > len(flight_keys) and len(flight_keys) >= 1000:
        logger.info(f"[FR24] Zone {bounds_name} truncated ({full_count} total, {len(flight_keys)} returned). Subdividing...")
        parts = bounds.split(',')
        north, south, west, east = float(parts[0]), float(parts[1]), float(parts[2]), float(parts[3])
        mid_lat = (north + south) / 2
        mid_lng = (west + east) / 2
        
        quadrants = [
            (f"{bounds_name} NE", f"{north},{mid_lat},{mid_lng},{east}"),
            (f"{bounds_name} NW", f"{north},{mid_lat},{west},{mid_lng}"),
            (f"{bounds_name} SE", f"{mid_lat},{south},{mid_lng},{east}"),
            (f"{bounds_name} SW", f"{mid_lat},{south},{west},{mid_lng}"),
        ]
        
        tasks = [
            fetch_zone_recursive(session, name, b, all_flights_map, abort_state, local_airports_db)
            for name, b in quadrants
        ]
        await asyncio.gather(*tasks)
        return
    
    # Process the returned flights
    for k, f in data.items():
        if k in ('full_count', 'version', 'stats'):
            continue
        if not isinstance(f, list) or len(f) < 2:
            continue
        
        origin_iata = f[11] if len(f) > 11 and f[11] else ''
        dest_iata = f[12] if len(f) > 12 and f[12] else ''
        
        origin_airport = local_airports_db.get(origin_iata, {})
        dest_airport = local_airports_db.get(dest_iata, {})
        
        # FR24 keys each entry by its own flight id (k, e.g. "420AE555"); the aircraft's 24-bit ICAO
        # address is f[0]. Using k as the hex gave every FR24 flight a new identity, so the same aircraft
        # never accumulated history and was double-counted against the ADS-B feed's real hex.
        icao = (f[0] if f and isinstance(f[0], str) else '').strip().upper()
        flight_obj = {
            'icao_hex': icao if _ICAO_HEX_RE.match(icao) else k,
            'fr24_id': k,
            'lat': f[1] if len(f) > 1 else None,
            'lng': f[2] if len(f) > 2 else None,
            'heading': f[3] if len(f) > 3 else None,
            'altitude': f[4] if len(f) > 4 else None,
            'speed': f[5] if len(f) > 5 else None,
            'squawk': f[6] if len(f) > 6 else '',
            'radar': (f[7] if len(f) > 7 else '') or '',
            'vertical_speed': (f[15] if len(f) > 15 else 0) or 0,
            'aircraft_code': (f[8] if len(f) > 8 else '') or '',
            'registration': (f[9] if len(f) > 9 else '') or '',
            'origin': origin_iata,
            'destination': dest_iata,
            'origin_name': origin_airport.get('name', ''),
            'destination_name': dest_airport.get('name', ''),
            'flight_number': (f[13] if len(f) > 13 else '') or '',
            'on_ground': (f[14] if len(f) > 14 else 0) == 1,
            'callsign': ((f[16] if len(f) > 16 else '') or '').strip(),
            'airline_icao': (f[18] if len(f) > 18 else '') or '',
            'airline_name': (f[18] if len(f) > 18 else '') or '',
            'source': 'fr24',
            'primary_source': 'FR24',
            'last_seen': time.time(),
        }
        
        enrich_flight_object(flight_obj)
        
        classification = classify_flight(flight_obj)
        cls_type = classification.get('classification', flight_obj.get('classification', 'Other'))
        flight_obj['classification'] = cls_type
        flight_obj['reasons'] = classification.get('reasons', ['FR24 Telemetry'])
        all_flights_map[k] = flight_obj


async def fetch_zones_batch(
    zones: List[Dict],
    all_flights_map: Dict,
    abort_state: Dict,
    local_airports_db: Dict = None,
    on_batch_complete=None
) -> None:
    """
    Fetch a batch of zones in parallel with concurrency control.
    
    Args:
        zones: List of {'name': str, 'bounds': str} dicts
        all_flights_map: Shared dict updated in-place
        abort_state: {'active': bool} stop signal
        local_airports_db: Optional airports database override
        on_batch_complete: Optional async callback after each batch
    """
    if local_airports_db is None:
        local_airports_db = airports_db
    
    connector = aiohttp.TCPConnector(limit=CONCURRENCY * 4, limit_per_host=CONCURRENCY)
    timeout = aiohttp.ClientTimeout(total=60, connect=10)
    
    async with aiohttp.ClientSession(connector=connector, timeout=timeout, trust_env=True) as session:  # trust_env: use HTTPS_PROXY (crawler egress gateway)
        for i in range(0, len(zones), CONCURRENCY):
            if not abort_state.get('active', True):
                break
            
            batch = zones[i:i + CONCURRENCY]
            tasks = [
                fetch_zone_recursive(session, z['name'], z['bounds'], all_flights_map, abort_state, local_airports_db)
                for z in batch
            ]
            
            await asyncio.gather(*tasks)
            
            logger.info(
                f"[FR24] Zones {i + 1}–{min(i + CONCURRENCY, len(zones))}/{len(zones)} done. "
                f"Map size: {len(all_flights_map)}"
            )
            
            if on_batch_complete and all_flights_map:
                await on_batch_complete(list(all_flights_map.values()))

    # Enrich flights with exact FR24 Card Details (Registration Country, Aircraft Model, Airline, Full Origin/Destination)
    await enrich_fr24_card_details(all_flights_map)


_fr24_card_cache: Dict[str, Dict] = {}

async def enrich_fr24_card_details(all_flights_map: Dict) -> None:
    """
    Scrape exact FR24 flight card details from api.flightradar24.com/common/v1/flight/list.json
    Retrieves verified Country of Reg, Aircraft Model, Airline/Operator, and Origin/Dest Airports.
    """
    try:
        from curl_cffi.requests import AsyncSession
    except ImportError:
        logger.debug("[FR24 Detail] curl_cffi not installed, skipping card detail enrichment.")
        return

    # Filter un-cached flights with registration or callsign
    targets = []
    for f_hex, f_obj in list(all_flights_map.items()):
        reg = f_obj.get('registration')
        cs = f_obj.get('callsign') or f_obj.get('flight_number')
        query = reg or cs
        if query and query.upper() not in _fr24_card_cache:
            targets.append((f_hex, query.upper(), 'reg' if reg else 'flight'))

    if not targets:
        return

    logger.info(f"[FR24 Detail] Enriching {min(len(targets), 40)} flights with exact FR24 card details...")
    batch_targets = targets[:40]  # Process top active targets per sweep for high performance

    async with AsyncSession() as session:
        sem = asyncio.Semaphore(10)
        async def fetch_one(f_hex, query_val, fetch_by):
            async with sem:
                url = f"https://api.flightradar24.com/common/v1/flight/list.json?query={query_val}&fetchBy={fetch_by}&page=1&limit=5"
                try:
                    r = await session.get(url, impersonate='chrome124', timeout=5)
                    if r.status_code == 200:
                        data = r.json().get('result', {}).get('response', {}).get('data')
                        if data:
                            item = data[0]
                            ac = item.get('aircraft', {}) or {}
                            ap = item.get('airport', {}) or {}
                            owner = item.get('owner', {}) or {}
                            ident = item.get('identification', {}) or {}

                            orig_ap = ap.get('origin', {}) or {}
                            dest_ap = ap.get('destination', {}) or {}

                            card_info = {
                                'registration': ac.get('registration'),
                                'reg_country': ac.get('country', {}).get('name'),
                                'country_code': ac.get('country', {}).get('alpha2'),
                                'aircraft_model': ac.get('model', {}).get('text'),
                                'aircraft_code': ac.get('model', {}).get('code'),
                                'airline_name': owner.get('name') or (item.get('airline', {}) or {}).get('name'),
                                'origin': orig_ap.get('code', {}).get('iata') or orig_ap.get('code', {}).get('icao'),
                                'origin_name': orig_ap.get('name'),
                                'origin_country': orig_ap.get('position', {}).get('country', {}).get('name'),
                                'destination': dest_ap.get('code', {}).get('iata') or dest_ap.get('code', {}).get('icao'),
                                'destination_name': dest_ap.get('name'),
                                'destination_country': dest_ap.get('position', {}).get('country', {}).get('name'),
                            }
                            _fr24_card_cache[query_val] = card_info
                            return f_hex, card_info
                except Exception as exc:
                    logger.debug(f"[FR24 Detail] Error for {query_val}: {exc}")
                _fr24_card_cache[query_val] = None
                return f_hex, None

        tasks = [fetch_one(h, q, fby) for h, q, fby in batch_targets]
        results = await asyncio.gather(*tasks)

        for res in results:
            if not res or not res[1]:
                continue
            f_hex, card = res
            f_obj = all_flights_map.get(f_hex)
            if not f_obj:
                continue

            if card.get('reg_country'):
                f_obj['reg_country'] = card['reg_country']
                f_obj['origin_country'] = card['reg_country']
                f_obj['is_country_predicted'] = False

            if card.get('country_code'):
                f_obj['country_code'] = card['country_code']
            if card.get('aircraft_model'):
                f_obj['aircraft_model'] = card['aircraft_model']
            if card.get('airline_name'):
                f_obj['airline_name'] = card['airline_name']

            # Category & Subcategory mapping from card details
            air_upper = str(card.get('airline_name') or '').upper()
            model_upper = str(card.get('aircraft_model') or '').upper()

            if any(k in air_upper for k in ['MILITARY', 'AIR FORCE', 'NAVY', 'DEFENSE', 'ARMED FORCES']) or any(k in model_upper for k in ['F16', 'F18', 'F35', 'C130', 'C17', 'A400', 'P8', 'E3']):
                f_obj['classification'] = 'Military'
                f_obj['sub_category'] = 'Military'
            elif any(k in air_upper for k in ['CARGO', 'EXPRESS', 'FREIGHT', 'FEDEX', 'DHL', 'UPS', 'LOGISTICS']):
                f_obj['classification'] = 'Commercial'
                f_obj['sub_category'] = 'Cargo'
            elif any(k in air_upper for k in ['VIP', 'GOVERNMENT', 'EXECUTIVE', 'STATE']):
                f_obj['classification'] = 'VIP / Government'
                f_obj['sub_category'] = 'VIP'
            elif card.get('airline_name'):
                f_obj['classification'] = 'Commercial'
                f_obj['sub_category'] = 'Passenger'

            if card.get('origin_name'):
                f_obj['origin_name'] = card['origin_name']
            if card.get('destination_name'):
                f_obj['destination_name'] = card['destination_name']
            if card.get('origin_country'):
                f_obj['origin_country_code'] = card['origin_country']
            if card.get('destination_country'):
                f_obj['destination_country_code'] = card['destination_country']



# Standard FR24 zone definitions covering the globe
FR24_ZONES = [
    {'name': 'N. America West',  'bounds': '72,25,-170,-100'},
    {'name': 'N. America East',  'bounds': '72,25,-100,-50'},
    {'name': 'Central America',  'bounds': '25,5,-120,-60'},
    {'name': 'Caribbean',        'bounds': '30,10,-90,-55'},
    {'name': 'S. America North', 'bounds': '15,-25,-85,-30'},
    {'name': 'S. America South', 'bounds': '-25,-60,-85,-30'},
    {'name': 'Europe West',      'bounds': '72,35,-15,15'},
    {'name': 'Europe Central',   'bounds': '72,35,15,35'},
    {'name': 'Europe East',      'bounds': '72,35,35,60'},
    {'name': 'Mediterranean',    'bounds': '45,30,-5,40'},
    {'name': 'Africa North',     'bounds': '38,0,-20,55'},
    {'name': 'Africa South',     'bounds': '0,-40,5,55'},
    {'name': 'Middle East',      'bounds': '42,10,30,65'},
    {'name': 'Central Asia',     'bounds': '55,25,55,90'},
    {'name': 'South Asia',       'bounds': '38,5,65,100'},
    {'name': 'East Asia West',   'bounds': '55,15,90,120'},
    {'name': 'East Asia East',   'bounds': '55,15,120,150'},
    {'name': 'Southeast Asia',   'bounds': '25,-12,90,145'},
    {'name': 'Australia/NZ',     'bounds': '-5,-50,105,180'},
    {'name': 'Pacific Islands',  'bounds': '30,-25,150,-150'},
    {'name': 'Arctic',           'bounds': '90,65,-180,180'},
    {'name': 'North Atlantic',   'bounds': '65,35,-60,-15'},
    {'name': 'South Atlantic',   'bounds': '0,-60,-60,5'},
    {'name': 'Indian Ocean',     'bounds': '10,-40,40,105'},
]
