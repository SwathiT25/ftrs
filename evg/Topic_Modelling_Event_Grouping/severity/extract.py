"""Rule-based extraction of severity evidence from an item/event: casualty counts, money (USD), tariff %, crowd/force/area sizes, weapon class,
action ladder, certainty mode, actor salience, critical-target and location flags. No model training. Optional M2 dynamic entities (norm/dynamic.py) are merged in.

All parsers return plain numbers/flags in `info` (dict); factor functions in factors.py turn them into [0,1] scaled factors."""
import re, json, math, sys, pathlib
sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))

# ------------------------------------------------------------------ numbers
_W = {"one": 1, "two": 2, "three": 3, "four": 4, "five": 5, "six": 6, "seven": 7, "eight": 8, "nine": 9, "ten": 10, "eleven": 11, "twelve": 12, "thirteen": 13,
      "fourteen": 14, "fifteen": 15, "sixteen": 16, "seventeen": 17, "eighteen": 18, "nineteen": 19, "twenty": 20, "thirty": 30, "forty": 40, "fifty": 50, "sixty": 60,
      "seventy": 70, "eighty": 80, "ninety": 90, "a dozen": 12, "dozen": 12, "dozens": 36, "scores": 60, "score": 60, "hundreds": 300, "hundred": 100,
      "thousands": 3000, "several": 4, "a couple of": 2, "a few": 3, "a handful of": 4, "nearly a dozen": 11}
_MULT = {"million": 1e6, "billion": 1e9, "trillion": 1e12, "thousand": 1e3, "k": 1e3, "lakh": 1e5, "crore": 1e7, "bn": 1e9, "m": 1e6}
_TENS = "twenty|thirty|forty|fifty|sixty|seventy|eighty|ninety"
_ONES = "one|two|three|four|five|six|seven|eight|nine"
NUM = (r"(?:(?:\d{1,3}(?:,\d{3})+|\d+(?:\.\d+)?)(?:\s?(?:million|billion|trillion|thousand|lakh|crore|k)\b)?|a dozen|nearly a dozen|dozens|scores|hundreds|thousands|several|a couple of|a few|a handful of"
       rf"|(?:{_TENS})(?:[- ](?:{_ONES}))?|eleven|twelve|thirteen|fourteen|fifteen|sixteen|seventeen|eighteen|nineteen|ten|{_ONES})")


def parse_num(s):
    s = s.strip().lower()
    if s in _W:
        return float(_W[s])
    m = re.fullmatch(r"(\d{1,3}(?:,\d{3})+|\d+(?:\.\d+)?)(?:\s?(million|billion|trillion|thousand|lakh|crore|k))?", s)
    if m:
        v = float(m.group(1).replace(",", ""))
        return v * _MULT.get(m.group(2), 1)
    m = re.fullmatch(rf"({_TENS})[- ]({_ONES})", s)
    if m:
        return float(_W[m.group(1)] + _W[m.group(2)])
    return None


_HEDGE = r"(?:at least |nearly |about |around |over |more than |up to |some |an estimated |estimated |almost |roughly )?"
_CATS = {
    "killed": r"(?:killed|dead|died|deaths?|fatalit(?:y|ies)|lives|slain|murdered|massacred|perished|shot dead|lost (?:their )?lives)",
    "injured": r"(?:injured|wounded|hurt|injuries|hospitali[sz]ed|casualties)",
    "missing": r"(?:missing|unaccounted for)",
    "arrested": r"(?:arrested|detained|apprehended|taken into custody|nabbed|held)",
    "displaced": r"(?:displaced|homeless|evacuated|fled|refugees|uprooted|rendered homeless)",
    "affected": r"(?:affected|in need of|stranded|impacted|without (?:power|electricity|water|shelter))",
    "kidnapped": r"(?:kidnapped|abducted|taken hostage|hostages|held hostage)",
}
_YEAR_OLD = re.compile(r"\b(?:in|since|during|back in|of|from|by)\s+((?:19|20)\d\d)\b", re.I)


