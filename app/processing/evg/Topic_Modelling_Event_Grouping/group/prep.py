"""Prepare items for event grouping: normalised event interval, canonical actors, geocoded locations, parsed casualties, domain set, eligibility.
Accepts store/items.parquet (Gemma silver; dev) or an items_enriched-shaped frame (see store/SCHEMA.md). Never fabricates a field: unknown stays None/NaN."""
import re, sys, json, pathlib, datetime as dt
import numpy as np, pandas as pd
ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
import config
from norm.dates import normalise_date
from norm.geo import Geo
from norm.actors import Actors

_NUM = {"one": 1, "two": 2, "three": 3, "four": 4, "five": 5, "six": 6, "seven": 7, "eight": 8, "nine": 9, "ten": 10, "eleven": 11, "twelve": 12, "thirteen": 13, "fourteen": 14,
        "fifteen": 15, "sixteen": 16, "seventeen": 17, "eighteen": 18, "nineteen": 19, "twenty": 20, "thirty": 30, "forty": 40, "fifty": 50, "a": 1, "an": 1}
_N = r"(\d[\d,]*|" + "|".join(sorted(_NUM, key=len, reverse=True)) + r")"
_KILL = [re.compile(rf"\b{_N}\s+(?:[a-z\-]+\s+){{0,3}}?(?:were\s+|was\s+|have\s+been\s+|had\s+been\s+|are\s+)?(?:killed|dead|died|slain|massacred|lost their lives)\b", re.I),
         re.compile(rf"\b(?:death toll|toll)\s+(?:of|rose to|climbed to|reached|stands at|has risen to|now)\s+{_N}\b", re.I),
         re.compile(rf"\b(?:killing|killed|kills|left)\s+{_N}\b(?!\s*(?:years?|percent|%|billion|million))", re.I)]
_HURT = [re.compile(rf"\b{_N}\s+(?:[a-z\-]+\s+){{0,3}}?(?:were\s+|was\s+|have\s+been\s+|had\s+been\s+|are\s+)?(?:injured|wounded|hurt)\b", re.I),
         re.compile(rf"\b(?:injuring|wounding|injured|wounded)\s+{_N}\b(?!\s*(?:years?|percent|%))", re.I)]


def _to_int(s):
    s = s.lower().replace(",", "")
    return _NUM.get(s) if s in _NUM else (int(s) if s.isdigit() else None)


def parse_casualties(text):
    """-> (killed, injured): the largest explicit count stated in the text, else None. Counts of 0 are not inferred."""
    out = []
    for pats in (_KILL, _HURT):
        vals = []
        for p in pats:
            for m in p.finditer(text or ""):
                v = _to_int(m.group(1))
                if v is not None and 1900 <= v <= 2100 and m.group(1).isdigit() and not re.search(r"\b(people|persons|civilians|soldiers|troops|police|militants)\b", m.group(0), re.I):
                    continue                                            # a year, not a count
                if v is not None and 0 < v < 1_000_000:
                    vals.append(v)
        out.append(max(vals) if vals else None)
    return tuple(out)


def _loads(x, default):
    if x is None or (isinstance(x, float) and np.isnan(x)):
        return default
    return json.loads(x) if isinstance(x, str) else x


def _date(s):
    if s is None or (isinstance(s, float) and np.isnan(s)):
        return None
    try:
        return dt.date.fromisoformat(str(s)[:10])
    except ValueError:
        return None


_RANK = {"city": 4, "place": 4, "admin1": 3, "country": 2, "chokepoint": 4, "sea": 3, "region": 1, "bloc": 1}


