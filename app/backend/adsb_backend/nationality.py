"""Conservative, source-independent aircraft nationality classification."""

import math
import re
from datetime import datetime


_UNKNOWN_COUNTRIES = {"", "unknown", "foreign", "----", "n/a", "none", "null"}


def classify_aircraft_nationality(record: dict | None) -> str:
    """Return a country only from registration evidence or an explicitly verified registry value.

    Callsigns, operator names, routes, predicted country fields, and position are
    deliberately not nationality evidence.
    """
    if not isinstance(record, dict):
        return "Unknown"

    registration = str(record.get("registration") or record.get("reg") or "").strip().upper()
    # India civil registrations use VT- followed by three letters; tolerate
    # the same token without a hyphen, but never accept arbitrary VT-prefixed
    # strings or callsigns as nationality evidence.
    if re.fullmatch(r"VT-?[A-Z]{3}", registration):
        return "India"

    hex_code = str(record.get("hex") or record.get("hex_code") or "").strip()
    if re.fullmatch(r"[0-9A-Fa-f]{6}", hex_code):
        allocated = int(hex_code, 16)
        if 0x800000 <= allocated <= 0x83FFFF:
            return "India"

    # is_country_predicted is not provenance: legacy schemas/defaulting code
    # assign False when the value is absent. Only an explicit human-verified
    # registry record currently establishes country authority.
    if record.get("is_user_verified") is True:
        country = str(record.get("reg_country") or "").strip()
        if country.lower() not in _UNKNOWN_COUNTRIES:
            if country.lower() in {"in", "ind", "india"}:
                return "India"
            return country

    return "Unknown"


def has_valid_position(record: dict | None) -> bool:
    """Whether a record carries finite latitude/longitude suitable for a breach event."""
    if not isinstance(record, dict):
        return False
    try:
        lat = float(record.get("lat"))
        lon = float(record.get("lon"))
    except (TypeError, ValueError):
        return False
    return math.isfinite(lat) and math.isfinite(lon) and -90 <= lat <= 90 and -180 <= lon <= 180


def _observed_at(record: dict | None) -> datetime | None:
    """Parse an unambiguous observed timestamp; naive or absent times fail closed."""
    if not isinstance(record, dict):
        return None
    value = record.get("timestamp")
    try:
        observed = value if isinstance(value, datetime) else datetime.fromisoformat(value) if isinstance(value, str) else None
    except (TypeError, ValueError):
        return None
    if observed is None or observed.tzinfo is None or observed.utcoffset() is None:
        return None
    return observed


def is_india_entry(previous: dict | None, current: dict | None) -> bool:
    """Require one aircraft's ordered, positioned transition and trusted geometry.

    Legacy ``current_airspace`` and ``in_inner_zone`` values are intentionally
    ignored: existing ingestion can assign them from fallback/near-border logic.
    Missing, malformed, naive, equal, or out-of-order observation times fail closed.
    """
    if not has_valid_position(previous) or not has_valid_position(current):
        return False
    previous_hex = str(previous.get("hex") or previous.get("hex_code") or "").strip()
    current_hex = str(current.get("hex") or current.get("hex_code") or "").strip()
    if not re.fullmatch(r"[0-9A-Fa-f]{6}", previous_hex) or not re.fullmatch(r"[0-9A-Fa-f]{6}", current_hex):
        return False
    if previous_hex.lower() != current_hex.lower():
        return False
    previous_time = _observed_at(previous)
    current_time = _observed_at(current)
    if previous_time is None or current_time is None or current_time <= previous_time:
        return False
    prev_flag, cur_flag = previous.get("india_geometry_verified"), current.get("india_geometry_verified")
    if prev_flag is None and cur_flag is None:
        # No ingestion-supplied flags (production rows never carry them, so this exception could not
        # fire): verify both positions against India's official outline instead.
        try:
            from .india_geo import is_inside_india
        except ImportError:
            from india_geo import is_inside_india
        return (not is_inside_india(previous.get("lat"), previous.get("lon"))
                and is_inside_india(current.get("lat"), current.get("lon")))
    if prev_flag is not True or cur_flag is not True:
        return False
    return (
        previous.get("india_geometry_status") == "outside"
        and current.get("india_geometry_status") == "inside"
    )


# ── Trust model for the military boundary rules (MIL-001/002/003) ──────────────────────────────
# The rules alert only on facts that were not guessed:
#   category  : 'feed'          the data source itself says Military (feed flag / feed type code /
#                               FR24 classification), or
#               'registry'      stage-1 match in the master registry whose category is Military
#               'user_verified' an operator verified the registry row
#   country   : 'feed'          the data source supplied the registration country
#               'registry'      stage-1 master-registry match (previously seen, not predicted)
#               'user_verified' an operator verified the country (may be 'Unknown' on purpose)
# Anything else (hex-block guess, registration prefix, callsign, owner keywords, kinematics) is
# 'predicted'/'inferred' and never raises a MIL alert.
TRUSTED_SOURCES = frozenset({"feed", "registry", "user_verified"})


def trusted_military(record: dict | None) -> bool:
    """True only when 'Military' came from the data source, a stage-1 registry match or an operator."""
    if not isinstance(record, dict):
        return False
    if str(record.get("category_source") or "").lower() not in TRUSTED_SOURCES:
        return False
    cat = str(record.get("aircraft_category") or record.get("category") or "").strip().lower()
    return cat == "military"