def _sentences(text):
    return [s for s in re.split(r"(?<=[.!?])\s+|\n+", text) if s.strip()]


def counts(text, ref_year=None):
    """-> dict(killed, injured, missing, arrested, displaced, affected, kidnapped) = max number reported in one sentence (not summed, to avoid double counting).
    Sentences that set a count in an older year ('in 2014, ... killed 200') are skipped."""
    years = [int(y) for y in re.findall(r"\b((?:19|20)\d\d)\b", text)]
    ref_year = ref_year or (max(years) if years else 2026)
    out = {k: 0.0 for k in _CATS}
    for sent in _sentences(text):
        ys = [int(m.group(1)) for m in _YEAR_OLD.finditer(sent)]
        if ys and min(ys) < ref_year - 0 and not re.search(r"\btoll\b", sent, re.I):
            continue
        low = sent.lower()
        for cat, verb in _CATS.items():
            if cat not in low and not re.search(verb, low):
                pass
            for m in re.finditer(rf"\b({NUM})\s+(?:[\w\-']+\s+){{0,3}}?(?:were |was |have been |has been |been |are |is |being )?{verb}\b", low):
                v = parse_num(m.group(1))
                if v is not None and v < 5e7:
                    out[cat] = max(out[cat], v)
            for m in re.finditer(rf"\b{verb}\s+{_HEDGE}({NUM})\b(?!\s*(?:%|percent|years?|days?|hours?|am|pm))", low):
                v = parse_num(m.group(1))
                if v is not None and v < 5e7:
                    out[cat] = max(out[cat], v)
        for cat in ("killed", "injured", "kidnapped", "arrested"):
            if re.search(rf"\b(?:a|an|one)\s+(?:[\w\-']+\s+){{0,3}}?(?:was|were|been|is)\s+{_CATS[cat]}\b", low) and out[cat] < 1:
                out[cat] = 1.0
        for m in re.finditer(rf"death toll[^.]{{0,60}}?(?:to|at|of|reached|climbed to|rose to|stands at)\s+{_HEDGE}({NUM})", low):
            v = parse_num(m.group(1))
            if v is not None:
                out["killed"] = max(out["killed"], v)
    return out


# ------------------------------------------------------------------ money (USD)
FX = {"$": 1.0, "us$": 1.0, "u.s.$": 1.0, "usd": 1.0, "dollars": 1.0, "c$": 0.73, "cad": 0.73, "a$": 0.65, "aud": 0.65, "€": 1.08, "eur": 1.08, "euros": 1.08, "£": 1.27, "gbp": 1.27,
      "pounds": 1.27, "¥": 0.0067, "jpy": 0.0067, "yen": 0.0067, "rs": 0.012, "rs.": 0.012, "₹": 0.012, "inr": 0.012, "rupees": 0.012, "pkr": 0.0036, "bdt": 0.0083, "tk": 0.0083,
      "taka": 0.0083, "cny": 0.14, "rmb": 0.14, "yuan": 0.14, "rupiah": 0.000064, "rubles": 0.011}
_CUR = r"(?:US\$|U\.S\.\$|C\$|A\$|\$|€|£|¥|Rs\.?|₹|BDT|Tk\.?|USD|EUR|GBP|CAD|AUD|INR|PKR|CNY|RMB)"
_MN = r"(?:million|billion|trillion|thousand|lakh|crore|bn|m|k)"


def money_usd(text):
    best = 0.0
    for m in re.finditer(rf"({_CUR})\s?(\d[\d,]*(?:\.\d+)?)\s?({_MN})?\b", text):
        v = float(m.group(2).replace(",", "")) * _MULT.get((m.group(3) or "").lower(), 1) * FX.get(m.group(1).lower(), 1.0)
        best = max(best, v)
    for m in re.finditer(r"(\d[\d,]*(?:\.\d+)?)\s?(million|billion|trillion|lakh|crore)?\s?(dollars|euros|pounds|rupees|yuan|taka|yen|rubles)\b", text, re.I):
        v = float(m.group(1).replace(",", "")) * _MULT.get((m.group(2) or "").lower(), 1) * FX.get(m.group(3).lower(), 1.0)
        best = max(best, v)
    return best


