"""Keyword filter for the trending view: parse what the user typed, find the matching articles (read-only OpenSearch search on title / summary),
and decide which stories (chains) are really ABOUT the keyword.

Nothing here writes anywhere. OpenSearch is reached only through `OSReader`, which can issue exactly two kinds of request - a `_search` on the
article index and the `_search/scroll` continuation of it - and refuses everything else.

Query language (what the user can type)
    flood                 every word form: flood, floods, flooding, flooded (+ a short list of closely related words, see RELATED)
    flood relief          both words must be present (in the title or in the summary)
    "flash flood"         the exact phrase
    flood OR landslide    either
    flood -dam            not this word
"""
from __future__ import annotations

import os
import re
import time
from dataclasses import dataclass, field
from typing import Optional

import pandas as pd

MAX_QUERY_CHARS = 120
MAX_TERMS = 8
MAX_HITS = 30000                 # articles read from one search (a broader word is cut at the newest of these and the answer says so)
PAGE = 5000

# Closely related words that mean the same event type. Deliberately short: a wrong synonym adds noise, a missing one only misses a few articles.
RELATED = {
    "flood": ["inundation", "deluge", "waterlogging", "flash flood"],
    "earthquake": ["quake", "tremor", "aftershock"],
    "wildfire": ["forest fire", "bushfire"],
    "protest": ["demonstration", "rally"],
    "strike": ["walkout"],
    "election": ["polls", "vote"],
    "cyclone": ["hurricane", "typhoon"],
    "hurricane": ["cyclone", "typhoon"],
    "typhoon": ["cyclone", "hurricane"],
    "drought": ["water shortage"],
    "outbreak": ["epidemic"],
    "shooting": ["gunfire"],
    "blast": ["explosion"],
    "explosion": ["blast"],
}

_WORD = re.compile(r"^[A-Za-z][A-Za-z\-']*$")


class KeywordError(ValueError):
    pass


@dataclass
class Item:
    text: str
    phrase: bool = False
    forms: list = field(default_factory=list)       # all word forms (single words only)


@dataclass
class Query:
    raw: str
    alternatives: list           # list of {"must": [Item], "not": [Item]}  (OR between alternatives)
    words: list                  # every distinct form, for highlighting in the UI

    @property
    def label(self) -> str:
        return self.raw.strip()


def word_forms(w: str) -> list:
    """The simple English forms of a word. Words with other characters (other scripts, digits) are matched as typed."""
    w = w.lower()
    if not _WORD.match(w) or len(w) < 3:
        return [w]
    base = {w}
    for suf, add in (("ies", "y"), ("es", ""), ("s", ""), ("ing", ""), ("ing", "e"), ("ed", ""), ("ed", "e")):
        if w.endswith(suf) and len(w) - len(suf) >= 3:
            b = w[:-len(suf)] + add
            base.add(b)
            if len(b) > 3 and b[-1] == b[-2] and suf in ("ing", "ed"):         # running -> run
                base.add(b[:-1])
    out = set(base)
    for b in list(base):
        out.update({b, b + "s", b + "es", b + "ing", b + "ed", b + "d"})
        if b.endswith("e"):
            out.update({b[:-1] + "ing", b + "d", b + "s"})
        if b.endswith("y") and len(b) > 3:
            out.update({b[:-1] + "ies", b[:-1] + "ied"})
        if len(b) >= 3 and b[-1] not in "aeiouwxy" and b[-2] in "aeiou" and b[-3] not in "aeiou":       # run -> running
            out.update({b + b[-1] + "ing", b + b[-1] + "ed"})
    return sorted(x for x in out if x)


def _tokens(text: str) -> list:
    """Split into tokens; a quoted run stays one token (with its quotes)."""
    toks, i, n = [], 0, len(text)
    while i < n:
        c = text[i]
        if c.isspace():
            i += 1
        elif c == '"' or (c == "-" and i + 1 < n and text[i + 1] == '"'):
            neg = c == "-"
            j = text.find('"', i + (2 if neg else 1))
            if j < 0:
                j = n
            toks.append(("-" if neg else "") + '"' + text[i + (2 if neg else 1): j] + '"')
            i = j + 1
        else:
            j = i
            while j < n and not text[j].isspace():
                j += 1
            toks.append(text[i:j])
            i = j
    return toks


