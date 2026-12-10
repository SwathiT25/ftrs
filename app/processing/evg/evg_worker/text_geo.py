"""Location from the article TEXT for events that still have no place (loc_level none).

The TME frame extractor only gives a location when it attached one to an actor, and its place strings are often not gazetteer-clean
("Faryab Province", "Khyber Pakhtunkhwa (KP)", "Jhautala area of Sadar Upazila of Bagerhat District"). Three more sources sit in the same
articles, in order of reliability:

    text_frame  : the frame's own actor locations, cleaned (parentheses, "X of Y", district/province suffixes, a few aliases)
    text_entity : the M2 GLiNER place tags the item already carries (LOC_POINT / LOC_ADMIN / LOC_COUNTRY)
    text_scan   : places named in the headline / summary / body
                    - Latin script: a place after a preposition ("in Gazipur"), "City, Country" pairs, a headline dateline, and country / state
                      names. A bare capitalised word is never taken as a city, and common English words are skipped.
                    - other scripts (Bengali, Chinese, Punjabi, Arabic, ...): names from GeoNames alternate names (countries, states and cities
                      of 100k+), matched on whole tokens with a short suffix allowance, or on windows inside CJK runs.

Per event the candidates of all its items are voted: exact place over state over country, then weight (headline > summary > body; entity and
frame places count as much as a headline mention). A place never replaces an existing one: only events with no place are touched.
Writes only events / event_locations of the EVG schema.
"""
from __future__ import annotations

import pickle
import re
import sys
import zipfile
from collections import Counter, defaultdict
from functools import lru_cache
from pathlib import Path

import geo_fallback as GF

HERE = Path(__file__).resolve().parent
from evg_paths import TME  # noqa: E402  (EVG_TME_DIR)
MULTI_CACHE = HERE / "state" / "cache" / "gaz_multi.pkl"
_RANK = {"none": 0, "country": 1, "admin1": 2, "point": 3}
W = {"entity": 2.0, "frame": 2.0, "head": 3.0, "summary": 2.0, "body": 1.0}
PRIORITY = {"text_entity": 3, "text_frame": 2, "text_scan": 1}

SUFFIX = re.compile(r"\b(district|province|upazila|upazilla|sub-district|subdistrict|tehsil|tehsils|county|city|area|region|state|division|governorate|prefecture|"
                    r"municipality|taluk|taluka|mandal|block|village|town|zila|thana|police station|camp|valley|locality|neighbou?rhood|ward)\b", re.I)
ALIAS = {"kp": "Khyber Pakhtunkhwa", "k p": "Khyber Pakhtunkhwa", "j&k": "Jammu and Kashmir", "jk": "Jammu and Kashmir", "ajk": "Azad Kashmir", "pok": "Azad Kashmir",
         "u s": "United States", "us": "United States", "uk": "United Kingdom", "uae": "United Arab Emirates"}
STOP = set("""The A An In On At For And But Or If As By To Of From With Without After Before During Over Under About Into Out Up Down He She They It We You I This That These Those
Here There When Where What Who Why How Which While Also Still Just Now Today Yesterday Tomorrow Monday Tuesday Wednesday Thursday Friday Saturday Sunday January February
March April May June July August September October November December Mr Mrs Ms Dr Sir Police Government Minister President Prime Chief Ministry Court Army Report News
Reuters AP AFP PTI ANI IANS UNI Stock Stocks Market Markets Share Shares Act Bill Inc Ltd Corp Co LLC Black Cyber Monday Friday Meta Next Express Times Post Daily Herald""".split())


# ------------------------------------------------------------------------------------------------ gazetteers
@lru_cache(maxsize=1)
def geo():
    for p in (str(TME), str(TME / "pipeline")):
        if p not in sys.path:
            sys.path.insert(0, p)
    from norm.geo import Geo
    return Geo()


@lru_cache(maxsize=1)
def words() -> frozenset:
    try:
        return frozenset(w.strip() for w in Path("/usr/share/dict/words").read_text(errors="ignore").splitlines() if w.strip().islower())
    except OSError:
        return frozenset()


