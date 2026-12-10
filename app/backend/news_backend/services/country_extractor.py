"""Static country lookup + regex-based country-mention extraction.

Design notes (read before extending ``COUNTRIES``):

* Every alias is matched with ``(?<!\\w)...(?!\\w)`` (a manual, punctuation-safe
  word boundary) so "India" never matches inside "Indianapolis" and "U.S."
  never matches inside "U.S.A.".
* Aliases that look like an all-caps code ("USA", "UK", "U.S.") are matched
  *case-sensitively*. Deliberately excluded: generic ISO alpha-2 codes
  ("IN", "ID", "AT", "BE", "IS", ...) because they collide with common
  English words ("in", "id", "at", "be", "is") and would produce false
  positives in ordinary prose. Only a small, curated set of unambiguous
  all-caps codes is included.
* "America" is excluded when immediately preceded by "South ", "North ",
  "Latin ", or "Central " so those continent/region phrases are not counted
  as United States mentions. This is a heuristic, not exhaustive.
* Deliberately ambiguous with common English words/names -- Georgia (US
  state), Jordan (personal name), Chad (personal name), Turkey (bird) --
  cannot be disambiguated by regex alone. They are still included because
  they matter for geopolitical text; expect occasional false positives.
* Bare "Korea" and bare "Congo" are intentionally NOT mapped to either
  North/South Korea or either Congo, since that would be a guess.
* This covers ~70 major/geopolitically relevant countries, not the full
  ISO-3166 set of ~195. Add more entries to ``COUNTRIES`` the same way to
  extend coverage; the pattern-building and extraction code needs no changes.
"""

from __future__ import annotations

import re
from collections import defaultdict
from dataclasses import dataclass