class Prep:
    def __init__(self):
        self.geo = Geo()
        self.actors = Actors(self.geo)

    def _actor_list(self, lst):
        out = []
        for a in lst or []:
            name = a.get("name")
            if not name:
                continue
            loc = a.get("location")
            if isinstance(loc, dict):
                g = loc if loc.get("lat") is not None or loc.get("country") else None
                locname = loc.get("name")
            else:
                locname = loc
                g = self.geo.geocode(loc) if loc else None
            cid = a.get("canonical_id")
            if cid is None:
                cid, typ, iso = self.actors.canonical(name, locname)
            else:
                typ = a.get("actor_type")
            out.append({"name": name, "cid": cid, "type": typ, "geo": g})
        return out

    def run(self, df, emb_rows=None):
        rows = []
        for r in df.itertuples():
            fr = _loads(getattr(r, "frame", None), None) or {}
            pub = _date(getattr(r, "published_date", None))
            fd = fr.get("date") or {}
            if fd.get("iso_start"):
                ev = {"iso_start": fd["iso_start"], "iso_end": fd.get("iso_end") or fd["iso_start"], "granularity": fd.get("granularity"), "resolved": True}
            else:
                ev = normalise_date(fd.get("text"), pub) if fd.get("text") else {"resolved": False}
            ini, tar = self._actor_list(fr.get("initiators")), self._actor_list(fr.get("targets"))
            geos = [a["geo"] for a in ini + tar if a["geo"]]
            doms = _loads(getattr(r, "domains", None), [])
            order = sorted(doms, key=lambda d: 0 if d.get("role") == "primary" else 1)
            dlist = [d["domain"] for d in order] or [r.primary_domain]
            txt = (r.headline or "") + ". " + (r.text or "")
            kill, hurt = parse_casualties(txt)
            if hasattr(r, "entities") and getattr(r, "entities") is not None:
                for e in _loads(r.entities, []):
                    if e.get("type") in ("HRM_KILLED", "HRM_WOUNDED"):
                        m = re.search(r"\d[\d,]*", e.get("text", "")); v = int(m.group(0).replace(",", "")) if m else _NUM.get(e.get("text", "").lower())
                        if v:
                            if e["type"] == "HRM_KILLED": kill = max(kill or 0, v)
                            else: hurt = max(hurt or 0, v)
            # interval in which the event happened: resolved day/week event date, else (publish-1, publish)
            if ev.get("resolved") and ev.get("granularity") in ("day", "week"):
                lo, hi, kind = _date(ev["iso_start"]), _date(ev["iso_end"]), "event"
            elif pub:
                lo, hi, kind = pub - dt.timedelta(days=1), pub, "publish"
            else:
                lo = hi = None; kind = None
            if "zone" in df.columns:
                elig = (getattr(r, "zone") == "in_scope") and bool(getattr(r, "is_event", True))
            else:
                elig = r.primary_domain != "D00" and bool(fr)
            rows.append({"item_uid": r.item_uid, "article_id": r.article_id, "source": getattr(r, "source", None) if isinstance(getattr(r, "source", None), str) else getattr(r, "source_table", None),
                         "pub": pub, "lo": lo, "hi": hi, "date_kind": kind, "ev_start": _date(ev.get("iso_start")) if ev.get("resolved") else None,
                         "headline": r.headline, "summary": r.event_summary, "text": r.text, "primary": r.primary_domain, "doms": dlist,
                         "topic": getattr(r, "topic_id", None), "category": getattr(r, "category_id", None) if hasattr(r, "category_id") else None,
                         "init": [a["cid"] for a in ini], "targ": [a["cid"] for a in tar], "geos": geos,
                         "countries": sorted({g["country"] for g in geos if g.get("country")}), "admin": sorted({(g.get("country"), g.get("admin1")) for g in geos if g.get("admin1")}),
                         "killed": kill, "injured": hurt, "eligible": bool(elig)})
        P = pd.DataFrame(rows)
        if emb_rows is not None:
            P["emb_row"] = emb_rows
        return P


def load_dev_items(only_dated=False):
    """store/items.parquet rows with a primary domain, plus the aligned item-text embedding matrix rows (emb_items.npy is aligned with ALL rows)."""
    I = pd.read_parquet(config.STORE / "items.parquet")
    I["emb_row"] = np.arange(len(I))
    I = I[I.primary_domain.notna()].reset_index(drop=True)
    return I