# non-Latin state names are only indexed for these countries: elsewhere they collide with ordinary words (a district called 'Alo', 'Distrito Nacional')
ADMIN_MULTI_COUNTRIES = {"IN", "PK", "BD", "NP", "LK", "AF", "MM", "BT", "IR", "IQ", "SY", "TR", "CN", "RU", "UA", "JP", "KR"}
_OUTLETS_CJK = ("新华网", "新华社", "新华", "人民网", "人民日报", "环球网", "央视", "中新网", "凤凰网", "澎湃")


def _nonascii(s: str) -> bool:
    return any(ord(ch) > 127 for ch in s)


def build_multi() -> dict:
    """name (as written, non-ASCII) -> [record]. Countries, states and cities of 100k+ from GeoNames alternate names; built once, cached."""
    import pandas as pd
    g = GF.GEO
    targets: dict[str, dict] = {}
    for line in (g / "countryInfo.txt").read_text().splitlines():
        if line and not line.startswith("#"):
            c = line.split("\t")
            if len(c) > 16 and c[16]:
                targets[c[16]] = dict(kind="country", name=c[4], country=c[0], admin1="", lat=None, lon=None, pop=0)
    for line in (g / "admin1CodesASCII.txt").read_text().splitlines():
        code, name, _a, gid = line.split("\t")
        if code.split(".")[0] not in ADMIN_MULTI_COUNTRIES:
            continue
        targets[gid] = dict(kind="admin1", name=name, country=code.split(".")[0], admin1=name, lat=None, lon=None, pop=0)
    admin1_names = {l.split("\t")[0]: l.split("\t")[1] for l in (g / "admin1CodesASCII.txt").read_text().splitlines()}
    cities = pd.read_csv(g / "cities15000.txt", sep="\t", header=None, quoting=3, dtype=str, keep_default_na=False, usecols=[0, 1, 4, 5, 8, 10, 14],
                         names=["gid", "name", "lat", "lon", "cc", "a1", "pop"])
    for r in cities.itertuples():
        if int(r.pop or 0) >= 100000:
            targets[r.gid] = dict(kind="city", name=r.name, country=r.cc, admin1=admin1_names.get(f"{r.cc}.{r.a1}", ""), lat=float(r.lat), lon=float(r.lon), pop=int(r.pop))
    idx: dict[str, list] = defaultdict(list)
    with zipfile.ZipFile(g / "alternateNamesV2.zip") as z, z.open("alternateNamesV2.txt") as f:
        for raw in f:
            p = raw.decode("utf-8", "ignore").rstrip("\n").split("\t")
            if len(p) < 8 or p[1] not in targets or p[2] in ("link", "post", "iata", "icao", "faac", "fr_1793", "abbr", "wkdt", "unlc", "lauc", "geoid", "tcid"):
                continue
            name = p[3].strip()
            if len(name) < 2 or not _nonascii(name) or (len(p) > 7 and p[7] == "1"):     # historic names are skipped
                continue
            rec = targets[p[1]]
            if rec not in idx[name]:
                idx[name].append(rec)
    return dict(idx)


@lru_cache(maxsize=1)
def multi() -> dict:
    if MULTI_CACHE.exists():
        return pickle.loads(MULTI_CACHE.read_bytes())
    idx = build_multi()
    MULTI_CACHE.parent.mkdir(parents=True, exist_ok=True)
    MULTI_CACHE.write_bytes(pickle.dumps(idx))
    return idx


# ------------------------------------------------------------------------------------------------ candidates
def gc(text: str, hint: str | None = None):
    """Geo.geocode (the shared geocoder already prefers a capital over a bigger city that only carries its name as an alternate)."""
    return geo().geocode(text, hint)


def _from_geo(r: dict | None, src: str, w: float) -> dict | None:
    """TME Geo.geocode result -> candidate."""
    if not r:
        return None
    lvl = r.get("level")
    if lvl == "bloc":
        return None
    if lvl == "country":
        level = "country"
    elif lvl == "admin1":
        level = "admin1"
    elif r.get("lat") is not None and r.get("lon") is not None:
        level = "point"
    else:
        return None
    alts = _alternatives(r) if r.get("name") and r.get("level") != "country" else []
    return dict(level=level, lat=r.get("lat"), lon=r.get("lon"), name=r.get("name"), country=r.get("country"), admin1=r.get("admin1") or None,
                key=(level, r.get("country"), (r.get("admin1") or ""), r.get("name") if level == "point" else ""), src=src, w=w, amb=bool(alts), alts=alts)