def parse(text: str, related: bool = True) -> Query:
    text = (text or "").strip()
    if not text:
        raise KeywordError("type a keyword")
    if len(text) > MAX_QUERY_CHARS:
        raise KeywordError(f"keyword is too long (maximum {MAX_QUERY_CHARS} characters)")
    alts, cur, n_terms = [], {"must": [], "not": []}, 0
    for tok in _tokens(text):
        if tok == "OR":
            if cur["must"]:
                alts.append(cur)
            cur = {"must": [], "not": []}
            continue
        neg = tok.startswith("-") and len(tok) > 1
        t = tok[1:] if neg else tok
        phrase = t.startswith('"') and t.endswith('"') and len(t) >= 2
        t = t.strip('"').strip()
        t = re.sub(r"[^\w\s\-']", " ", t, flags=re.UNICODE).strip()
        if not t:
            continue
        n_terms += 1
        if n_terms > MAX_TERMS:
            raise KeywordError(f"too many words (maximum {MAX_TERMS})")
        if " " in t:
            phrase = True
        item = Item(t.lower(), phrase=phrase)
        if not phrase:
            item.forms = word_forms(t)
            if related and not neg:
                for r in RELATED.get(t.lower(), []):
                    if " " in r:
                        item.forms.append(r)                                   # kept whole: the query builder turns it into a phrase
                    else:
                        item.forms.extend(word_forms(r))
        (cur["not"] if neg else cur["must"]).append(item)
    if cur["must"]:
        alts.append(cur)
    if not alts:
        raise KeywordError("type at least one word (a '-word' alone cannot be searched)")
    words = sorted({f for a in alts for it in a["must"] for f in ([it.text] if it.phrase else it.forms)})
    return Query(text, alts, words)


# ---------------------------------------------------------------------------------------------------------------------------------
# OpenSearch query
# ---------------------------------------------------------------------------------------------------------------------------------
FIELDS = ["title^3", "summary^2"]
_CJK = re.compile(r"[぀-ヿ㐀-鿿가-힯]")


def _clause(it: Item) -> dict:
    if it.phrase:
        return {"multi_match": {"query": it.text, "type": "phrase", "fields": FIELDS}}
    singles = [f for f in it.forms if " " not in f]
    phrases = [f for f in it.forms if " " in f]
    should = []
    if singles:
        if any(_CJK.search(f) for f in singles):        # no word boundaries: match the characters as a phrase
            should += [{"multi_match": {"query": f, "type": "phrase", "fields": FIELDS}} for f in singles]
        else:
            should.append({"multi_match": {"query": " ".join(singles), "operator": "or", "fields": FIELDS}})
    should += [{"multi_match": {"query": p, "type": "phrase", "fields": FIELDS}} for p in phrases]
    return should[0] if len(should) == 1 else {"bool": {"should": should, "minimum_should_match": 1}}


def os_query(q: Query, start: pd.Timestamp, end: pd.Timestamp) -> dict:
    alts = []
    for a in q.alternatives:
        alts.append({"bool": {"must": [_clause(i) for i in a["must"]], "must_not": [_clause(i) for i in a["not"]]}})
    match = alts[0] if len(alts) == 1 else {"bool": {"should": alts, "minimum_should_match": 1}}
    rng = {"range": {"published_at": {"gte": pd.Timestamp(start).tz_convert("UTC").isoformat(), "lt": pd.Timestamp(end).tz_convert("UTC").isoformat()}}}
    return {"bool": {"filter": [rng, match]}}


def snippet(content, limit: int = 900) -> str:
    """The opening of an article body (many articles have no summary field): whitespace collapsed, cut at a sentence end."""
    t = re.sub(r"\s+", " ", content or "").strip()
    if len(t) <= limit:
        return t
    cut = t[:limit]
    i = cut.rfind(". ")
    return cut[:i + 1] if i > limit // 2 else cut.rsplit(" ", 1)[0]


