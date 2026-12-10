"""
ADS-B Exchange Scraper Utility

Scrapes real-time flight data from api.adsb.lol (free, no key required):
  - /v2/mil   — military / government aircraft globally
  - /v2/ladd  — LADD-blocked aircraft (privacy, sensitive ops)
  - /v2/pia   — PIA (privacy ICAO addresses)
  - /v2/point/{lat}/{lon}/{radius_nm} — geographic area sweep

The geographic sweep uses 32 evenly distributed points at 1,250 nm radius
each, giving ~95 % global coverage. Together with the special-purpose
feeds, this provides a rich global picture without any API key.
"""

import asyncio
import logging
from typing import Dict, List, Optional, Tuple

import aiohttp

from .hex_cache import enrich_flight_object
try:
    from .classifier import classify_flight
except ImportError:
    classify_flight = lambda x: {}

logger = logging.getLogger(__name__)

BASE_URL = "https://api.adsb.lol/v2"

# ── 32-point global sweep grid (lat, lon, radius_nm) ─────────────────────────
# Each point covers a 1,250 nm radius circle. The grid is intentionally
# overlapping so no region goes uncovered.
SWEEP_POINTS: List[Tuple[float, float, int]] = [
    # Arctic / North
    ( 80,   0, 1250), ( 80,  90, 1250), ( 80, 180, 1250), ( 80, -90, 1250),
    # North latitudes
    ( 55, -30, 1250), ( 55,  30, 1250), ( 55,  90, 1250), ( 55, 150, 1250),
    ( 55,-120, 1250), ( 55,-150, 1250),
    # Mid latitudes
    ( 30, -90, 1250), ( 30, -30, 1250), ( 30,  30, 1250), ( 30,  90, 1250),
    ( 30, 150, 1250), ( 30,-150, 1250),
    # Equatorial
    (  0, -90, 1250), (  0, -30, 1250), (  0,  30, 1250), (  0,  90, 1250),
    (  0, 150, 1250), (  0,-150, 1250),
    # South latitudes
    (-30, -90, 1250), (-30, -30, 1250), (-30,  30, 1250), (-30,  90, 1250),
    (-30, 150, 1250), (-30,-150, 1250),
    # Southern
    (-55,   0, 1250), (-55,  90, 1250), (-55, 180, 1250), (-55, -90, 1250),
]

# Special-purpose global feeds (no radius, returns all matching aircraft)
SPECIAL_FEEDS = [
    f"{BASE_URL}/mil",   # Military / government
    f"{BASE_URL}/ladd",  # LADD-blocked (sensitive)
    f"{BASE_URL}/pia",   # Privacy ICAO addresses
]


def parse_adsb_aircraft(ac: Dict, airports_db: Dict = None) -> Dict:
    """Parse raw ADS-B aircraft JSON object"""
    if airports_db is None:
        airports_db = {}

    icao_hex = (ac.get('hex', '') or '').strip().lower().replace('~', '')
    callsign = (ac.get('flight') or ac.get('callsign', '') or '').strip()
    lat = ac.get('lat')
    lng = ac.get('lon') or ac.get('lng')

    alt_ft = None
    if isinstance(ac.get('alt_baro'), (int, float)):
        alt_ft = ac['alt_baro']
    elif isinstance(ac.get('alt_geom'), (int, float)):
        alt_ft = ac['alt_geom']
    elif isinstance(ac.get('alt'), (int, float)):
        alt_ft = ac['alt']

    speed_kts = ac.get('gs')
    heading   = round(ac['track']) if ac.get('track') is not None else None
    vert_rate = ac.get('geom_rate') or ac.get('baro_rate')
    on_ground = ac.get('alt_baro') == 'ground' or (
        isinstance(ac.get('gs'), (int, float)) and ac['gs'] == 0
    )
    squawk   = ac.get('squawk', '')
    ac_desc  = ac.get('desc', '')
    ac_type  = (ac.get('t') or ac.get('type', '')).upper()
    reg      = ac.get('r', '') or ac.get('registration', '')
    operator = ac.get('ownOp', '') or ac.get('operator', '') or (
        'Military Operator' if ac.get('dbFlags') == 1 else ''
    )

    orig_iata = ac.get('from_iata', '')
    dest_iata = ac.get('to_iata', '')
    orig_db   = airports_db.get(orig_iata, {})
    dest_db   = airports_db.get(dest_iata, {})

    flight_obj = {
        'icao_hex':        icao_hex,
        'callsign':        callsign,
        'flight_number':   callsign,
        'airline_name':    operator,
        'registered_owner':operator,
        'airline_icao':    '',
        'airline_iata':    '',
        'aircraft_code':   ac_type,
        'aircraft_type':   ac_type or ac_desc or ('Military' if ac.get('dbFlags') == 1 else ''),
        'aircraft_model':  ac_desc or ac_type,
        'registration':    reg,
        'lat':             lat,
        'lng':             lng,
        'heading':         heading,
        'altitude':        alt_ft,
        'speed':           speed_kts,
        'vertical_speed':  vert_rate,
        'on_ground':       on_ground,
        'squawk':          squawk,
        'origin':          orig_iata,
        'destination':     dest_iata,
        'origin_name':     orig_db.get('name', ''),
        'destination_name':dest_db.get('name', ''),
        'feed_mil_flag':   ac.get('dbFlags') == 1,   # the feed's own military flag (not a heuristic)
        'source':          'adsb_exchange',
        'primary_source':  'ADS-B Exchange',
        'last_seen':       asyncio.get_event_loop().time(),
    }

    if ac.get('dbFlags') == 1:
        flight_obj['classification'] = 'Military'
        flight_obj['reasons']        = ['ADS-B Military Flag (dbFlags=1)']

    enrich_flight_object(flight_obj)
    return flight_obj