# key -> {"name", "display_name", "lat", "lng", "aliases"}
COUNTRIES: dict[str, dict[str, object]] = {
    "united_states": {
        "name": "United States",
        "display_name": "United States of America",
        "lat": 37.0902, "lng": -95.7129,
        "aliases": ["United States", "United States of America", "America", "USA", "US", "U.S.", "U.S.A."],
    },
    "united_kingdom": {
        "name": "United Kingdom",
        "display_name": "United Kingdom of Great Britain and Northern Ireland",
        "lat": 55.3781, "lng": -3.4360,
        "aliases": ["United Kingdom", "Great Britain", "Britain", "UK"],
    },
    "china": {
        "name": "China",
        "display_name": "People's Republic of China",
        "lat": 35.8617, "lng": 104.1954,
        "aliases": ["China", "People's Republic of China", "PRC"],
    },
    "india": {
        "name": "India",
        "display_name": "Republic of India",
        "lat": 20.5937, "lng": 78.9629,
        "aliases": ["India", "Republic of India"],
    },
    "russia": {
        "name": "Russia",
        "display_name": "Russian Federation",
        "lat": 61.5240, "lng": 105.3188,
        "aliases": ["Russia", "Russian Federation"],
    },
    "france": {
        "name": "France",
        "display_name": "French Republic",
        "lat": 46.2276, "lng": 2.2137,
        "aliases": ["France", "French Republic"],
    },
    "germany": {
        "name": "Germany",
        "display_name": "Federal Republic of Germany",
        "lat": 51.1657, "lng": 10.4515,
        "aliases": ["Germany"],
    },
    "japan": {
        "name": "Japan",
        "display_name": "Japan",
        "lat": 36.2048, "lng": 138.2529,
        "aliases": ["Japan"],
    },
    "brazil": {
        "name": "Brazil",
        "display_name": "Federative Republic of Brazil",
        "lat": -14.2350, "lng": -51.9253,
        "aliases": ["Brazil"],
    },
    "canada": {
        "name": "Canada",
        "display_name": "Canada",
        "lat": 56.1304, "lng": -106.3468,
        "aliases": ["Canada"],
    },
    "australia": {
        "name": "Australia",
        "display_name": "Commonwealth of Australia",
        "lat": -25.2744, "lng": 133.7751,
        "aliases": ["Australia"],
    },
    "south_korea": {
        "name": "South Korea",
        "display_name": "Republic of Korea",
        "lat": 35.9078, "lng": 127.7669,
        "aliases": ["South Korea", "Republic of Korea", "ROK"],
    },
    "north_korea": {
        "name": "North Korea",
        "display_name": "Democratic People's Republic of Korea",
        "lat": 40.3399, "lng": 127.5101,
        "aliases": ["North Korea", "DPRK"],
    },
    "italy": {
        "name": "Italy",
        "display_name": "Italian Republic",
        "lat": 41.8719, "lng": 12.5674,
        "aliases": ["Italy"],
    },
    "spain": {
        "name": "Spain",
        "display_name": "Kingdom of Spain",
        "lat": 40.4637, "lng": -3.7492,
        "aliases": ["Spain"],
    },
    "mexico": {
        "name": "Mexico",
        "display_name": "United Mexican States",
        "lat": 23.6345, "lng": -102.5528,
        "aliases": ["Mexico"],
    },
    "indonesia": {
        "name": "Indonesia",
        "display_name": "Republic of Indonesia",
        "lat": -0.7893, "lng": 113.9213,
        "aliases": ["Indonesia"],
    },
    "saudi_arabia": {
        "name": "Saudi Arabia",
        "display_name": "Kingdom of Saudi Arabia",
        "lat": 23.8859, "lng": 45.0792,
        "aliases": ["Saudi Arabia", "Saudi", "KSA"],
    },
    "turkey": {
        "name": "Turkey",
        "display_name": "Republic of Türkiye",
        "lat": 38.9637, "lng": 35.2433,
        "aliases": ["Turkey", "Türkiye", "Turkiye"],
    },
    "switzerland": {
        "name": "Switzerland",
        "display_name": "Swiss Confederation",
        "lat": 46.8182, "lng": 8.2275,
        "aliases": ["Switzerland"],
    },
    "netherlands": {
        "name": "Netherlands",
        "display_name": "Kingdom of the Netherlands",
        "lat": 52.1326, "lng": 5.2913,
        "aliases": ["Netherlands", "The Netherlands", "Holland"],
    },
    "poland": {
        "name": "Poland",
        "display_name": "Republic of Poland",
        "lat": 51.9194, "lng": 19.1451,
        "aliases": ["Poland"],
    },
    "belgium": {
        "name": "Belgium",
        "display_name": "Kingdom of Belgium",
        "lat": 50.5039, "lng": 4.4699,
        "aliases": ["Belgium"],
    },
    "sweden": {
        "name": "Sweden",
        "display_name": "Kingdom of Sweden",
        "lat": 60.1282, "lng": 18.6435,
        "aliases": ["Sweden"],
    },
    "argentina": {
        "name": "Argentina",
        "display_name": "Argentine Republic",
        "lat": -38.4161, "lng": -63.6167,
        "aliases": ["Argentina"],
    },
    "norway": {
        "name": "Norway",
        "display_name": "Kingdom of Norway",
        "lat": 60.4720, "lng": 8.4689,
        "aliases": ["Norway"],
    },
    "austria": {
        "name": "Austria",
        "display_name": "Republic of Austria",
        "lat": 47.5162, "lng": 14.5501,
        "aliases": ["Austria"],
    },
    "uae": {
        "name": "United Arab Emirates",
        "display_name": "United Arab Emirates",
        "lat": 23.4241, "lng": 53.8478,
        "aliases": ["United Arab Emirates", "UAE"],
    },
    "israel": {
        "name": "Israel",
        "display_name": "State of Israel",
        "lat": 31.0461, "lng": 34.8516,
        "aliases": ["Israel"],
    },
    "ireland": {
        "name": "Ireland",
        "display_name": "Republic of Ireland",
        "lat": 53.1424, "lng": -7.6921,
        "aliases": ["Ireland"],
    },
    "singapore": {
        "name": "Singapore",
        "display_name": "Republic of Singapore",
        "lat": 1.3521, "lng": 103.8198,
        "aliases": ["Singapore"],
    },
    "malaysia": {
        "name": "Malaysia",
        "display_name": "Malaysia",
        "lat": 4.2105, "lng": 101.9758,
        "aliases": ["Malaysia"],
    },
    "thailand": {
        "name": "Thailand",
        "display_name": "Kingdom of Thailand",
        "lat": 15.8700, "lng": 100.9925,
        "aliases": ["Thailand"],
    },
    "vietnam": {
        "name": "Vietnam",
        "display_name": "Socialist Republic of Vietnam",
        "lat": 14.0583, "lng": 108.2772,
        "aliases": ["Vietnam", "Viet Nam"],
    },
    "philippines": {
        "name": "Philippines",
        "display_name": "Republic of the Philippines",
        "lat": 12.8797, "lng": 121.7740,
        "aliases": ["Philippines", "The Philippines"],
    },
    "pakistan": {
        "name": "Pakistan",
        "display_name": "Islamic Republic of Pakistan",
        "lat": 30.3753, "lng": 69.3451,
        "aliases": ["Pakistan"],
    },
    "bangladesh": {
        "name": "Bangladesh",
        "display_name": "People's Republic of Bangladesh",
        "lat": 23.6850, "lng": 90.3563,
        "aliases": ["Bangladesh"],
    },
    "sri_lanka": {
        "name": "Sri Lanka",
        "display_name": "Democratic Socialist Republic of Sri Lanka",
        "lat": 7.8731, "lng": 80.7718,
        "aliases": ["Sri Lanka"],
    },
    "nepal": {
        "name": "Nepal",
        "display_name": "Federal Democratic Republic of Nepal",
        "lat": 28.3949, "lng": 84.1240,
        "aliases": ["Nepal"],
    },
    "bhutan": {
        "name": "Bhutan",
        "display_name": "Kingdom of Bhutan",
        "lat": 27.5142, "lng": 90.4336,
        "aliases": ["Bhutan"],
    },
    "myanmar": {
        "name": "Myanmar",
        "display_name": "Republic of the Union of Myanmar",
        "lat": 21.9162, "lng": 95.9560,
        "aliases": ["Myanmar", "Burma"],
    },
    "afghanistan": {
        "name": "Afghanistan",
        "display_name": "Islamic Emirate of Afghanistan",
        "lat": 33.9391, "lng": 67.7100,
        "aliases": ["Afghanistan"],
    },
    "iran": {
        "name": "Iran",
        "display_name": "Islamic Republic of Iran",
        "lat": 32.4279, "lng": 53.6880,
        "aliases": ["Iran"],
    },
    "iraq": {
        "name": "Iraq",
        "display_name": "Republic of Iraq",
        "lat": 33.2232, "lng": 43.6793,
        "aliases": ["Iraq"],
    },
    "syria": {
        "name": "Syria",
        "display_name": "Syrian Arab Republic",
        "lat": 34.8021, "lng": 38.9968,
        "aliases": ["Syria"],
    },
    "egypt": {
        "name": "Egypt",
        "display_name": "Arab Republic of Egypt",
        "lat": 26.8206, "lng": 30.8025,
        "aliases": ["Egypt"],
    },
    "south_africa": {
        "name": "South Africa",
        "display_name": "Republic of South Africa",
        "lat": -30.5595, "lng": 22.9375,
        "aliases": ["South Africa"],
    },
    "nigeria": {
        "name": "Nigeria",
        "display_name": "Federal Republic of Nigeria",
        "lat": 9.0820, "lng": 8.6753,
        "aliases": ["Nigeria"],
    },
    "kenya": {
        "name": "Kenya",
        "display_name": "Republic of Kenya",
        "lat": -0.0236, "lng": 37.9062,
        "aliases": ["Kenya"],
    },
    "ethiopia": {
        "name": "Ethiopia",
        "display_name": "Federal Democratic Republic of Ethiopia",
        "lat": 9.1450, "lng": 40.4897,
        "aliases": ["Ethiopia"],
    },
    "ukraine": {
        "name": "Ukraine",
        "display_name": "Ukraine",
        "lat": 48.3794, "lng": 31.1656,
        "aliases": ["Ukraine"],
    },
    "portugal": {
        "name": "Portugal",
        "display_name": "Portuguese Republic",
        "lat": 39.3999, "lng": -8.2245,
        "aliases": ["Portugal"],
    },
    "greece": {
        "name": "Greece",
        "display_name": "Hellenic Republic",
        "lat": 39.0742, "lng": 21.8243,
        "aliases": ["Greece"],
    },
    "denmark": {
        "name": "Denmark",
        "display_name": "Kingdom of Denmark",
        "lat": 56.2639, "lng": 9.5018,
        "aliases": ["Denmark"],
    },
    "finland": {
        "name": "Finland",
        "display_name": "Republic of Finland",
        "lat": 61.9241, "lng": 25.7482,
        "aliases": ["Finland"],
    },
    "new_zealand": {
        "name": "New Zealand",
        "display_name": "New Zealand",
        "lat": -40.9006, "lng": 174.8860,
        "aliases": ["New Zealand"],
    },
    "qatar": {
        "name": "Qatar",
        "display_name": "State of Qatar",
        "lat": 25.3548, "lng": 51.1839,
        "aliases": ["Qatar"],
    },
    "kuwait": {
        "name": "Kuwait",
        "display_name": "State of Kuwait",
        "lat": 29.3117, "lng": 47.4818,
        "aliases": ["Kuwait"],
    },
    "oman": {
        "name": "Oman",
        "display_name": "Sultanate of Oman",
        "lat": 21.4735, "lng": 55.9754,
        "aliases": ["Oman"],
    },
    "jordan": {
        "name": "Jordan",
        "display_name": "Hashemite Kingdom of Jordan",
        "lat": 30.5852, "lng": 36.2384,
        "aliases": ["Jordan"],
    },
    "lebanon": {
        "name": "Lebanon",
        "display_name": "Lebanese Republic",
        "lat": 33.8547, "lng": 35.8623,
        "aliases": ["Lebanon"],
    },
    "yemen": {
        "name": "Yemen",
        "display_name": "Republic of Yemen",
        "lat": 15.5527, "lng": 48.5164,
        "aliases": ["Yemen"],
    },
    "libya": {
        "name": "Libya",
        "display_name": "State of Libya",
        "lat": 26.3351, "lng": 17.2283,
        "aliases": ["Libya"],
    },
    "algeria": {
        "name": "Algeria",
        "display_name": "People's Democratic Republic of Algeria",
        "lat": 28.0339, "lng": 1.6596,
        "aliases": ["Algeria"],
    },
    "morocco": {
        "name": "Morocco",
        "display_name": "Kingdom of Morocco",
        "lat": 31.7917, "lng": -7.0926,
        "aliases": ["Morocco"],
    },
    "tunisia": {
        "name": "Tunisia",
        "display_name": "Republic of Tunisia",
        "lat": 33.8869, "lng": 9.5375,
        "aliases": ["Tunisia"],
    },
    "sudan": {
        "name": "Sudan",
        "display_name": "Republic of the Sudan",
        "lat": 12.8628, "lng": 30.2176,
        "aliases": ["Sudan"],
    },
    "colombia": {
        "name": "Colombia",
        "display_name": "Republic of Colombia",
        "lat": 4.5709, "lng": -74.2973,
        "aliases": ["Colombia"],
    },
    "chile": {
        "name": "Chile",
        "display_name": "Republic of Chile",
        "lat": -35.6751, "lng": -71.5430,
        "aliases": ["Chile"],
    },
    "peru": {
        "name": "Peru",
        "display_name": "Republic of Peru",
        "lat": -9.1900, "lng": -75.0152,
        "aliases": ["Peru"],
    },
    "venezuela": {
        "name": "Venezuela",
        "display_name": "Bolivarian Republic of Venezuela",
        "lat": 6.4238, "lng": -66.5897,
        "aliases": ["Venezuela"],
    },
    "cuba": {
        "name": "Cuba",
        "display_name": "Republic of Cuba",
        "lat": 21.5218, "lng": -77.7812,
        "aliases": ["Cuba"],
    },
    "taiwan": {
        "name": "Taiwan",
        "display_name": "Taiwan",
        "lat": 23.6978, "lng": 120.9605,
        "aliases": ["Taiwan", "Chinese Taipei"],
    },
    "kazakhstan": {
        "name": "Kazakhstan",
        "display_name": "Republic of Kazakhstan",
        "lat": 48.0196, "lng": 66.9237,
        "aliases": ["Kazakhstan"],
    },
    "uzbekistan": {
        "name": "Uzbekistan",
        "display_name": "Republic of Uzbekistan",
        "lat": 41.3775, "lng": 64.5853,
        "aliases": ["Uzbekistan"],
    },
    "georgia": {
        "name": "Georgia",
        "display_name": "Georgia",
        "lat": 42.3154, "lng": 43.3569,
        "aliases": ["Georgia"],
    },
    "armenia": {
        "name": "Armenia",
        "display_name": "Republic of Armenia",
        "lat": 40.0691, "lng": 45.0382,
        "aliases": ["Armenia"],
    },
    "azerbaijan": {
        "name": "Azerbaijan",
        "display_name": "Republic of Azerbaijan",
        "lat": 40.1431, "lng": 47.5769,
        "aliases": ["Azerbaijan"],
    },
    "maldives": {
        "name": "Maldives",
        "display_name": "Republic of Maldives",
        "lat": 3.2028, "lng": 73.2207,
        "aliases": ["Maldives"],
    },
    "dr_congo": {
        "name": "Democratic Republic of the Congo",
        "display_name": "Democratic Republic of the Congo",
        "lat": -4.0383, "lng": 21.7587,
        "aliases": ["Democratic Republic of the Congo", "Democratic Republic of Congo", "DR Congo", "DRC"],
    },
    "congo_republic": {
        "name": "Republic of the Congo",
        "display_name": "Republic of the Congo",
        "lat": -0.2280, "lng": 15.8277,
        "aliases": ["Republic of the Congo", "Congo-Brazzaville"],
    },
    "chad": {
        "name": "Chad",
        "display_name": "Republic of Chad",
        "lat": 15.4542, "lng": 18.7322,
        "aliases": ["Chad"],
    },
    "somalia": {
        "name": "Somalia",
        "display_name": "Federal Republic of Somalia",
        "lat": 5.1521, "lng": 46.1996,
        "aliases": ["Somalia"],
    },
    "bahrain": {
        "name": "Bahrain",
        "display_name": "Kingdom of Bahrain",
        "lat": 25.9304, "lng": 50.6378,
        "aliases": ["Bahrain"],
    },
}