class OSReader:
    """Read-only OpenSearch access: `_search` and `_search/scroll` only."""

    def __init__(self, url: Optional[str] = None, user: Optional[str] = None, password: Optional[str] = None, index: str = "full-articles",
                 verify: Optional[bool] = None, timeout: float = 25.0):
        self.url = (url or os.environ.get("NEWS_OS_URL") or "").rstrip("/")
        self.user = user or os.environ.get("NEWS_OS_USER")
        self.password = password or os.environ.get("NEWS_OS_PASSWORD")
        self.index = index
        v = os.environ.get("NEWS_OS_VERIFY_CERTS", "false") if verify is None else str(verify)
        self.verify = str(v).lower() in ("1", "true", "yes")
        self.timeout = timeout

    @property
    def configured(self) -> bool:
        return bool(self.url)

    def _post(self, path: str, body: dict) -> dict:
        import requests
        if not self.verify:
            import urllib3
            urllib3.disable_warnings(urllib3.exceptions.InsecureRequestWarning)       # the cluster uses a self-signed certificate
        if not (path.startswith(f"/{self.index}/_search") or path.startswith("/_search/scroll")):
            raise PermissionError("read-only client: only _search is allowed")
        if not self.url:
            raise KeywordError("keyword search is not configured (NEWS_OS_URL)")
        r = requests.post(self.url + path, json=body, auth=(self.user, self.password) if self.user else None, verify=self.verify, timeout=self.timeout)
        if r.status_code >= 400:
            raise RuntimeError(f"OpenSearch HTTP {r.status_code}")
        return r.json()

    def search_ids(self, q: Query, start: pd.Timestamp, end: pd.Timestamp, max_hits: int = MAX_HITS) -> dict:
        """-> {"total": matching articles, "keys": [(source_table, article_id), ...] (newest read first), "truncated": bool}"""
        body = {"size": PAGE, "_source": False, "stored_fields": "_none_", "docvalue_fields": ["article_id", "source_table"],
                "sort": ["_doc"], "track_total_hits": True, "timeout": "20s", "query": os_query(q, start, end)}
        j = self._post(f"/{self.index}/_search?scroll=1m", body)
        total = int(j["hits"]["total"]["value"])
        keys = []
        while True:
            hits = j["hits"]["hits"]
            for h in hits:
                f = h.get("fields") or {}
                if f.get("article_id") and f.get("source_table"):
                    keys.append((f["source_table"][0], str(f["article_id"][0])))
            if not hits or len(keys) >= max_hits or not j.get("_scroll_id"):
                break
            j = self._post("/_search/scroll", {"scroll": "1m", "scroll_id": j["_scroll_id"]})
        return {"total": total, "keys": keys[:max_hits], "truncated": total > len(keys[:max_hits])}

    def texts(self, pairs: list) -> dict:
        """{(source_table, article_id): {"title", "summary"}} for up to ~50 articles (used for summaries)."""
        if not pairs:
            return {}
        ids = sorted({str(a) for _, a in pairs})
        body = {"size": min(len(ids) * 3, 300), "_source": ["title", "summary", "content", "article_id", "source_table"],
                "query": {"bool": {"filter": [{"terms": {"article_id": ids}}]}}}
        j = self._post(f"/{self.index}/_search", body)
        want = {(s, str(a)) for s, a in pairs}
        out = {}
        for h in j["hits"]["hits"]:
            s = h.get("_source") or {}
            k = (s.get("source_table"), str(s.get("article_id")))
            if k in want and k not in out:
                out[k] = {"title": s.get("title") or "", "summary": (s.get("summary") or "").strip() or snippet(s.get("content"))}
        return out


# ---------------------------------------------------------------------------------------------------------------------------------
# which stories are about the keyword
# ---------------------------------------------------------------------------------------------------------------------------------
def story_matches(mem: pd.DataFrame, keys: list, start_ts: float, end_ts: float, min_share: float, min_matches: int) -> pd.DataFrame:
    """Per story of `mem` (columns story_id, source_table, article_id, ts): matching articles in the period, all articles in the period, share.
    A story qualifies when it has >= min_matches matching articles and they are >= min_share of its articles in the period - a story that only
    mentions the word in passing therefore stays out."""
    if not len(mem) or not keys:
        return pd.DataFrame(columns=["story_id", "n_match", "n_period", "share", "qualifies"]).set_index("story_id")
    m = mem[(mem["ts"] >= start_ts) & (mem["ts"] < end_ts)]
    kdf = pd.DataFrame(keys, columns=["source_table", "article_id"]).drop_duplicates()
    kdf["article_id"] = kdf["article_id"].astype(str)
    mm = m.assign(article_id=m["article_id"].astype(str))
    hit = mm.merge(kdf.assign(_hit=1), on=["source_table", "article_id"], how="left")["_hit"].fillna(0).to_numpy()
    mm = mm.assign(_hit=hit)
    g = mm.groupby("story_id")["_hit"].agg(n_match="sum", n_period="size")
    g["share"] = g["n_match"] / g["n_period"]
    g["qualifies"] = (g["n_match"] >= min_matches) & (g["share"] >= min_share)
    return g