def merge_flight(flight_obj: Dict, all_flights_map: Dict) -> bool:
    """Merge flight into the shared map (all categories)."""
    if not flight_obj['icao_hex'] or flight_obj['lat'] is None or flight_obj['lng'] is None:
        return False

    existing = all_flights_map.get(flight_obj['icao_hex'])
    if existing:
        existing['lat']          = flight_obj['lat']
        existing['lng']          = flight_obj['lng']
        existing['altitude']     = flight_obj['altitude'] or existing.get('altitude')
        existing['speed']        = flight_obj['speed']    or existing.get('speed')
        existing['heading']      = flight_obj['heading']  or existing.get('heading')
        existing['vertical_speed'] = flight_obj['vertical_speed'] or existing.get('vertical_speed')
        existing['on_ground']    = flight_obj['on_ground']
        existing['squawk']       = flight_obj['squawk']   or existing.get('squawk', '')
        existing['callsign']     = existing.get('callsign')     or flight_obj['callsign']
        existing['airline_name'] = existing.get('airline_name') or flight_obj['airline_name']
        existing['aircraft_code']= existing.get('aircraft_code')or flight_obj['aircraft_code']
        existing['registration'] = existing.get('registration') or flight_obj['registration']
        existing['last_seen']    = flight_obj['last_seen']
        existing['feed_mil_flag'] = bool(existing.get('feed_mil_flag') or flight_obj.get('feed_mil_flag'))
        return True

    classification = classify_flight(flight_obj)
    cls_type = classification.get('classification', flight_obj.get('classification', 'Other'))
    flight_obj['classification'] = cls_type
    flight_obj['reasons']        = classification.get('reasons', ['ADSB Telemetry'])
    all_flights_map[flight_obj['icao_hex']] = flight_obj
    return True


async def _fetch_json(session: aiohttp.ClientSession, url: str, timeout: int = 20) -> Optional[Dict]:
    """Fetch JSON from a URL; returns None on any failure."""
    headers = {
        'User-Agent': (
            'Mozilla/5.0 (Windows NT 10.0; Win64; x64) '
            'AppleWebKit/537.36 (KHTML, like Gecko) '
            'Chrome/126.0.0.0 Safari/537.36'
        ),
        'Accept': 'application/json',
    }
    try:
        async with session.get(url, headers=headers, timeout=aiohttp.ClientTimeout(total=timeout)) as resp:
            if resp.status == 200:
                return await resp.json(content_type=None)
            logger.debug(f"[ADSB-X] {url} → HTTP {resp.status}")
    except asyncio.TimeoutError:
        logger.debug(f"[ADSB-X] Timeout: {url}")
    except Exception as exc:
        logger.debug(f"[ADSB-X] Error fetching {url}: {exc}")
    return None


async def _process_feed(data: Optional[Dict], airports_db: Dict, all_flights_map: Dict) -> int:
    """Parse aircraft list from a feed response and merge into map. Returns added count."""
    if not data:
        return 0
    aircraft = data.get('ac') or data.get('aircraft') or (data if isinstance(data, list) else [])
    added = 0
    for ac in aircraft:
        if not isinstance(ac, dict):
            continue
        flight = parse_adsb_aircraft(ac, airports_db)
        if merge_flight(flight, all_flights_map):
            added += 1
    return added