def tariff_pct(text):
    v = 0.0
    for m in re.finditer(r"(\d{1,3}(?:\.\d+)?)\s?(?:%|percent|per cent)\s+(?:\w+\s){0,2}?(?:tariffs?|duty|duties|levy|levies|import tax)", text, re.I):
        v = max(v, float(m.group(1)))
    for m in re.finditer(r"(?:tariffs?|duty|duties|levy)\s+(?:of|at|to)\s+(\d{1,3}(?:\.\d+)?)\s?(?:%|percent|per cent)", text, re.I):
        v = max(v, float(m.group(1)))
    return v


def sanction_targets(text):
    n = 0.0
    for m in re.finditer(rf"sanction\w*\s+(?:on|against)\s+(?:\w+\s){{0,2}}?({NUM})\s+(?:individuals|entities|companies|firms|officials|vessels|banks|persons|people|organi[sz]ations)", text, re.I):
        n = max(n, parse_num(m.group(1)) or 0)
    for m in re.finditer(rf"({NUM})\s+(?:\w+\s){{0,2}}?(?:individuals|entities|companies|firms|officials|vessels|banks|persons)\s+(?:were |been |was )?(?:sanctioned|designated|blacklisted)", text, re.I):
        n = max(n, parse_num(m.group(1)) or 0)
    return n


def sizes(text):
    """crowd, troops, platforms, area_km2, records (data scale), outage_hours"""
    low = text.lower()
    crowd = troops = platforms = area = records = hours = 0.0
    for m in re.finditer(rf"\b({NUM})\s+(?:\w+\s){{0,2}}?(?:protesters|demonstrators|marchers|supporters|people (?:took to|gathered|rallied|marched|protested))", low):
        crowd = max(crowd, parse_num(m.group(1)) or 0)
    for m in re.finditer(rf"(?:crowd|rally|march|protest|demonstration)s?\s+(?:of|with|attended by|drew)\s+{_HEDGE}({NUM})", low):
        crowd = max(crowd, parse_num(m.group(1)) or 0)
    for m in re.finditer(rf"\b({NUM})\s+(?:\w+\s){{0,2}}?(?:troops|soldiers|personnel|sailors|airmen|marines|servicemen|service members|police(?:men)? officers|security personnel)\b", low):
        troops = max(troops, parse_num(m.group(1)) or 0)
    for m in re.finditer(rf"\b({NUM})\s+(?:\w+\s){{0,2}}?(?:warships|ships|vessels|aircraft|jets|fighter jets|tanks|submarines|drones|missiles|helicopters)\b", low):
        platforms = max(platforms, parse_num(m.group(1)) or 0)
    for m in re.finditer(rf"\b({NUM})\s*(sq\.? ?km|square kilomet(?:er|re)s|km2|km²|hectares|acres|square miles)", low):
        v = parse_num(m.group(1)) or 0
        u = m.group(2)
        area = max(area, v * (0.01 if u.startswith("hect") else 0.004047 if u.startswith("acre") else 2.59 if "mile" in u else 1.0))
    for m in re.finditer(rf"\b({NUM})\s+(?:\w+\s){{0,2}}?(?:records|users|customers|accounts|passwords|patients|subscribers|devices|individuals|files)\b", low):
        records = max(records, parse_num(m.group(1)) or 0)
    for m in re.finditer(r"\b(\d+(?:\.\d+)?)[- ]?(hours?|days?|weeks?|months?)\b", low):
        near = low[max(0, m.start() - 60):m.end() + 60]
        if re.search(r"outage|offline|down\b|disrupt|shut ?down|suspend|closed|closure|blockade|halted|restor|stranded|curfew", near):
            hours = max(hours, float(m.group(1)) * {"h": 1, "d": 24, "w": 168, "m": 720}[m.group(2)[0]])
    return {"crowd": crowd, "troops": troops, "platforms": platforms, "area_km2": area, "records": records, "outage_hours": hours}


