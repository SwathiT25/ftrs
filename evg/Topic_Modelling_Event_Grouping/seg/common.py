"""T1 segmenter shared code: gold labels, decoding (+ the pipeline's deterministic overrides), metrics identical to news_split_pipeline/metrics.py.
Unit = numbered sentence-like unit from preprocess.prepare (ids 1-based). Labels per unit:
  news[i]  : 1 if the unit belongs to a news item (0 = non-news)
  link[i]  : 1 if unit i is a news unit that CONTINUES the item of the previous news unit (across non-news gaps); 0 = starts a new item (first news unit too)
The link head covers multi-range items (446 train items have >1 range). Only 2 of 3,258 articles interleave items (A B A), so no pointer head is needed."""
import re, json, sys, pathlib, collections
import numpy as np
sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))
import config

# same regexes as news_split_pipeline/preprocess.py (copied, read-only reference)
SEPARATOR_RE = re.compile(r"^\s*(\*\s*){3,}\s*$|^\s*[-=_]{3,}\s*$|^\s*(•\s*){3,}$")
BOILERPLATE_RE = re.compile(
    r"(read more|read live coverage|subscribe|sign up for|follow us|copyright|all rights reserved|"
    r"targeted news service|click here|advertisement|newsletter|download the app|privacy policy)", re.I)
MODEL_DIR = config.STORE / "seg_model"
BACKBONE = "answerdotai/ModernBERT-large"
MAX_TOK = 8192
FLAGS = ("is_separator", "boilerplate_hint", "duplicate_hint", "headline_list_hint")


def mk_unit(text, **kw):
    u = {"text": text, "is_separator": bool(SEPARATOR_RE.match(text)), "boilerplate_hint": bool(BOILERPLATE_RE.search(text)),
         "duplicate_hint": False, "headline_list_hint": False}
    u.update(kw)
    return u


def gold_from_ranges(n_units, item_ranges):
    """item_ranges: list (per item) of list of (start, end) 1-based inclusive. -> news[n], item[n] (-1 non-news), link[n]"""
    item = np.full(n_units, -1, int)
    for k, rgs in enumerate(item_ranges):
        for s, e in rgs:
            item[s - 1:e] = k
    news = (item >= 0).astype(int)
    link = np.zeros(n_units, int)
    prev = -1
    for i in range(n_units):
        if news[i]:
            if prev >= 0 and item[i] == item[prev]:
                link[i] = 1
            prev = i
    return news, item, link


def decode(p_news, p_link, units, news_thr=0.5, link_thr=0.5, overrides=True):
    """-> list of items [{'ranges': [(s,e),...], 'units': [...]}] with the pipeline's duplicate/headline-list override.
    p_news/p_link: arrays over units (p_link is meaningful for news units that have a previous news unit)."""
    n = len(units)
    isnews = [bool(p_news[i] >= news_thr) for i in range(n)]
    items, prev = [], -1
    for i in range(n):
        if not isnews[i]:
            continue
        if prev < 0 or p_link[i] < link_thr:
            items.append([i])
        else:
            items[-1].append(i)
        prev = i
    out = []
    for it in items:                                       # contiguous segments (= stage-1 ranges)
        segs, s = [], it[0]
        for a, b in zip(it, it[1:] + [None]):
            if b is None or b != a + 1:
                segs.append((s + 1, a + 1)); s = b
        out.append(segs)
    if overrides:
        # run_pipeline.py 163-170: a range made only of duplicate / headline-list units is non-news, unless that would remove every news range
        def flag(s, e):
            return all(units[j - 1].get("duplicate_hint") or units[j - 1].get("headline_list_hint") for j in range(s, e + 1))
        allr = [(s, e) for it in out for s, e in it]
        ov = [(s, e) for s, e in allr if flag(s, e)]
        if ov and len(ov) < len(allr):
            ovs = set(ov)
            out = [[r for r in it if r not in ovs] for it in out]
            out = [it for it in out if it]
    return [{"ranges": it} for it in out]


def starts(items):
    return sorted(min(s for s, e in it["ranges"]) for it in items)


def f1_boundaries(a, b, tol=1):
    """identical to metrics.py: boundaries = starts of news items after the first; match within +-tol units."""
    a, b = a[1:], b[1:]
    if not a and not b:
        return 1.0
    used, tp = set(), 0
    for x in a:
        for j, y in enumerate(b):
            if j not in used and abs(x - y) <= tol:
                used.add(j); tp += 1; break
    p = tp / len(a) if a else 1.0
    r = tp / len(b) if b else 1.0
    return 2 * p * r / (p + r) if p + r else 0.0


def score(pred_by_art, ref_by_art):
    """pred/ref: article_id -> list of items (each {'ranges': [...]}). Returns the gate metrics."""
    cm, bf, single, multi = [], [], [], []
    for a, ref in ref_by_art.items():
        pred = pred_by_art.get(a, [])
        cm.append(len(pred) == len(ref)); f = f1_boundaries(starts(pred), starts(ref)); bf.append(f)
        if len(ref) == 1:
            single.append(len(pred) >= 2)
        if len(ref) >= 2:
            multi.append((len(pred) == len(ref), f))
    return {"n_articles": len(cm), "count_match": round(float(np.mean(cm)), 3), "boundary_f1": round(float(np.mean(bf)), 3),
            "oversplit_rate(ref_n==1)": round(float(np.mean(single)), 3) if single else None, "n_single": len(single),
            "multi_story": {"n": len(multi), "count_match": round(float(np.mean([m[0] for m in multi])), 3) if multi else None,
                            "boundary_f1": round(float(np.mean([m[1] for m in multi])), 3) if multi else None}}


def load_refs(setname):
    """reference items per article for dev/heldout (store/refs_*.parquet; articles with 0 reference items get []) """
    import pandas as pd
    R = pd.read_parquet(config.STORE / f"refs_{setname}.parquet")
    A = pd.read_parquet(config.STORE / "articles.parquet"); A = A[A["set"] == setname]
    ref = {a: [] for a in A.article_id}
    for r in R.itertuples():
        ref[r.article_id].append({"ranges": [(int(s), int(e)) for s, e in r.ref_ranges]})
    return ref, A


def gemma_items(setname):
    import pandas as pd
    I = pd.read_parquet(config.STORE / "items.parquet"); I = I[I["set"] == setname]
    out = collections.defaultdict(list)
    for r in I.itertuples():
        out[r.article_id].append({"ranges": [tuple(x) for x in json.loads(r.ranges)]})
    return out