async def fetch_global_feed(all_flights_map: Dict, abort_state: Dict, airports_db: Dict) -> Dict[str, int]:
    """
    Fetch the global ADS-B feed using api.adsb.lol (free, no key):
      1. Special purpose feeds: /mil, /ladd, /pia
      2. Geographic sweep: 32 points × 1,250 nm radius
    Returns totals dict with 'fetched' and 'added'.
    """
    if not abort_state.get('active', True):
        return {'fetched': 0, 'added': 0}

    logger.info("[ADSB-X] Starting global sweep via api.adsb.lol (no key required)...")

    total_fetched = 0
    total_added   = 0

    # Use a single shared session for all requests
    connector = aiohttp.TCPConnector(limit=10, ssl=False)
    async with aiohttp.ClientSession(connector=connector, trust_env=True) as session:  # trust_env: use HTTPS_PROXY (crawler egress gateway)

        # ── Phase 1: special-purpose feeds ───────────────────────────
        special_tasks = [_fetch_json(session, url) for url in SPECIAL_FEEDS]
        special_results = await asyncio.gather(*special_tasks, return_exceptions=True)

        for feed_name, result in zip(['mil', 'ladd', 'pia'], special_results):
            if isinstance(result, Exception):
                logger.debug(f"[ADSB-X] /{feed_name} error: {result}")
                continue
            n = await _process_feed(result, airports_db, all_flights_map)
            raw = len((result or {}).get('ac', [])) if result else 0
            logger.info(f"[ADSB-X] /{feed_name}: {raw} raw → {n} non-commercial added")
            total_fetched += raw
            total_added   += n

            if not abort_state.get('active', True):
                logger.info("[ADSB-X] Abort requested after special feeds")
                return {'fetched': total_fetched, 'added': total_added}

        # ── Phase 2: geographic area sweep ───────────────────────────
        # Batch into groups of 8 concurrent requests to be polite
        BATCH = 8
        seen_icao: set = set()  # track unique ICAOs fetched to avoid over-counting

        for i in range(0, len(SWEEP_POINTS), BATCH):
            if not abort_state.get('active', True):
                logger.info("[ADSB-X] Abort requested mid-sweep")
                break

            batch = SWEEP_POINTS[i:i + BATCH]
            urls  = [f"{BASE_URL}/point/{lat}/{lon}/{radius}" for lat, lon, radius in batch]
            tasks = [_fetch_json(session, url) for url in urls]
            results = await asyncio.gather(*tasks, return_exceptions=True)

            for (lat, lon, _radius), result in zip(batch, results):
                if isinstance(result, Exception):
                    logger.debug(f"[ADSB-X] point({lat},{lon}) error: {result}")
                    continue
                aircraft_list = (result or {}).get('ac', []) if result else []
                # Count only genuinely new ICAOs in this batch
                new_in_batch = [a for a in aircraft_list if a.get('hex', '') not in seen_icao]
                seen_icao.update(a.get('hex', '') for a in aircraft_list)
                total_fetched += len(new_in_batch)
                n = await _process_feed({'ac': new_in_batch}, airports_db, all_flights_map)
                total_added += n

            completed = min(i + BATCH, len(SWEEP_POINTS))
            logger.info(
                f"[ADSB-X] Sweep progress: {completed}/{len(SWEEP_POINTS)} points | "
                f"unique fetched: {total_fetched} | added: {total_added}"
            )
            # Small delay between batches to stay polite
            await asyncio.sleep(0.5)

    if total_added > 0:
        logger.info(f"[ADSB-X] Global sweep complete — fetched: {total_fetched}, added/updated: {total_added}")
    else:
        logger.warning("[ADSB-X] No data added — all aircraft may be commercial or API unavailable")

    return {'fetched': total_fetched, 'added': total_added}


async def fetch_adsb_exchange_flights(
    all_flights_map: Dict,
    abort_state: Dict  = None,
    airports_db: Dict  = None,
) -> Dict[str, int]:
    """
    Public export — fetch ADS-B Exchange flights via api.adsb.lol.
    Returns dict with 'fetched' and 'added' counts.
    """
    if abort_state is None:
        abort_state = {'active': True}
    if airports_db is None:
        airports_db = {}

    if not abort_state.get('active', True):
        return {'fetched': 0, 'added': 0}

    try:
        return await fetch_global_feed(all_flights_map, abort_state, airports_db)
    except Exception as exc:
        logger.error(f"[ADSB-X] Scraper error: {exc}", exc_info=True)
        return {'fetched': 0, 'added': 0}