# ------------------------------------------------------------------ lexicons
def _rx(p, flags=re.I):
    return re.compile(p, flags)


WEAPONS = [  # (regex, class level 0..5)
    (_rx(r"\b(nuclear (?:weapons?|warheads?|tests?|strikes?|bombs?|missiles?)|nuclear-armed|atomic bombs?|radiological|dirty bomb)\b"), 5.0),
    (_rx(r"\b(chemical weapons?|nerve agent|sarin|chlorine gas|biological weapons?|anthrax)\b"), 4.6),
    (_rx(r"\b(missiles?|ballistic|cruise missiles?|hypersonic|icbm|slbm)\b"), 3.6),
    (_rx(r"\b(air ?strikes?|fighter jets?|warplanes?|bombers?|gunships?|aerial bombardment|bombed from the air)\b"), 3.2),
    (_rx(r"\b(warships?|destroyers?|frigates?|torpedo(?:es)?|naval blockade|submarines?)\b"), 3.0),
    (_rx(r"\b(drones?|uavs?|unmanned (?:aerial )?(?:vehicles?|systems?)|loitering munitions?|kamikaze)\b"), 2.6),
    (_rx(r"\b(artillery|shelling|shelled|mortars?|rockets?|tanks?|howitzers?|rpgs?|armou?red vehicles?)\b"), 2.4),
    (_rx(r"\b(ieds?|improvised explosive|explosives?|grenades?|bombs?|bombing|car bomb|landmines?|mine blast|suicide (?:bomber|vest|attack|bombing)|blasts?)\b"), 2.0),
    (_rx(r"\b(guns?|rifles?|firearms?|pistols?|gunfire|shooting|shot dead|ak-?47|small arms|machine guns?|gunm[ae]n|opened fire|firing)\b"), 1.0),
]
LADDER = [  # ACLED-style type ladder 0..1 (highest matching rung wins)
    (_rx(r"\b(battles?|firefights?|gun ?battles?|offensive|full-scale|invasion|air ?strikes?|shelling|artillery|missile strikes?|clashes? between (?:armed|forces|troops)|exchange of fire|encounter|military operation)\b"), 0.85),
    (_rx(r"\b(bomb(?:ing|s)?|blasts?|explosions?|ieds?|suicide|drone strikes?|rocket attack|mine blast)\b"), 0.80),
    (_rx(r"\b(massacre|ambush(?:ed)?|lynch\w*|abduct\w*|kidnap\w*|hostages?|execution|extrajudicial|civilians? (?:were )?killed|killed civilians|killing(?:s)? of)\b"), 0.70),
    (_rx(r"\b(riots?|rioters?|mob|stone[- ]pelting|arson|vandali[sz]|clash(?:es|ed)? with police|violent protests?|looting|tear ?gas|lathi)\b"), 0.40),
    (_rx(r"\b(shot|shoot(?:ing)?|stabb\w+|attack(?:ed|s)?|assault\w*|beaten|killed)\b"), 0.55),
    (_rx(r"\b(protests?|rall(?:y|ies)|demonstrations?|sit-in|march(?:es)?|strikes?|bandh|blockade of road|hunger strike)\b"), 0.15),
]
ARMED_GROUPS_MAJOR = _rx(r"\b(taliban|ttp|tehreek-e-taliban|isis|isil|islamic state|daesh|iskp|al[- ]?qaeda|aqap|al[- ]?shabaab|boko haram|iswap|hamas|hezbollah|houthis?|lashkar|jaish|haqqani|"
                         r"baloch liberation army|bla|nscn|ulfa|maoists?|naxal\w*|pkk|farc|eln|wagner|rsf|rapid support forces|m23|adf|jnim)\b")
