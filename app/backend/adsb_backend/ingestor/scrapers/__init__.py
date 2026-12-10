# Scraper modules for unified aviation data platform
from .fr24_scraper import fetch_zones_batch, fetch_zone_recursive
from .adsb_scraper import fetch_adsb_exchange_flights
from .hex_cache import enrich_flight_object, hex_to_n_number, is_military_hex

try:
    from .opensky_scraper import fetch_opensky_flights
except ImportError:
    fetch_opensky_flights = None

try:
    from .classifier import classify_flight
except ImportError:
    classify_flight = lambda x: {}

__all__ = [
    'fetch_zones_batch',
    'fetch_zone_recursive',
    'fetch_opensky_flights',
    'fetch_adsb_exchange_flights',
    'enrich_flight_object',
    'hex_to_n_number',
    'is_military_hex',
    'classify_flight',
]
