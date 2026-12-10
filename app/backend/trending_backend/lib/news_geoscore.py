"""Where is an article about? - the country of an article from the GDELT fields we already read (no new source, nothing written outside our tables).

GDELT gives two things per article:
  * the EVENT location (`gdelt.action_*`): one point, present for ~37 % of articles, sometimes the wrong event;
  * every place MENTIONED in the text (`gkg.locations_*`): one entry per mention (so the counts say what the article is about), ~64 % of articles.
Both carry FIPS 10-4 country codes - NOT ISO. (Before this module the code was read as ISO whenever it happened to be a valid ISO code, so China
(CH) became Switzerland, Nigeria (NI) Nicaragua, Australia (AS) American Samoa, Germany (GM) Gambia ...)

Per article every country gets a score:
    each mention of the country                       1.0   (a "mention" that is a demonym - "Spanish", "Australians" - counts 0.3)
    the GDELT event location                          1.5
    the country is named in the title                 3.0   (at most two countries)
The primary country is the highest score if it holds >= MIN_SHARE of the total; otherwise the article has no country (it stays reachable
through keyword search and all-country views, it is just not claimed by a country that the evidence does not support).
"""
from __future__ import annotations

import re
from collections import Counter
from typing import Optional

import pycountry

# FIPS 10-4 -> ISO 3166-1 alpha-2. Codes missing here are NOT guessed (they give no country).
_FIPS = """AF AF|AL AL|AG DZ|AQ AS|AN AD|AO AO|AV AI|AY AQ|AC AG|AR AR|AM AM|AA AW|AS AU|AU AT|AJ AZ|BF BS|BA BH|BG BD|BB BB|BO BY|BE BE|BH BZ|BN BJ|BD BM|BT BT|BL BO|BK BA|BC BW|BR BR|BX BN|BU BG|UV BF|BM MM|BY BI|CB KH|CM CM|CA CA|CV CV|CJ KY|CT CF|CD TD|CI CL|CH CN|CO CO|CN KM|CF CG|CG CD|CS CR|IV CI|HR HR|CU CU|CY CY|EZ CZ|DA DK|DJ DJ|DO DM|DR DO|TT TL|EC EC|EG EG|ES SV|EK GQ|ER ER|EN EE|ET ET|FJ FJ|FI FI|FR FR|GB GA|GA GM|GG GE|GM DE|GH GH|GR GR|GL GL|GJ GD|GT GT|GV GN|PU GW|GY GY|HA HT|HO HN|HK HK|HU HU|IC IS|IN IN|ID ID|IR IR|IZ IQ|EI IE|IS IL|IT IT|JM JM|JA JP|JO JO|KZ KZ|KE KE|KR KI|KN KP|KS KR|KV XK|KU KW|KG KG|LA LA|LG LV|LE LB|LT LS|LI LR|LY LY|LS LI|LH LT|LU LU|MC MO|MK MK|MA MG|MI MW|MY MY|MV MV|ML ML|MT MT|MR MR|MP MU|MX MX|FM FM|MD MD|MN MC|MG MN|MJ ME|MO MA|MZ MZ|WA NA|NP NP|NL NL|NZ NZ|NU NI|NG NE|NI NG|NO NO|MU OM|PK PK|PS PW|WE PS|GZ PS|PM PA|PP PG|PA PY|PE PE|RP PH|PL PL|PO PT|RQ PR|QA QA|RO RO|RS RU|RW RW|SC KN|ST LC|VC VC|WS WS|SM SM|SA SA|SG SN|RI RS|SE SC|SL SL|SN SG|LO SK|SI SI|BP SB|SO SO|SF ZA|OD SS|SP ES|CE LK|SU SD|NS SR|WZ SZ|SW SE|SZ CH|SY SY|TW TW|TI TJ|TZ TZ|TH TH|TO TG|TN TO|TD TT|TS TN|TU TR|TX TM|UG UG|UP UA|AE AE|UK GB|US US|UY UY|UZ UZ|NH VU|VE VE|VM VN|YM YE|ZA ZM|ZI ZW|CW CK|UC CW|NN SX|TL TK|SB PM|RE RE|FG GF|FP PF|GP GP|MB MQ|MF YT|NC NC|WF WF|IM IM|JE JE|GK GG|GI GI|FO FO|FK FK|CK CC|KT CX|NF NF|PC PN|SH SH|VI VG|VQ VI|GQ GU|CQ MP|RM MH|PS PW|TV TV|NR NR|KR KI|AQ AS|HM HM|BV BV|IO IO|FS TF|WI EH|SV SJ|JN SJ|VT VA"""
FIPS_TO_ISO: dict = dict(x.split() for x in _FIPS.split("|"))
ISO_TO_FIPS: dict = {}
for _f, _i in FIPS_TO_ISO.items():
    ISO_TO_FIPS.setdefault(_i, _f)
ISO_TO_FIPS["PS"] = "WE"                       # Palestine: West Bank (Gaza is GZ)


def to_iso(fips: Optional[str]) -> Optional[str]:
    c = str(fips or "").strip().upper()
    return FIPS_TO_ISO.get(c) if len(c) == 2 else None


def to_fips(iso: Optional[str]) -> Optional[str]:
    c = str(iso or "").strip().upper()
    return ISO_TO_FIPS.get(c, c if len(c) == 2 and c not in FIPS_TO_ISO else None)


W_MENTION, W_DEMONYM, W_ACTION, W_TITLE = 1.0, 0.3, 1.5, 3.0
MIN_SHARE = 0.40