AMBIGUOUS_RATIO = 0.25     # another country's reading counts as a real alternative when it is at least this prominent relative to the winner (sqrt-population scale)


def _alternatives(r: dict) -> list[dict]:
    """Other readings of the same bare name in other countries ('Punjab': India / Pakistan; 'Birmingham': UK / US), only when they are about as prominent."""
    try:
        alts = geo().alternatives(r["name"], k=4)
    except Exception:       # noqa: BLE001  - ambiguity is a refinement; never break a location because of it
        return []
    if len(alts) < 2 or alts[0][1]["country"] != r.get("country"):
        return []
    top = alts[0][0] or 1.0
    return [x for sc, x in alts[1:] if sc >= AMBIGUOUS_RATIO * top]


def _from_multi(rec: dict, src: str, w: float) -> dict:
    level = {"country": "country", "admin1": "admin1", "city": "point"}[rec["kind"]]
    return dict(level=level, lat=rec["lat"], lon=rec["lon"], name=rec["name"], country=rec["country"], admin1=rec["admin1"] or None,
                key=(level, rec["country"], rec["admin1"] if level != "country" else "", rec["name"] if level == "point" else ""), src=src, w=w)


_ADMIN_WORD = re.compile(r"\b(province|state|division|governorate|prefecture|region)\b", re.I)


def clean_place(s: str) -> list[tuple[str, bool]]:
    """'Jhautala area of Sadar Upazila (Sub-District) of Bagerhat District' -> [('Bagerhat', False), ('Sadar', False), ('Jhautala', False)] (general first).
    The flag says the text called it a province/state/division, so the state list is tried before cities ('Ghor Province' is not a town called Ghor)."""
    s = (s or "").strip()
    if not s:
        return []
    paren = re.findall(r"\(([^)]*)\)", s)
    s0 = re.sub(r"\([^)]*\)", " ", s)
    parts = [p for p in re.split(r"\s+of\s+|,|;|/", s0) if p and p.strip()]
    out: list[tuple[str, bool]] = []
    for p in parts:
        is_admin = bool(_ADMIN_WORD.search(p))
        p = re.sub(r"\s+", " ", SUFFIX.sub(" ", p)).strip(" -–—.")
        if p:
            out.append((ALIAS.get(re.sub(r"[^a-z& ]", " ", p.lower()).strip(), p), is_admin))
    for q in paren:                                                  # "Khyber Pakhtunkhwa (KP)": an alias in brackets can still help
        key = re.sub(r"[^a-z& ]", " ", q.lower()).strip()
        if key in ALIAS and all(ALIAS[key] != o[0] for o in out):
            out.append((ALIAS[key], True))
    return out[::-1]


def resolve_loc(raw: str, src: str, w: float) -> dict | None:
    """A place string as the extractor wrote it: as is first ('Chin State' is a state), then cleaned part by part."""
    c = _from_geo(gc(raw), src, w) if raw and raw.strip() else None
    return c or geocode_chain(clean_place(raw), src, w)


def geocode_chain(parts: list[tuple[str, bool]], src: str, w: float) -> dict | None:
    """Resolve general -> specific; a smaller place is accepted only when it lies in the country already found."""
    G = geo()
    best, hint = None, None
    for p, is_admin in parts:
        r = None
        if is_admin:
            from norm.geo import _n
            a = G.admin1_by_name.get(_n(p))
            if a:
                x = next((x for x in a if hint and x["country"] == hint), a[0])
                r = {"name": x["name"], "level": "admin1", "country": x["country"], "admin1": x["admin1"], "lat": None, "lon": None}
        if r is None:
            r = gc(p, hint)
        c = _from_geo(r, src, w)
        if c is None:
            continue
        if hint and c["country"] and c["country"] != hint and c["level"] != "country":
            continue
        if best is None or _RANK[c["level"]] >= _RANK[best["level"]]:
            best = c
        hint = hint or c["country"]
    return best