def trusted_country(record: dict | None) -> str | None:
    """Registration country from a trusted source, else None.

    None covers: predicted/inferred country, no country, and an operator-verified 'Unknown'.
    """
    if not isinstance(record, dict):
        return None
    if str(record.get("country_source") or "").lower() not in TRUSTED_SOURCES:
        return None
    raw = re.sub(r"\s*[\(\[]\s*(predicted|inferred)\s*[\)\]]", "", str(record.get("reg_country") or ""), flags=re.I).strip()
    if raw.lower() in _UNKNOWN_COUNTRIES:
        return None
    if raw.lower() in {"in", "ind", "india"}:
        return "India"
    return raw


def is_india_hex_or_reg(record: dict | None) -> bool:
    """Positive Indian evidence only: VT- registration or an India-allocated ICAO hex (800000-83FFFF)."""
    if not isinstance(record, dict):
        return False
    registration = str(record.get("registration") or record.get("reg") or "").strip().upper()
    if re.fullmatch(r"VT-?[A-Z]{3}", registration):
        return True
    hex_code = str(record.get("hex") or record.get("hex_code") or "").strip()
    return bool(re.fullmatch(r"[0-9A-Fa-f]{6}", hex_code)) and 0x800000 <= int(hex_code, 16) <= 0x83FFFF


# ── Registry corroboration (stage-1 hardening) ──────────────────────────────────────────────────
# The master registry holds rows that earlier heuristics learned (118k 'system' Military rows) and
# rows keyed by FR24's synthetic 8-character radar ids. A stage-1 registry value is therefore only
# believed when it is independently consistent:
#   * the key is a real 24-bit ICAO address (6 hex digits), and
#   * the registry country agrees with the ICAO hex-block allocation of that address.
_COUNTRY_ALIASES = {
    "turkiye": "turkey", "unitedstatesofamerica": "united states", "usa": "united states",
    "peoplesrepublicofchina": "china", "prchina": "china", "burma": "myanmar",
    "islamicrepublicofiran": "iran", "iranislamicrepublicof": "iran", "russianfederation": "russia",
    "republicofkorea": "south korea", "korearepublicof": "south korea",
}
_country_lookup_mod = None


def _norm_country(name) -> str:
    import unicodedata
    folded = unicodedata.normalize("NFKD", str(name or "")).encode("ascii", "ignore").decode()
    s = re.sub(r"[^a-z]", "", folded.lower())
    return _COUNTRY_ALIASES.get(s, s)


def valid_icao_hex(hex_code) -> bool:
    """A real Mode-S address: exactly 6 hex digits (FR24 radar ids are 8 and must never be trusted)."""
    return bool(re.fullmatch(r"[0-9A-Fa-f]{6}", str(hex_code or "").strip()))


_country_lookup_lock = __import__("threading").Lock()


def _hex_block_country(hex_code):
    """ICAO hex-block country. Loaded once under a lock: build_record runs on 5 threads, and publishing the
    module before exec_module finished let a second thread see a half-initialised module."""
    global _country_lookup_mod
    if _country_lookup_mod is None:
        with _country_lookup_lock:
            if _country_lookup_mod is None:
                import importlib.util
                import os
                path = os.path.join(os.path.dirname(os.path.abspath(__file__)), "ingestor", "country_lookup.py")
                spec = importlib.util.spec_from_file_location("_mil_country_lookup", path)
                mod = importlib.util.module_from_spec(spec)
                spec.loader.exec_module(mod)
                _country_lookup_mod = mod
    return _country_lookup_mod.get_country_from_hex(str(hex_code or "").strip())


def registry_country_corroborated(hex_code, registry_country) -> bool:
    """True when a stage-1 registry country is backed by the ICAO hex-block allocation."""
    if not valid_icao_hex(hex_code) or str(registry_country or "").strip().lower() in _UNKNOWN_COUNTRIES:
        return False
    block = _hex_block_country(hex_code)
    return bool(block) and _norm_country(block) == _norm_country(registry_country)


# ICAO type codes that are TRUSTED evidence of a military aircraft. The ingestor's classification table
# (_CLS_MILITARY) also lists dual-use types for display purposes; those are deliberately absent here
# because civil operators fly them (AS350/EC145 helicopters, L-410, An-24/26/32/12/72, CN-235, BAe 146,
# S-269, Gazelle, Super Puma, Mi-8, Huey, OH-58, Lynx, light trainers such as L-39/T-6/PC-7/PC-9/G115).
MIL_TRUST_TYPES = frozenset({
    # fighters / attack
    "F15", "F16", "F18", "F22", "F35", "F35A", "F35B", "F35C", "F117", "EUFI", "GRIF", "RFAL", "SU27", "SU30", "SU35",
    "MIG29", "MIG31", "J10", "M2000", "TORNA", "TOR", "JF17", "SB39", "AMX", "A10",
    # tankers
    "KC46", "KC135", "K35R", "KC10", "MRTT", "IL78",
    # ISR / AEW
    "P8", "P3", "E3TF", "E8", "E7", "E737", "RC135", "U2", "EP3", "NIMROD", "Q9",
    # military transports
    "A400", "C17", "C130", "C30J", "C27J", "C5M", "C5", "IL76", "AN124", "C2", "V22", "C160", "C30", "Y20",
    # military helicopters
    "AH64", "H64", "UH60", "H60", "CH47", "H47", "CH53", "H53", "SH60", "MH60", "NH90", "AW101", "EH10", "EC725",
    "HH60", "AH1", "MI24", "MI28", "KA52", "TIGR", "CH60", "CH7A", "UH72",
})
