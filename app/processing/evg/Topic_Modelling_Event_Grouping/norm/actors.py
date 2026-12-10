"""Actor canonicalisation: alias table (ACLED actor names + countries/demonyms) -> canonical id + actor_type, rapidfuzz fallback, slug otherwise."""
import re, sys, json, pathlib, unicodedata, collections
import pandas as pd
from rapidfuzz import process, fuzz
sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))
import config

_TITLES = r"^(the|mr|mrs|ms|dr|prof|president|prime minister|pm|minister|foreign minister|defen[cs]e minister|general|gen|col|colonel|major|captain|sheikh|king|prince|sir|chief|former|ex)\.?\s+"
_TYPE_RULES = [("militant_group", r"\b(taliban|isis|isil|daesh|al[- ]?qaeda|al[- ]?shabaab|boko haram|hamas|hezbollah|houthi|lashkar|jaish|ttp|militants?|insurgents?|rebels?|separatist|nscn|ulfa|bla|pdf)\b"),
               ("military", r"\b(army|navy|air force|armed forces|forces|military|idf|troops|marines|coast guard|brigade|battalion|command)\b"),
               ("police", r"\b(police|constabulary|sheriff|border force|security forces|cbi|nia|fbi)\b"),
               ("govt", r"\b(government|ministry|minister|president|prime minister|parliament|congress|senate|cabinet|embassy|foreign office|white house|kremlin|administration|court|judge)\b"),
               ("political_party", r"\b(party|bjp|congress|league|front|alliance|opposition)\b"),
               ("igo", r"\b(united nations|un|nato|eu|european union|asean|african union|who|imf|world bank|wto|oas|opec|brics|g7|g20|icc|icj|unhcr|red cross)\b"),
               ("company", r"\b(inc|ltd|llc|corp|corporation|company|bank|airlines?|group|holdings|technologies|motors|petroleum|oil)\b"),
               ("civilian", r"\b(civilians?|residents|villagers|protesters|students|workers|farmers|women|children|people|crowd|mob|passengers)\b")]
_INTER = {"State forces": "military", "Rebel groups": "militant_group", "Political militias": "militant_group", "Identity militias": "militant_group", "Rioters": "civilian",
          "Protesters": "civilian", "Civilians": "civilian", "External/Other forces": "military"}


def _n_keep(s):
    return unicodedata.normalize("NFKD", s or "").encode("ascii", "ignore").decode().lower().strip()


def _n(s):
    s = unicodedata.normalize("NFKD", s or "").encode("ascii", "ignore").decode().lower()
    s = re.sub(r"\([^)]*\)", " ", s)
    s = re.sub(_TITLES, "", s.strip())
    return re.sub(r"[^a-z0-9 ]+", " ", s).strip()


class Actors:
    def __init__(self, geo=None):
        self.geo = geo
        self.alias, self.typ = {}, {}
        p = config.STORE / "acled.parquet"
        ac = pd.read_parquet(p, columns=["actor1", "inter1", "actor2", "inter2"])
        cnt = collections.Counter(); inter = {}
        for c, ic in (("actor1", "inter1"), ("actor2", "inter2")):
            sub = ac[[c, ic]].dropna()
            cnt.update(sub[c]); 
            for a, i in zip(sub[c].drop_duplicates(), sub.drop_duplicates(c)[ic]):
                inter.setdefault(a, i)
        for a, v in cnt.items():
            if v >= 8 and a and len(a) > 2:
                k = _n(a)
                if k and k not in self.alias:
                    self.alias[k] = "acled:" + re.sub(r"\s+", "_", k); self.typ[k] = _INTER.get(inter.get(a), None)
        self.keys = list(self.alias)

    _ROLE = {"army": "military", "navy": "military", "air force": "military", "armed forces": "military", "forces": "military", "military": "military", "troops": "military",
             "coast guard": "military", "police": "police", "security forces": "police", "government": "govt", "govt": "govt", "parliament": "govt", "foreign ministry": "govt",
             "ministry of foreign affairs": "govt", "ministry of defence": "govt", "ministry of defense": "govt", "president": "official", "prime minister": "official"}

    def canonical(self, name, location=None):
        """-> (canonical_id, actor_type, country_iso or None). Persons with an office title -> 'official'; '<country|demonym> <army|police|government...>' -> '<ISO>:<role>'."""
        raw = (name or "").strip()
        titled = bool(re.match(_TITLES, _n_keep(raw))) and not re.match(r"^(the)\b", _n_keep(raw))
        k = _n(name)
        if not k:
            return None, "unknown", None
        iso = None
        if self.geo and k in self.geo.country:
            iso = self.geo.country[k]
            return f"country:{iso}", "state", iso
        if self.geo:
            m = re.match(r"^(.+?)\s+(army|navy|air force|armed forces|forces|military|troops|coast guard|police|security forces|government|govt|parliament|foreign ministry)$", k)
            if m and m.group(1) in self.geo.country:
                iso = self.geo.country[m.group(1)]
                return f"{iso}:{m.group(2).replace(' ', '_')}", self._ROLE[m.group(2)], iso
        cid = self.alias.get(k)
        if cid is None and len(k) >= 6:
            m = process.extractOne(k, self.keys, scorer=fuzz.token_sort_ratio, score_cutoff=93)
            if m:
                k2 = m[0]; cid = self.alias[k2]; k = k2
        typ = self.typ.get(k) if cid else None
        if typ is None:
            typ = "official" if titled else next((t for t, rx in _TYPE_RULES if re.search(rx, k)), "unknown")
        if cid is None:
            cid = "ent:" + re.sub(r"\s+", "_", k)
        if location and self.geo:
            g = self.geo.geocode(location)
            iso = g["country"] if g else None
        return cid, typ, iso