# 2-6 char, all-caps/dotted "code-like" alias -> matched case-sensitively so
# it cannot collide with lowercase common English words ("us", "is", "at" ...).
_CODE_LIKE = re.compile(r"^[A-Z][A-Z.]{1,5}$")

# "America" is excluded when it is really "<region> America" (a continent
# reference), not the United States.
_AMERICA_EXCLUDE_PREFIXES = ("South ", "North ", "Latin ", "Central ")


def _compile_alias_pattern(alias: str, *, case_sensitive: bool) -> re.Pattern[str]:
    flags = 0 if case_sensitive else re.IGNORECASE
    escaped = re.escape(alias)
    prefix_guard = ""
    if alias.casefold() == "america":
        prefix_guard = "".join(f"(?<!{re.escape(prefix)})" for prefix in _AMERICA_EXCLUDE_PREFIXES)
    # (?<!\w) / (?!\w) behave like \b but also work correctly at the edges of
    # punctuated aliases such as "U.S." (a plain trailing \b would not fire
    # right after a non-word "." character).
    pattern = rf"{prefix_guard}(?<!\w){escaped}(?!\w)"
    return re.compile(pattern, flags)


_ALIAS_PATTERNS: list[tuple[re.Pattern[str], str]] = [
    (_compile_alias_pattern(alias, case_sensitive=bool(_CODE_LIKE.match(alias))), key)
    for key, entry in COUNTRIES.items()
    for alias in entry["aliases"]  # type: ignore[union-attr]
]