CIVILIANS = _rx(r"\b(civilians?|women and children|children|schoolchildren|students|school|hospital|market|bazaar|worshippers|mosque|church|temple|shrine|pilgrims|passengers|refugee camp|aid workers|journalists|villagers|residents|wedding)\b")
SECURITY_TGT = _rx(r"\b(security forces?|soldiers?|army|troops|police(?:men)?|paramilitary|levies|frontier corps|bsf|crpf|convoy|checkpoint|patrol|military (?:base|post|camp)|garrison)\b")
GOVT_TGT = _rx(r"\b(parliament|government (?:building|office)|ministry|minister|mp\b|lawmaker|governor|mayor|embassy|consulate|court)\b")
CRITICAL = [
    (_rx(r"\b(nuclear (?:plant|power|facility|reactor|site)|zaporizhzhia|enrichment|natanz|fordow)\b"), 1.0),
    (_rx(r"\b(power (?:plant|station|grid|outage)|grid|electric(?:ity)? (?:network|supply)|substations?|refiner(?:y|ies)|pipelines?|oil (?:facility|field|terminal|depot)|lng|gas (?:field|terminal)|dams?|hydropower)\b"), 0.8),
    (_rx(r"\b(undersea cables?|submarine cables?|telecom\w*|internet|data cent(?:er|re)s?|central bank|swift|stock exchange|financial system|banking)\b"), 0.75),
    (_rx(r"\b(embassy|consulate|parliament|presidential palace|government building|capital|supreme court|election commission)\b"), 0.7),
    (_rx(r"\b(hospitals?|schools?|universit\w+|refugee camps?|aid convoy|humanitarian (?:convoy|corridor|workers?))\b"), 0.7),
    (_rx(r"\b(airports?|seaports?|ports?|harbou?rs?|railways?|rail lines?|bridges?|metro|highways?|tunnels?|airbase|airfield)\b"), 0.6),
    (_rx(r"\b(military (?:base|bases|installations?)|air ?base|naval base|barracks|command (?:post|centre|center)|garrison|checkpoint)\b"), 0.55),
]
CHOKEPOINTS = _rx(r"\b(strait of hormuz|hormuz|bab[- ]el[- ]mandeb|bab[- ]al[- ]mandab|strait of malacca|malacca strait|taiwan strait|suez canal|panama canal|bosphorus|dardanelles|english channel|strait of gibraltar|cape of good hope|lombok strait)\b")
SEA_AREAS = _rx(r"\b(red sea|south china sea|east china sea|black sea|gulf of aden|gulf of oman|persian gulf|arabian sea|bay of bengal|mediterranean|baltic sea|indian ocean|taiwan strait)\b")
DISPUTED = _rx(r"\b(kashmir|line of control|loc\b|line of actual control|lac\b|siachen|doklam|arunachal|gaza|west bank|golan|donbas|donetsk|luhansk|crimea|zaporizhzhia|kherson|south china sea|spratly|paracel|senkaku|"
               r"taiwan|korean peninsula|dmz|nagorno|karabakh|tigray|darfur|sahel|kharlachi|torkham|chaman|durand line|hormuz|western sahara|abyei|kurdistan|rakhine|manipur)\b")
FIRST = _rx(r"\b(first time|first-ever|first ever|unprecedented|historic|record[- ](?:high|low|breaking)|largest|biggest|deadliest|worst|highest ever|first since|never before|rare|since (?:19|20)\d\d|"
            r"unseen|escalat\w+)\b")
PLANNED = _rx(r"\b(will|plans? to|plan to|set to|scheduled|upcoming|to (?:hold|meet|convene|visit|host|discuss|address|consider|review|attend)|expected to|vows? to|pledges? to|threat(?:s|en\w*)?|warns? of|warned (?:of|that)|could|may (?:launch|impose|hold)|"
              r"intends? to|ultimatum|mulls?|considering|calls? (?:on|for)|urges?|demands?|appeals? (?:to|for)|proposes?|proposal)\b")