# names used for countries (to tell "Spain" from "Spanish", and to find a country named in a title)
_ALIASES = {
    "US": ["united states", "united states of america", "usa", "u.s.", "america"], "GB": ["united kingdom", "britain", "great britain", "england", "scotland", "wales", "northern ireland", "u.k."],
    "RU": ["russia", "russian federation"], "KR": ["south korea", "korea"], "KP": ["north korea"], "IR": ["iran"], "SY": ["syria"], "VN": ["vietnam", "viet nam"],
    "TW": ["taiwan"], "PS": ["palestine", "west bank", "gaza", "gaza strip"], "TR": ["turkey", "türkiye", "turkiye"], "AE": ["uae", "united arab emirates"], "LA": ["laos"],
    "MD": ["moldova"], "VE": ["venezuela"], "BO": ["bolivia"], "TZ": ["tanzania"], "BN": ["brunei"], "CZ": ["czech republic", "czechia"], "MM": ["burma", "myanmar"],
    "CI": ["ivory coast", "côte d'ivoire"], "SZ": ["swaziland", "eswatini"], "TL": ["east timor", "timor-leste"], "MK": ["macedonia", "north macedonia"],
    "VA": ["vatican", "vatican city"], "CD": ["democratic republic of the congo", "dr congo", "drc"], "CG": ["republic of the congo"], "BS": ["bahamas", "the bahamas"],
    "GM": ["gambia", "the gambia"], "NL": ["netherlands", "the netherlands", "holland"], "HK": ["hong kong"], "MO": ["macau", "macao"], "XK": ["kosovo"],
}
_AMBIGUOUS = {"georgia", "jordan", "chad", "niger", "guinea", "congo", "samoa", "guam", "turkey", "mali"}     # also first names / foods / US states
_NAMES: dict = {}                   # iso -> set(lower names)
_TITLE_NAMES: dict = {}             # lower name -> iso (unambiguous ones, for titles)
for _c in pycountry.countries:
    _s = {_c.name.lower()}
    for _a in ("common_name", "official_name"):
        if getattr(_c, _a, None):
            _s.add(getattr(_c, _a).lower())
    _NAMES[_c.alpha_2] = _s
for _iso, _l in _ALIASES.items():
    _NAMES.setdefault(_iso, set()).update(_l)
for _iso, _s in _NAMES.items():
    for _n in _s:
        if len(_n) > 3 and _n not in _AMBIGUOUS and "," not in _n:
            _TITLE_NAMES.setdefault(_n, _iso)
_TITLE_RE = re.compile(r"(?<![\w])(" + "|".join(sorted((re.escape(k) for k in _TITLE_NAMES), key=len, reverse=True)) + r")(?![\w])", re.I)


def is_country_name(name: str, iso: str) -> bool:
    n = (name or "").strip().lower()
    return n in _NAMES.get(iso, ()) or any(n.startswith(x) for x in _NAMES.get(iso, ()) if len(x) > 5)


def title_countries(title: Optional[str]) -> list:
    """Countries named in a title (most frequent first, at most two)."""
    c = Counter(_TITLE_NAMES[m.lower()] for m in _TITLE_RE.findall(title or ""))
    return [k for k, _ in c.most_common(2)]


def score_article(doc: dict) -> dict:
    """-> {"scores": {iso: score}, "primary": iso | None, "share": float, "action_iso": iso | None, "place": str | None, "lat", "lon", "mentions": [iso...]}

    doc keys used: _gkg_codes / _gkg_names (one entry per mention, aligned), else mention_countries_fips (distinct); action_country_fips, action_location,
    action_lat, action_lon; title."""
    codes = doc.get("_gkg_codes") or doc.get("mention_countries_fips") or []
    names = doc.get("_gkg_names") or []
    sc: Counter = Counter()
    city_names: Counter = Counter()
    mentions: list = []
    for i, code in enumerate(codes):
        iso = to_iso(code)
        if not iso:
            continue
        nm = names[i] if i < len(names) and isinstance(names[i], str) else None
        w = W_MENTION
        if nm and "," not in nm and not is_country_name(nm, iso):
            w = W_DEMONYM                                           # "Spanish", "Australians": a nationality, not a place
        elif nm and "," in nm:
            city_names[(iso, nm)] += 1
        sc[iso] += w
        if iso not in mentions:
            mentions.append(iso)
    action_iso = to_iso(doc.get("action_country_fips"))
    if action_iso:
        sc[action_iso] += W_ACTION
    for iso in title_countries(doc.get("title")):
        sc[iso] += W_TITLE
    total = sum(sc.values())
    primary, share = None, 0.0
    if total > 0:
        primary, top = sc.most_common(1)[0]
        share = top / total
        if share < MIN_SHARE:
            primary = None
    place, lat, lon = None, None, None
    if primary:
        loc = doc.get("action_location")
        if action_iso == primary and isinstance(loc, str) and loc:
            place = loc
            try:
                lat, lon = float(doc.get("action_lat")), float(doc.get("action_lon"))
            except (TypeError, ValueError):
                lat = lon = None
        else:
            best = [(n, nm) for (iso, nm), n in city_names.items() if iso == primary]
            if best:
                place = max(best)[1]
    return {"scores": dict(sc), "primary": primary, "share": share, "action_iso": action_iso, "place": place, "lat": lat, "lon": lon, "mentions": mentions}


def scores_text(scores: dict, k: int = 3) -> Optional[str]:
    tot = sum(scores.values())
    if tot <= 0:
        return None
    return "|".join(f"{iso}:{v / tot:.2f}" for iso, v in sorted(scores.items(), key=lambda kv: -kv[1])[:k])