_CAP = r"[A-Z][\w'’\-\.]*"
_PHRASE = rf"{_CAP}(?:\s+{_CAP}){{0,2}}"
_CTX = re.compile(rf"\b(?:in|at|near|outside|inside|across|around|within|throughout|visited)\s+(?:the\s+)?({_PHRASE})")
_CTX_MOVE = re.compile(rf"\b(?:to|from|into|towards?)\s+(?:the\s+)?({_PHRASE})")       # only for capitals, countries and states: "to Islamabad", never "to Zubair"
_PAIR = re.compile(rf"\b({_PHRASE}),\s+({_PHRASE})")
_DATELINE = re.compile(r"^\W*([A-Z][A-Z' \-]{3,28})\s*(?:[—–:\-]|,)")
_ABBR = re.compile(r"\b(U\.S\.|U\.K\.|UAE|U\.A\.E\.)")
_AMBIGUOUS_OK = {"china", "india", "chad", "turkey", "jordan", "georgia", "mexico", "japan", "france", "germany", "russia", "iran", "israel", "israel"}


@lru_cache(maxsize=1)
def _demonyms() -> frozenset:
    geo()
    from norm.geo import DEMONYM, _n
    return frozenset(_n(d) for d in DEMONYM)


_POSS = re.compile(r"[’'`]s\b")


def _try_phrase(phrase: str, src: str, w: float, need_pop=False) -> dict | None:
    """Longest-first: 'Chemung County Legislature' -> 'Chemung County Legislature', 'Chemung County', 'Chemung'."""
    G = geo()
    phrase = _POSS.sub("", phrase)
    if _ADMIN_WORD.search(phrase) or SUFFIX.search(phrase):          # "Faryab Province" is the state, not a village called Faryab
        c = geocode_chain(clean_place(phrase), src, w)
        if c:
            return c
    toks = phrase.split()
    for n in range(len(toks), 0, -1):
        cand = " ".join(toks[:n]).strip(" .")
        if not cand or cand.split()[0] in STOP or cand.lower() in words():
            continue
        r = gc(cand)
        c = _from_geo(r, src, w)
        if c:
            return c
    return None


def scan_latin(text: str, w: float, src="text_scan") -> list[dict]:
    G = geo()
    out: list[dict] = []
    if not text:
        return out
    for m in _ABBR.finditer(text):
        c = _from_geo(gc(m.group(1).replace(".", "")), src, w * 0.8)
        if c:
            out.append(c)
    m = _DATELINE.match(text)
    if m:
        c = _try_phrase(m.group(1).title(), src, w)
        if c:
            out.append(c)
    for m in _PAIR.finditer(text):                                    # 'Gazipur, Bangladesh' / 'Dera Ismail Khan, Khyber Pakhtunkhwa'
        c = _from_geo(gc(f"{m.group(1)}, {m.group(2)}"), src, w * 1.2)
        if c and c["level"] != "country":
            out.append(c)
    for m in _CTX.finditer(text):
        c = _try_phrase(m.group(1), src, w)
        if c:
            out.append(c)
    from norm.geo import _n
    for m in _CTX_MOVE.finditer(text):
        toks = m.group(1).split()
        for n in range(len(toks), 0, -1):
            cand = " ".join(toks[:n]).strip(" .")
            key = _n(cand)
            if cand and cand.split()[0] not in STOP and key not in _demonyms() and (key in G.capital_names or key in G.country or key in G.admin1_by_name) \
                    and (key not in words() or key in _AMBIGUOUS_OK):
                c = _from_geo(gc(cand), src, w)
                if c:
                    out.append(c)
                    break
    for m in re.finditer(_PHRASE, text):                              # states and countries named anywhere (a city needs a context above)
        ph = _POSS.sub("", m.group(0)).strip(" .")
        if not ph or ph.split()[0] in STOP:
            continue
        low = re.sub(r"[^a-z ]", " ", ph.lower()).strip()
        if low in _demonyms():                                        # "Chinese chipmaker" is not a place
            continue
        is_country = low in G.country
        if (is_country or low in G.admin1_by_name) and (low not in words() or low in _AMBIGUOUS_OK):
            c = _from_geo(gc(ph), src, w * (0.6 if is_country else 0.8))
            if c and c["level"] in ("country", "admin1"):
                out.append(c)
    return out


_SPLIT = re.compile(r"[\s,.;:!?()\[\]{}\"'“”‘’|/\\\-–—।॥।]+")
# case / postposition endings that can follow a place name (Bengali, Hindi, Urdu, Punjabi, Cyrillic): a name is matched whole, or with one of these removed
_SUFFIXES = tuple(sorted("""য়ের েরা দের ের তে য়ে য় ে র কে ও ই টি ায় ার में का की के को से पर ने ਵਿੱਚ ਵਿਚ ਦੇ ਦਾ ਦੀ ਨੂੰ ਤੋਂ ਚ ਦੀਆਂ ਵਿੱਚੋਂ ом ой е у а ы и ю в ве ва ам ах""".split(), key=len, reverse=True))
_CJK = re.compile(r"[぀-ヿ㐀-鿿가-힯]+")


