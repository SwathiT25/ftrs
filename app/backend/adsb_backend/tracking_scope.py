"""Tracking scope (customer request): track nothing in Europe (except Turkey), North America or South America.

  * Decided by POSITION: the country the aircraft is in (its land, 12 nm of sea, or that country's EEZ / ADIZ) belongs to an excluded region.
    Open sea outside every EEZ/ADIZ, and positions we cannot place, are not excluded.
  * EVERY aircraft is affected there: military, UAV, civil and unclassified.
  * Only exception: MILITARY aircraft of Pakistan, China, Myanmar, Bangladesh, Nepal, Sri Lanka, Afghanistan, Turkey or Iran, wherever they are.
    Nationality = the trusted registration country, else the ICAO hex-block allocation of the Mode-S address.
  * Aircraft of any country (Europe, USA, ...) anywhere else, including in those neighbours listed above, are tracked as before.
"""
import os

try:
    from .area_tracker import area_tag
    from .nationality import _hex_block_country, _norm_country, trusted_country, valid_icao_hex
except ImportError:
    from area_tracker import area_tag
    from nationality import _hex_block_country, _norm_country, trusted_country, valid_icao_hex

EXCLUDED_REGIONS = {
    "Europe": [
        "Albania", "Andorra", "Austria", "Belarus", "Belgium", "Bosnia and Herzegovina", "Bulgaria", "Croatia", "Czechia", "Denmark", "Estonia",
        "Finland", "France", "Germany", "Greece", "Hungary", "Iceland", "Ireland", "Italy", "Kosovo", "Latvia", "Liechtenstein", "Lithuania",
        "Luxembourg", "Malta", "Moldova", "Monaco", "Montenegro", "Netherlands", "North Macedonia", "Norway", "Poland", "Portugal", "Romania",
        "San Marino", "Serbia", "Slovakia", "Slovenia", "Spain", "Sweden", "Switzerland", "Ukraine", "United Kingdom", "Faroe Islands",
        "Isle of Man", "Jersey", "Guernsey",
    ],
    "North America": [
        "Canada", "United States", "Mexico", "Greenland", "Guatemala", "Belize", "Honduras", "El Salvador", "Nicaragua", "Costa Rica", "Panama",
        "Cuba", "Jamaica", "Haiti", "Dominican Republic", "Bahamas", "Puerto Rico", "Bermuda", "Barbados", "Trinidad and Tobago",
        "Saint Pierre and Miquelon", "Cayman Islands", "Turks and Caicos Islands", "Aruba", "Antigua and Barbuda", "Saint Lucia", "Grenada",
        "Dominica", "Saint Kitts and Nevis", "Saint Vincent and the Grenadines", "British Virgin Islands", "United States Virgin Islands",
        "Anguilla", "Montserrat",
    ],
    "South America": [
        "Argentina", "Bolivia", "Brazil", "Chile", "Colombia", "Ecuador", "Guyana", "Paraguay", "Peru", "Suriname", "Uruguay", "Venezuela",
        "Falkland Islands",
    ],
}
# Not listed on purpose (so they stay tracked): Turkey, Russia, Cyprus, Georgia, Armenia, Azerbaijan, Hawaii/Guam are tagged by their country.
NEIGHBOUR_COUNTRIES = ["Pakistan", "China", "Myanmar", "Bangladesh", "Nepal", "Sri Lanka", "Afghanistan", "Turkey", "Iran"]

_REGION_OF = {_norm_country(c): region for region, cs in EXCLUDED_REGIONS.items() for c in cs}
_NEIGHBOURS = {_norm_country(c) for c in NEIGHBOUR_COUNTRIES}


def enabled():
    return os.environ.get("ADSB_TRACKING_SCOPE", "true").strip().lower() not in ("false", "0", "no")


def excluded_region(lat, lon):
    """'Europe' / 'North America' / 'South America' when the position is in one of them, else None."""
    country = area_tag(lat, lon)
    return _REGION_OF.get(_norm_country(country)) if country else None


def neighbour_nationality(rec):
    """Name of the neighbour country this aircraft belongs to (trusted registration country, else ICAO hex block), or None."""
    c = trusted_country(rec)
    if c and _norm_country(c) in _NEIGHBOURS:
        return c
    hx = rec.get("hex")
    if valid_icao_hex(hx):
        block = _hex_block_country(hx)
        if block and _norm_country(block) in _NEIGHBOURS:
            return block
    return None


def is_military(rec):
    return str(rec.get("aircraft_category") or rec.get("category") or "").strip().lower() == "military"


def decide(rec):
    """(track, reason). track=False means: do not ingest this record."""
    lat, lon = rec.get("lat"), rec.get("lon")
    if lat is None or lon is None:
        return True, "no position"
    region = excluded_region(lat, lon)
    if region is None:
        return True, "outside the excluded regions"
    if is_military(rec):
        nat = neighbour_nationality(rec)
        if nat:
            return True, f"{nat} military aircraft (exception)"
    return False, f"{'military' if is_military(rec) else 'other'} aircraft in {region}"


def should_track(rec):
    return decide(rec)[0]
