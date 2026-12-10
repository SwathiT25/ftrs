"""Geocoder: GeoNames cities15000 + admin1 + countries, supplemented by ACLED place names (towns the 15k list misses). No network, no training."""
import sys, re, json, pathlib, collections, unicodedata
import pandas as pd
sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))
import config
sys.path.insert(0, str(config.PIPE))
from demonyms import DEMONYM

G = config.EXT / "geonames"


_ABBR = (("st ", "saint "), ("mt ", "mount "), ("ft ", "fort "))


_ARTICLE = re.compile(r"^(?:al|el|az|ash|an|as|ad|adh|ar|at|ath|az)\s+(\S{3,.*})$".replace("{3,.*}", "{3,}.*"))


def _strip_article(n):
    """'az zarqa' -> 'zarqa' (Arabic definite article, transliterated): 'Az Zarqa' and 'Zarqa' are one name."""
    m = _ARTICLE.match(n)
    return m.group(0).split(None, 1)[1] if m else n


def _official(*names):
    """Normalised official names plus their abbreviation twins (st petersburg == saint petersburg): matching either is not an 'alternate name' match."""
    out = set()
    for n in names:
        n = _n(n)
        out.add(n)
        out.add(_strip_article(n))
        for a, b in _ABBR:
            if n.startswith(a):
                out.add(b + n[len(a):])
            elif n.startswith(b):
                out.add(a + n[len(b):])
    return out


def _n(s):
    s = unicodedata.normalize("NFKD", s or "").encode("ascii", "ignore").decode().lower()
    s = re.sub(r"^(the|city of|district of|province of|state of)\s+", "", s.strip())
    return re.sub(r"\s+", " ", re.sub(r"[^a-z0-9 ]+", " ", s)).strip()       # 'St. Petersburg' -> 'st petersburg' (one space, like 'St Petersburg')


# Words that name a kind of place or a direction, never one place: 'Centre warns WhatsApp users' (the Indian government), 'South Korea says ...', 'Central Bank'.
# Alone they were geocoded to whatever town or district happens to carry the word ('Centre' -> Alabama, 'South' -> a region of Cameroon).
GENERIC = {"centre", "center", "central", "north", "south", "east", "west", "northern", "southern", "eastern", "western", "northeast", "northwest", "southeast", "southwest",
           "north east", "north west", "south east", "south west", "upper", "lower", "capital", "federal", "national", "state", "province", "district", "region", "city", "town",
           "village", "county", "union", "coastal", "inland", "mid", "greater"}


# supranational regions, seas and chokepoints (name -> (lat, lon, kind)); chokepoints feed the D04/D03 severity rubric
REGIONS = {
    "europe": (50.0, 10.0, "region"), "middle east": (29.0, 41.0, "region"), "caribbean": (15.0, -75.0, "region"), "africa": (3.0, 20.0, "region"), "asia": (34.0, 100.0, "region"),
    "south asia": (23.0, 80.0, "region"), "southeast asia": (5.0, 110.0, "region"), "east asia": (35.0, 115.0, "region"), "central asia": (43.0, 65.0, "region"),
    "latin america": (-5.0, -65.0, "region"), "sahel": (14.0, 0.0, "region"), "horn of africa": (8.0, 46.0, "region"), "gulf": (27.0, 51.0, "region"), "persian gulf": (27.0, 51.0, "sea"),
    "strait of hormuz": (26.57, 56.25, "chokepoint"), "hormuz": (26.57, 56.25, "chokepoint"), "bab el mandeb": (12.58, 43.33, "chokepoint"), "bab al mandab": (12.58, 43.33, "chokepoint"),
    "strait of malacca": (2.5, 101.5, "chokepoint"), "malacca strait": (2.5, 101.5, "chokepoint"), "taiwan strait": (24.5, 119.5, "chokepoint"), "suez canal": (30.5, 32.35, "chokepoint"),
    "panama canal": (9.1, -79.7, "chokepoint"), "bosphorus": (41.12, 29.07, "chokepoint"), "english channel": (50.2, -0.5, "chokepoint"), "red sea": (20.0, 38.0, "sea"),
    "south china sea": (12.0, 114.0, "sea"), "east china sea": (28.0, 125.0, "sea"), "black sea": (43.5, 34.0, "sea"), "arabian sea": (16.0, 65.0, "sea"), "bay of bengal": (15.0, 88.0, "sea"),
    "indian ocean": (-10.0, 75.0, "sea"), "mediterranean": (35.0, 18.0, "sea"), "mediterranean sea": (35.0, 18.0, "sea"), "baltic sea": (58.0, 20.0, "sea"), "gulf of aden": (12.0, 48.0, "sea"),
    "gulf of oman": (24.5, 58.5, "sea"), "kashmir": (34.0, 76.0, "region"), "j k": (34.0, 76.0, "region"), "jammu and kashmir": (34.0, 76.0, "region"), "gaza strip": (31.4, 34.4, "region"),
    "european union": (50.8, 4.4, "bloc"), "eu": (50.8, 4.4, "bloc"), "united nations": (40.75, -73.97, "bloc"), "nato": (50.88, 4.42, "bloc"), "korea": (37.0, 128.0, "region"),
}