def scan_multi(text: str, w: float, src="text_scan") -> list[dict]:
    """Names in non-Latin scripts. Whole token (or token minus up to 4 trailing characters: case/postposition suffixes), and windows inside CJK runs."""
    if not text or not _nonascii(text):
        return []
    idx = multi()
    out: list[dict] = []
    seen: set = set()
    for o in _OUTLETS_CJK:                                           # an outlet's own name is not a place
        text = text.replace(o, " ")

    def add(rec_list):
        rec = max(rec_list, key=lambda r: (r["kind"] == "city", r["kind"] == "country", r["pop"]))
        if id(rec) not in seen:
            seen.add(id(rec))
            out.append(_from_multi(rec, src, w))
    for pat in ("刚果（金）", "刚果(金)"):                              # "Congo (Kinshasa)": reading only 刚果 would pick the other Congo
        if pat in text and "刚果民主共和国" in idx:
            add(idx["刚果民主共和国"])
            text = text.replace(pat, " ")
    for tok in _SPLIT.split(text):
        if len(tok) < 3 or not _nonascii(tok) or _CJK.fullmatch(tok):
            continue
        if tok in idx:
            add(idx[tok]); continue
        for suf in _SUFFIXES:
            if tok.endswith(suf) and len(tok) - len(suf) >= 3 and tok[:-len(suf)] in idx:
                add(idx[tok[:-len(suf)]]); break
    for run in _CJK.findall(text):
        i = 0
        while i < len(run):
            for n in range(min(6, len(run) - i), 1, -1):
                if run[i:i + n] in idx:
                    add(idx[run[i:i + n]]); i += n - 1; break
            i += 1
    return out


def strip_outlet(h: str) -> str:
    """'Why X happened | Prothom Alo' / 'Story - BusinessWorld Online': the outlet footer is not a place."""
    h = re.sub(r"\s*[-–—]\s*(新华网|新华社|人民网|环球网|Xinhua|CGTN|Reuters)\s*$", "", h)
    h = h.rsplit(" | ", 1)[0] if " | " in h else h
    if " - " in h:
        head, tail = h.rsplit(" - ", 1)
        if len(tail) <= 40 and len(tail.split()) <= 4:
            h = head
    return h


def event_candidates(items: list[dict]) -> list[dict]:
    """items: [{headline, summary, text, entities, frame}] of one event -> every candidate place."""
    G = geo()
    cands: list[dict] = []
    for it in items:
        fr = it.get("frame") or {}
        for a in (fr.get("initiators") or []) + (fr.get("targets") or []):
            loc = a.get("location")
            loc = loc.get("name") if isinstance(loc, dict) else loc
            if loc:
                c = resolve_loc(loc, "text_frame", W["frame"])
                if c:
                    cands.append(c)
        for e in it.get("entities") or []:
            if str(e.get("type", "")).startswith("LOC_") and (e.get("score") is None or e["score"] >= 0.5):
                c = resolve_loc(e.get("text", ""), "text_entity", W["entity"] * (1.0 if e["type"] != "LOC_COUNTRY" else 0.8))
                if c:
                    cands.append(c)
        for part, w in (("headline", W["head"]), ("summary", W["summary"]), ("text", W["body"])):
            txt = (it.get(part) or "")[:2500 if part == "text" else 600]
            if part == "headline":
                txt = strip_outlet(txt)
            cands += scan_latin(txt, w)
            cands += scan_multi(txt, w)
    return cands


MIN_SCAN_SCORE = 2.0      # text_scan alone: a headline or summary mention, or two body mentions; entity / frame places need no more than one


def _supported(c: dict, score: float, srcs: set) -> bool:
    return bool(srcs - {"text_scan"}) or score >= MIN_SCAN_SCORE


REBIND_MIN = 1.5           # the alternative country needs this much evidence: an outlet from there, or a headline / entity / frame place in it