CLAIMED = _rx(r"\b(claims?|claimed|alleg\w+|reportedly|unconfirmed|purported|purportedly|according to (?:unverified|local|reports)|said to|rumou?rs?|unverified|accused of|accuses|accusations?)\b")
DENIED = _rx(r"\b(denies|denied|denying|rejects?|rejected|refutes?|refuted|dismiss(?:es|ed) (?:the )?(?:claims?|reports?|allegations?)|baseless|false claims?)\b")
HEAD_OF_STATE = _rx(r"\b(president|prime minister|chancellor|king|queen|supreme leader|emperor|premier|head of state|sultan|emir|crown prince|xi jinping|putin|trump|biden|modi|sharif|erdogan|netanyahu|khamenei|kim jong[- ]un|zelensky)\b")
MINISTER = _rx(r"\b(minister|secretary of state|foreign secretary|defen[cs]e secretary|secretary[- ]general|chief of (?:army|defen[cs]e|staff|air staff|naval staff)|general|admiral|commander[- ]in[- ]chief|ambassador|envoy|speaker)\b")
OFFICIAL = _rx(r"\b(official|spokes(?:person|man|woman)|governor|lawmaker|senator|mp\b|mayor|police chief|commissioner|commander|inspector|superintendent|spokesperson)\b")
MAJOR_POWERS = {"US", "CN", "RU", "IN", "GB", "FR", "DE", "JP", "IR", "IL", "KP", "SA", "TR", "PK"}

STATE_ROLES = ("state", "military", "govt", "official", "police")


def mode_of(text, headline="", frame_mode=None):
    """-> (mode, certainty). Uses an explicit frame mode if present, otherwise the headline/lead cues."""
    if frame_mode in ("factual", "claimed", "planned", "denied"):
        mode = frame_mode
    else:
        lead = (headline + ". " + text[:500])
        if DENIED.search(headline) or (DENIED.search(lead) and not re.search(r"\bkilled|dead\b", lead, re.I)):
            mode = "denied"
        elif PLANNED.search(headline):
            mode = "planned"
        elif CLAIMED.search(headline):
            mode = "claimed"
        elif PLANNED.search(text[:300]) and not re.search(r"\b(killed|attacked|arrested|seized|signed|launched|struck|opened fire|dead)\b", lead, re.I):
            mode = "planned"
        else:
            mode = "factual"
    return mode, {"factual": 1.0, "claimed": 0.85, "planned": 0.7, "denied": 0.6}[mode]


def ladder_level(text):
    for rx, v in LADDER:
        if rx.search(text):
            return v
    return 0.1


def weapon_level(text):
    for rx, v in WEAPONS:
        if rx.search(text):
            return v
    return 0.0


def critical_level(text):
    best = 0.15
    for rx, v in CRITICAL:
        if rx.search(text):
            best = max(best, v)
    return best


def number_from_span(s):
    m = re.search(NUM, s.lower())
    return parse_num(m.group(0)) if m else None


def merge_entities(cnt, entities, validate=None):
    """Fold M2 dynamic entities (HRM_KILLED/HRM_WOUNDED/...) into the rule-based counts: a span with a parsable number can raise a count; spans without number mean >=1."""
    key = {"HRM_KILLED": "killed", "HRM_SF_CASUALTY": "killed", "HRM_CIVILIAN": "killed", "HRM_WOUNDED": "injured", "HRM_ARRESTED": "arrested", "HRM_KIDNAPPED": "kidnapped",
           "HRM_DISPLACED": "displaced", "HRM_AFFECTED": "affected"}
    for e in entities or []:
        k = key.get(e.get("type"))
        if not k:
            continue
        if validate is not None and not validate(e.get("text", "")):
            continue                                              # span sits in a historical / cumulative / statistical sentence
        v = number_from_span(e.get("text", ""))
        if v is not None and v < 5e7:
            cnt[k] = max(cnt[k], v)
        elif cnt[k] == 0 and e.get("score", 0) >= 0.7 and e["type"] in ("HRM_KILLED", "HRM_WOUNDED"):
            cnt[k] = 1.0
    return cnt