class Geo:
    def __init__(self):
        self.country = {}          # normalised name -> (iso, name)
        ci = [l.split("\t") for l in (G / "countryInfo.txt").read_text().splitlines() if l and not l.startswith("#")]
        self.iso_name = {c[0]: c[4] for c in ci}
        self.iso_cap = {c[0]: c[5] for c in ci}
        for c in ci:
            self.country[_n(c[4])] = c[0]
        for a, iso in {"us": "US", "u s": "US", "usa": "US", "united states of america": "US", "america": "US", "uk": "GB", "britain": "GB", "great britain": "GB", "england": "GB",
                       "uae": "AE", "russia": "RU", "south korea": "KR", "north korea": "KP", "iran": "IR", "syria": "SY", "vietnam": "VN", "turkey": "TR", "turkiye": "TR",
                       "burma": "MM", "myanmar": "MM", "czechia": "CZ", "ivory coast": "CI", "palestine": "PS", "gaza": "PS", "west bank": "PS", "taiwan": "TW", "laos": "LA",
                       "eu": None, "european union": None}.items():
            if iso:
                self.country[a] = iso
        for d, c in DEMONYM.items():
            iso = self.country.get(_n(c))
            if iso:
                self.country.setdefault(_n(d), iso)
        self.admin1 = {}
        for l in (G / "admin1CodesASCII.txt").read_text().splitlines():
            code, name, ascii_, gid = l.split("\t")
            self.admin1[code] = name
        cities = pd.read_csv(G / "cities15000.txt", sep="\t", header=None, quoting=3, dtype=str, keep_default_na=False,
                             usecols=[0, 1, 2, 3, 4, 5, 8, 10, 14], names=["id", "name", "ascii", "alt", "lat", "lon", "cc", "a1", "pop"])
        self.by_name = collections.defaultdict(list)
        self.admin1_pop = collections.defaultdict(float)       # (country, state name) -> people living in its cities of 15k+: how prominent the state is
        for r in cities.itertuples():
            self.admin1_pop[(r.cc, self.admin1.get(f"{r.cc}.{r.a1}", ""))] += float(r.pop or 0)
            rec = {"geonameid": r.id, "name": r.name, "country": r.cc, "admin1": self.admin1.get(f"{r.cc}.{r.a1}", ""), "lat": float(r.lat), "lon": float(r.lon),
                   "pop": int(r.pop or 0), "level": "city", "pn": _official(r.name, r.ascii)}       # pn: the names it is known by officially; the rest are alternates
            for nm in {_n(r.name), _n(r.ascii)} | {_n(x) for x in r.alt.split(",") if 2 < len(x) < 40 and x.isascii()}:
                if nm:
                    self.by_name[nm].append(rec)
        self.admin1_by_name = collections.defaultdict(list)
        for code, name in self.admin1.items():
            cc = code.split(".")[0]
            self.admin1_by_name[_n(name)].append({"name": name, "country": cc, "admin1": name, "lat": None, "lon": None, "level": "admin1", "pop": int(self.admin1_pop.get((cc, name), 0))})
        p = config.STORE / "acled_places.parquet"
        if p.exists():
            ac = pd.read_parquet(p)
            for r in ac.itertuples():
                self.by_name[_n(r.location)].append({"geonameid": None, "name": r.location, "country": self.country.get(_n(r.country)), "admin1": r.admin1, "lat": r.lat, "lon": r.lon,
                                                     "pop": int(r.n), "level": "place", "pn": _official(r.location)})
        self.capital_names = {_n(c) for c in self.iso_cap.values() if c}
        # how often the news locates events AT a state, per (name, country): breaks ties between states that share a name (built by evg_worker/tools/build_geo_prior.py)
        self.admin1_prior = {}
        pp = G / "geo_admin1_prior.parquet"
        if pp.exists():
            self.admin1_prior = {(r.name_norm, r.iso): int(r.n_events) for r in pd.read_parquet(pp).itertuples()}

    ALIAS_DEMOTE = 0.1       # a place that only carries the name as an alternate/old name counts a tenth as much as places officially called that
    STATE_VS_CITY = 0.05     # a city officially called the same, in the same country, at least this big (relative to the state) is the better reading than the state
    STATE_DOMINANCE = 4.0      # ... and it must be this many times more prominent than the best city of that name ('Sucre' the Bolivian capital vs a Venezuelan state of similar size: city)
    MIN_STATE_POP = 300_000    # a state competes with cities for a bare name only when it is a real one ('Victoria' 6M people, 'Goa' 0.5M; a district called 'Berea' is not)
    BIG_CITY_OF_STATE = 0.30 # ... and a city that merely goes by the name ('New York City' is also 'New York') needs to hold this share of the state's people

    def rank(self, n0):
        """Candidates for a bare normalised name, best first: [(score, record)]. Cities/places and states compete on prominence (sqrt of population; a state counts
        the people of its cities), with three corrections that population alone gets wrong:
          - alternate-name matches are demoted ('Victoria' is an old name of Hong Kong, 'Islamabad' of Chattogram, 'Dili' of Delhi);
          - a state is considered too ('Victoria' is mostly the Australian state, not a district of Hong Kong);
          - but a city of the same name in the same country beats its state when it is a real part of it (New York, Tokyo, Washington)."""
        cands = self.by_name.get(n0, [])
        n0s = _strip_article(n0)
        out = []
        for c in cands:
            s = c["pop"] ** 0.5 if c["pop"] else 0.0
            if n0 not in c.get("pn", (n0,)) and n0s not in c.get("pn", ()):
                s *= self.ALIAS_DEMOTE
            out.append((s, c))
        best_city = max([c["pop"] * (1.0 if (n0 in c.get("pn", (n0,)) or n0s in c.get("pn", ())) else self.ALIAS_DEMOTE ** 2) for c in cands] or [0.0])     # a city's weight after the alias demotion
        for a in self.admin1_by_name.get(n0, []):
            if cands and (a["pop"] < self.MIN_STATE_POP or a["pop"] < self.STATE_DOMINANCE * best_city):
                continue
            if any(c["country"] == a["country"] and (c["pop"] >= self.BIG_CITY_OF_STATE * max(a["pop"], 1)
                                                     or (n0 in c.get("pn", ()) and c["pop"] >= self.STATE_VS_CITY * max(a["pop"], 1))) for c in cands):
                continue
            out.append((a["pop"] ** 0.5 if a["pop"] else 0.0, a))
        states = [(i, t) for i, t in enumerate(out) if t[1]["level"] == "admin1"]
        if self.admin1_prior and len({t[1]["country"] for _, t in states}) > 1:
            # same-name states of several countries ('Punjab'): population says Pakistan, the news says India; the news decides, population only breaks a tie
            pick = max(states, key=lambda it: (self.admin1_prior.get((n0, it[1][1]["country"]), 0), it[1][0]))
            out[pick[0]] = (max(t[0] for _, t in states) + 1e-6, pick[1][1])
        out.sort(key=lambda t: -t[0])
        return out

    def _fmt(self, c):
        if c["level"] == "admin1":
            return {"name": c["name"], "level": "admin1", "country": c["country"], "country_name": self.iso_name.get(c["country"]), "admin1": c["admin1"], "lat": None, "lon": None, "geonameid": None}
        return {"name": c["name"], "level": c["level"], "country": c["country"], "country_name": self.iso_name.get(c["country"]), "admin1": c["admin1"],
                "lat": c["lat"], "lon": c["lon"], "geonameid": c.get("geonameid")}

    def alternatives(self, text, k=4):
        """Readings of a bare name that lie in different countries, best first: [(score, result)]. A caller with context (other places of the same article) can pick among them;
        len > 1 means the name is ambiguous."""
        n0 = _n(text)
        if not n0 or n0 in self.country or n0 in REGIONS:
            return []
        seen, out = set(), []
        for s, c in self.rank(n0):
            if c["country"] in seen:
                continue
            seen.add(c["country"])
            out.append((s, self._fmt(c)))
            if len(out) >= k:
                break
        return out

    def geocode(self, text, country_hint=None):
        """-> dict(name, level, country(iso), country_name, admin1, lat, lon, geonameid) or None. 'City, Region, Country' style strings use the trailing parts as hints."""
        if not text or not text.strip():
            return None
        parts = [p.strip() for p in re.split(r"[,;/]| - ", text) if p.strip()]
        n0 = _n(parts[0])
        hint_iso = country_hint
        for p in parts[1:][::-1]:
            if _n(p) in self.country:
                hint_iso = self.country[_n(p)]; break
        hint_a1 = {_n(p) for p in parts[1:]}
        if len(parts) == 1 and n0 in GENERIC and country_hint is None:
            return None
        if n0 in self.country and len(parts) == 1:
            iso = self.country[n0]
            return {"name": self.iso_name.get(iso, text), "level": "country", "country": iso, "country_name": self.iso_name.get(iso), "admin1": "", "lat": None, "lon": None, "geonameid": None}
        if n0 in REGIONS:
            la, lo, kind = REGIONS[n0]
            return {"name": text.strip(), "level": kind, "country": None, "country_name": None, "admin1": "", "lat": la, "lon": lo, "geonameid": None, "chokepoint": kind == "chokepoint"}
        if hint_iso is None and len(parts) == 1:
            ranked = self.rank(n0)
            if ranked:
                return self._fmt(ranked[0][1])
        cands = self.by_name.get(n0, [])
        if hint_iso is not None and not any(c["country"] == hint_iso for c in cands):
            # 'Central, Ghana': no city of that name in Ghana, but the region exists there; do not answer with a town of the same name in another country
            st = [x for x in self.admin1_by_name.get(n0, []) if x["country"] == hint_iso]
            if st:
                return self._fmt(st[0])
        if cands:
            def score(c):
                s = c["pop"] ** 0.5 if c["pop"] else 0
                if hint_iso and c["country"] == hint_iso:
                    s += 1e6
                if _n(c["admin1"]) in hint_a1:
                    s += 5e5
                return s
            c = max(cands, key=score)
            return {"name": c["name"], "level": c["level"], "country": c["country"], "country_name": self.iso_name.get(c["country"]), "admin1": c["admin1"],
                    "lat": c["lat"], "lon": c["lon"], "geonameid": c.get("geonameid")}
        a = self.admin1_by_name.get(n0)
        if a:
            c = next((x for x in a if hint_iso and x["country"] == hint_iso), a[0])
            return {"name": c["name"], "level": "admin1", "country": c["country"], "country_name": self.iso_name.get(c["country"]), "admin1": c["admin1"], "lat": None, "lon": None, "geonameid": None}
        if n0 in self.country:
            iso = self.country[n0]
            return {"name": self.iso_name.get(iso, text), "level": "country", "country": iso, "country_name": self.iso_name.get(iso), "admin1": "", "lat": None, "lon": None, "geonameid": None}
        return None