def _rebind(c: dict, evidence: dict) -> dict:
    """An ambiguous place takes the reading whose country the rest of the event points to (Punjab + an Indian outlet -> India); with no evidence it keeps its default."""
    best, best_w = None, 0.0
    for alt in c.get("alts") or []:
        w = evidence.get(alt.get("country"), 0.0)
        if w > best_w:
            best, best_w = alt, w
    if best is None or best_w < REBIND_MIN or best_w <= evidence.get(c.get("country"), 0.0):      # weak evidence (one stray body mention) does not move a place
        return c
    r = _from_geo(best, c["src"], c["w"])
    return dict(r, amb=False, alts=[], rebound=True) if r else c


def vote(cands: list[dict], ctx: dict | None = None) -> dict | None:
    """Exact place over state over country; within a level the heaviest key; the source decides ties. A place seen once in a body only is not taken.
    ctx: extra country evidence {iso: weight} from outside the text (the outlet's country)."""
    evidence: dict = defaultdict(float)                              # what the event says about its country, from places that are not themselves ambiguous
    for c in cands:
        if not c.get("amb"):
            evidence[c["country"]] += c["w"]
    for iso, w in (ctx or {}).items():
        evidence[iso] += w
    cands = [_rebind(c, evidence) if c.get("amb") else c for c in cands]
    by_country: dict = defaultdict(float)                              # a place that contradicts the event's other evidence cannot win on specificity alone
    for c in cands:
        if not c.get("amb"):
            by_country[c["country"]] += c["w"]
    top = max(by_country.values(), default=0.0)
    for level in ("point", "admin1", "country"):
        pool = [c for c in cands if c["level"] == level and (c.get("amb") or by_country[c["country"]] * 1.5 >= top)]
        if not pool:
            continue
        score: dict = defaultdict(float)
        srcs: dict = defaultdict(set)
        for c in pool:
            score[c["key"]] += c["w"]
            srcs[c["key"]].add(c["src"])
        keys = [k for k in score if _supported(None, score[k], srcs[k])]
        if not keys:
            continue
        key = max(keys, key=lambda k: (score[k], max(PRIORITY[s] for s in srcs[k])))
        win = max((c for c in pool if c["key"] == key), key=lambda c: (PRIORITY[c["src"]], c["w"]))
        return dict(win, score=round(score[key], 2), n=len([c for c in pool if c["key"] == key]))
    return None


def resolve(win: dict) -> dict:
    """Centroid fallback + S2 tokens through the same resolver the pipeline uses; keeps the text source as resolved_by."""
    r = GF.resolve_event_location([dict(name=win["name"], country=win["country"], admin1=win["admin1"] or "", level=win["level"], lat=win["lat"], lon=win["lon"], count=1)])
    r["resolved_by"] = win["src"]
    r["votes"] = win["n"]
    return r


# ------------------------------------------------------------------------------------------------ outlet country (context for ambiguous names)
CCTLD = {"in": "IN", "pk": "PK", "bd": "BD", "lk": "LK", "np": "NP", "af": "AF", "ir": "IR", "cn": "CN", "tw": "TW", "uk": "GB", "au": "AU", "ca": "CA", "ie": "IE", "za": "ZA",
         "ru": "RU", "ua": "UA", "tr": "TR", "de": "DE", "fr": "FR", "jp": "JP", "kr": "KR", "sg": "SG", "my": "MY", "ph": "PH", "id": "ID", "th": "TH", "vn": "VN", "mm": "MM",
         "mv": "MV", "nz": "NZ", "il": "IL", "sa": "SA", "ae": "AE", "eg": "EG", "ng": "NG", "ke": "KE", "br": "BR", "mx": "MX", "ar": "AR", "it": "IT", "es": "ES", "nl": "NL"}