def _merge_spans(spans: list[tuple[int, int]]) -> list[tuple[int, int]]:
    """Merge overlapping/touching spans so one physical mention counts once
    even if several aliases of the same country match the same text
    (e.g. "United States of America" also contains "United States" and
    "America")."""
    if not spans:
        return []
    ordered = sorted(spans)
    merged = [ordered[0]]
    for start, end in ordered[1:]:
        last_start, last_end = merged[-1]
        if start < last_end:
            merged[-1] = (last_start, max(last_end, end))
        else:
            merged.append((start, end))
    return merged


@dataclass(frozen=True)
class CountryMention:
    name: str
    display_name: str
    lat: float
    lng: float
    mention_count: int


def extract_countries(text: str) -> list[CountryMention]:
    """Return every distinct country mentioned in ``text``, most-mentioned first.

    Deduplicated per country: repeated mentions of the same country roll up
    into one entry with an accurate ``mention_count``. Returns an empty list
    for blank input or text with no recognized country names -- never raises
    on unmatched text.
    """
    if not isinstance(text, str) or not text.strip():
        return []
    spans_by_country: dict[str, list[tuple[int, int]]] = defaultdict(list)
    for pattern, key in _ALIAS_PATTERNS:
        for match in pattern.finditer(text):
            spans_by_country[key].append((match.start(), match.end()))

    mentions: list[CountryMention] = []
    for key, spans in spans_by_country.items():
        merged = _merge_spans(spans)
        if not merged:
            continue
        entry = COUNTRIES[key]
        mentions.append(
            CountryMention(
                name=entry["name"],  # type: ignore[arg-type]
                display_name=entry["display_name"],  # type: ignore[arg-type]
                lat=entry["lat"],  # type: ignore[arg-type]
                lng=entry["lng"],  # type: ignore[arg-type]
                mention_count=len(merged),
            )
        )
    mentions.sort(key=lambda mention: (-mention.mention_count, mention.name))
    return mentions