# outlets on .com/.net/.tv whose country the domain does not say (the ones that carry most of the South Asian stream); anything else falls back to the country-code domain
OUTLET_COUNTRY = {
    "thedailystar.net": "BD", "jugantor.com": "BD", "bd-pratidin.com": "BD", "prothomalo.com": "BD", "dailyamardesh.com": "BD", "observerbd.com": "BD", "banglanews24.com": "BD",
    "ntvbd.com": "BD", "bdnews24.com": "BD", "dhakatribune.com": "BD", "newagebd.net": "BD", "tbsnews.net": "BD", "dailysun.com": "BD", "kalerkantho.com": "BD",
    "greaterkashmir.com": "IN", "dailyexcelsior.com": "IN", "jammulinksnews.com": "IN", "jknewspoint.com": "IN", "theshillongtimes.com": "IN", "assamtribune.com": "IN",
    "tribuneindia.com": "IN", "thehindu.com": "IN", "hindustantimes.com": "IN", "ndtv.com": "IN", "indianexpress.com": "IN", "indiatimes.com": "IN", "rozanaspokesman.in": "IN",
    "geo.tv": "PK", "arynews.tv": "PK", "dawn.com": "PK", "samaa.tv": "PK", "dunyanews.tv": "PK",
    "onlanka.com": "LK", "manilatimes.net": "PH", "taipeitimes.com": "TW", "taiwannews.com.tw": "TW", "news.cgtn.com": "CN", "xinhuanet.com": "CN", "globaltimes.cn": "CN",
}


def outlet_country(url: str | None) -> str | None:
    m = re.match(r"https?://(?:www\.)?([^/:]+)", url or "")
    if not m:
        return None
    host = m.group(1).lower()
    for dom, iso in OUTLET_COUNTRY.items():
        if host == dom or host.endswith("." + dom):
            return iso
    return CCTLD.get(host.rsplit(".", 1)[-1])


def outlet_ctx(urls: list[str]) -> dict:
    """{iso: weight}: where the event's outlets are (1.5 spread by share) - a hint for ambiguous names, never a place of its own."""
    cnt = Counter(c for c in (outlet_country(u) for u in urls) if c)
    tot = sum(cnt.values())
    return {iso: 1.5 * n / tot for iso, n in cnt.items()} if tot else {}


# ------------------------------------------------------------------------------------------------ batch over events
TME_ORIGIN = ("gazetteer", "admin1_centroid", "country_centroid", "tme")


def _load(evg_conn, where: str, args: tuple):
    """-> (items by event, outlet urls by event, stored place by event) for the events selected by `where` (an SQL condition on events e)."""
    import json
    cur = evg_conn.cursor()
    cur.execute("select e.event_id, e.headline, e.country, e.loc_level, e.loc_name, coalesce((select l.resolved_by from event_locations l where l.event_id=e.event_id and l.rank=0),'tme'), "
                "i.headline, i.summary, i.text, i.entities, i.frame, a.url from events e join event_members m using (event_id) join items i using (item_uid) "
                f"join articles a on a.article_id = i.article_id where e.status = 'open' and {where}", args)
    items: dict = defaultdict(list)
    urls: dict = defaultdict(list)
    stored: dict = {}
    for eid, eh, cc, lv, ln, rb, ih, summ, text, ents, fr, url in cur.fetchall():
        stored[eid] = dict(headline=eh, country=cc, level=lv, name=ln, by=rb)
        ents = ents if isinstance(ents, list) else json.loads(ents or "[]")
        fr = fr if isinstance(fr, dict) else json.loads(fr or "{}")
        items[eid].append(dict(headline=ih or eh or "", summary=summ or "", text=text or "", entities=ents, frame=fr))
        if url:
            urls[eid].append(url)
    return items, urls, stored


def _frame_places(its: list[dict]) -> list[str]:
    out = []
    for it in its:
        fr = it.get("frame") or {}
        for a in (fr.get("initiators") or []) + (fr.get("targets") or []):
            loc = a.get("location")
            loc = loc.get("name") if isinstance(loc, dict) else loc
            if loc and loc.strip():
                out.append(loc.strip())
    return out


def _nm(name) -> str:
    geo()
    from norm.geo import _n
    return _n(name or "")


def _is_generic(loc: str) -> bool:
    geo()                                                            # puts the TME modules on the path
    from norm.geo import GENERIC, _n
    return _n(loc.split(",")[0]) in GENERIC


def _is_ambiguous(loc: str) -> bool:
    try:
        r = geo().geocode(loc)
        return bool(r) and bool(_alternatives(r))
    except Exception:       # noqa: BLE001
        return False


def relocate_events(evg_conn, event_ids: list[str] | None = None, dry_run: bool = False, samples: int = 0) -> dict:
    """Open events with no place (loc_level none) get one from their own text. Returns counts (and samples when asked)."""
    from gdelt_geo import apply_updates
    where, args = "coalesce(e.loc_level,'none') = 'none'", ()
    if event_ids is not None:
        where, args = where + " and e.event_id = any(%s)", (list(event_ids),)
    items, urls, stored = _load(evg_conn, where, args)
    stats: Counter = Counter(events_checked=len(items))
    updates, shown = [], []
    for eid, its in items.items():
        win = vote(event_candidates(its), outlet_ctx(urls[eid]))
        r = resolve(win) if win else None
        if r is None or r["loc_level"] == "none":
            stats["no_place_found"] += 1
            continue
        stats[f"set_{r['resolved_by']}_{r['loc_level']}"] += 1
        updates.append((eid, r))
        if len(shown) < samples:
            shown.append((eid, (stored[eid]["headline"] or "")[:90], r["loc_name"], r["loc_level"], r["resolved_by"], win["n"]))
    stats["events_updated"] = len(updates)
    out = dict(stats)
    if samples:
        out["samples"] = shown
    if not dry_run and updates:
        apply_updates(evg_conn, updates)
    return out


def refine_events(evg_conn, event_ids: list[str] | None = None, dry_run: bool = False, samples: int = 0) -> dict:
    """Events whose place came from the pipeline's own geocoding, but whose place strings are generic ('Centre', 'South') or ambiguous ('Punjab', 'Victoria',
    'Birmingham'): decide again with the event's context (other places, countries named, the outlet's country). Only a change of country is applied; a place that
    was only ever a generic word is cleared. `event_ids` forces a set (used to re-check events whose strings the geocoder now reads differently)."""
    from gdelt_geo import apply_updates
    if event_ids is None:
        where = "coalesce(e.loc_level,'none') <> 'none' and coalesce((select l.resolved_by from event_locations l where l.event_id=e.event_id and l.rank=0),'tme') = any(%s)"
        args: tuple = (list(TME_ORIGIN),)
    else:
        where, args = "e.event_id = any(%s)", (list(event_ids),)
    items, urls, stored = _load(evg_conn, where, args)
    stats: Counter = Counter()
    updates, clears, shown = [], [], []
    for eid, its in items.items():
        places = _frame_places(its)
        if event_ids is None and not any(_is_generic(p) or _is_ambiguous(p) for p in places):
            continue
        stats["events_checked"] += 1
        win = vote(event_candidates(its))          # no outlet hint here: Pakistani outlets also cover Indian Punjab, so the outlet cannot overrule a stored place
        r = resolve(win) if win else None
        old = stored[eid]
        if r is None or r["loc_level"] == "none":
            if places and all(_is_generic(p) for p in places):
                clears.append(eid)
                stats["cleared_generic"] += 1
                if len(shown) < samples:
                    shown.append((eid, (old["headline"] or "")[:70], f"{old['name']} ({old['country']})", "-> none (generic word)"))
            continue
        if r["country"] == old["country"]:
            stats["same_country"] += 1
            continue
        # Change the stored place only when it was a bad reading of a place string (the geocoder no longer returns it) or when the same name now has a better reading.
        # A different place winning the vote is a question of which place describes the event, not of name collisions: leave that to the pipeline.
        fresh = [c for c in (resolve_loc(p, "text_frame", 1.0) for p in places) if c]
        stale = (_nm(old["name"]), old["country"]) not in {(_nm(c["name"]), c["country"]) for c in fresh}
        if win.get("amb") and not win.get("rebound") and not stale:   # only the default reading of an ambiguous name: no evidence to overrule what is stored
            stats["kept_ambiguous"] += 1
            continue
        if not stale and _nm(win["name"]) not in {_nm(c["name"]) for c in fresh}:
            stats["kept_other_place"] += 1
            continue
        stats["country_changed"] += 1
        updates.append((eid, r))
        if len(shown) < samples:
            shown.append((eid, (old["headline"] or "")[:70], f"{old['name']} ({old['country']})", f"-> {r['loc_name']} ({r['country']}) {r['loc_level']}"))
    out = dict(stats)
    if samples:
        out["samples"] = shown
    if not dry_run:
        if updates:
            apply_updates(evg_conn, updates)
        if clears:
            cur = evg_conn.cursor()
            cur.execute("update events set lat=null, lon=null, loc_level='none', loc_name=null, country=null, admin1=null, s2_l4=null, s2_l6=null, s2_l8=null, s2_l10=null where event_id = any(%s)", (clears,))
            cur.execute("delete from event_locations where event_id = any(%s)", (clears,))
            evg_conn.commit()
    return out
