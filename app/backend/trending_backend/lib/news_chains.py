"""v2 core (pure numpy/pandas, no I/O): frozen half-day window clusters, links between windows, chains' episodes and names.

Why (docs/NEWS_ENGINE_V2_DESIGN.md): the first-release clusters kept absorbing articles for up to 72 h, so a centroid drifts, a large
cluster can swallow related sub-stories and the same story can be split in fragments. Here
  * a WINDOW (12 h, by published_at) is clustered on its own and then frozen: clustering is a pure function of the window's
    articles, so it can be re-run and gives the same result; nothing is carried from one window to the next;
  * clusters of different windows are LINKED (a child picks its best parent among the previous 7 days) into a CHAIN = one storyline;
  * a chain's activity is cut into EPISODES (onset -> peak -> decay); every chain and episode gets a deterministic name.

Window clustering (seed based): every member must be within `v2_window_cos` of the cluster's SEED article, so a cluster cannot
chain its way outward (single-linkage) nor drift (centroid-linkage). Seeds are the articles with most near neighbours. One
refinement pass cuts loose members (cosine to their cluster centroid < `v2_cohesion_floor`) and re-attaches them to the nearest
centroid or leaves them alone; a cluster above `v2_cluster_cap` is split by 2-means.
"""
from __future__ import annotations

import hashlib
import math
import re
from typing import Optional

import numpy as np
import pandas as pd

from . import news_config as C
from . import stats_primitives as S
from .news_cluster import _cluster_compute_backend

# --------------------------------------------------------------------------
# windows
# --------------------------------------------------------------------------
def window_start(ts, hours: int = 12) -> pd.Timestamp:
    t = pd.Timestamp(ts)
    t = t.tz_localize("UTC") if t.tzinfo is None else t.tz_convert("UTC")
    return t.floor(f"{int(hours)}h")


def windows_between(t0, t1, hours: int = 12) -> list[pd.Timestamp]:
    """Window starts covering [t0, t1)."""
    s, end, step = window_start(t0, hours), pd.Timestamp(t1), pd.Timedelta(hours=hours)
    end = end.tz_localize("UTC") if end.tzinfo is None else end.tz_convert("UTC")
    out = []
    while s < end:
        out.append(s)
        s += step
    return out


# --------------------------------------------------------------------------
# window clustering
# --------------------------------------------------------------------------
def neighbour_graph(U: np.ndarray, thr: float, block: int = 2048) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    """All ordered pairs (i, j), i != j, with cosine >= thr, as (rows, cols, sims). Exact; block-wise matrix products."""
    n = len(U)
    backend, torch = _cluster_compute_backend()
    Ut = torch.as_tensor(np.ascontiguousarray(U), device="cuda") if backend == "cuda" else None
    rr, cc, ss = [], [], []
    for i in range(0, n, block):
        if Ut is not None:
            with torch.inference_mode():
                Sb = (Ut[i:i + block] @ Ut.T).cpu().numpy()
        else:
            Sb = U[i:i + block] @ U.T
        r, c = np.nonzero(Sb >= thr)
        ok = (r + i) != c
        r, c = r[ok], c[ok]
        rr.append(r + i); cc.append(c); ss.append(Sb[r, c])
    if not rr:
        z = np.zeros(0, dtype=np.int64)
        return z, z, np.zeros(0, dtype=np.float32)
    return np.concatenate(rr), np.concatenate(cc), np.concatenate(ss)


def _renumber(labels: np.ndarray) -> np.ndarray:
    return np.unique(labels, return_inverse=True)[1].astype(np.int64)


def centroids(U: np.ndarray, labels: np.ndarray) -> np.ndarray:
    """Unit centroid of every label 0..k-1 (labels must be contiguous)."""
    k = int(labels.max()) + 1
    order = np.argsort(labels, kind="stable")
    sl = labels[order]
    starts = np.flatnonzero(np.r_[True, sl[1:] != sl[:-1]])
    sums = np.add.reduceat(U[order], starts, axis=0)
    Cm = np.zeros((k, U.shape[1]), dtype=np.float32)
    Cm[sl[starts]] = sums
    nrm = np.linalg.norm(Cm, axis=1, keepdims=True)
    return np.divide(Cm, nrm, out=np.zeros_like(Cm), where=nrm > 0)


def _refine(U: np.ndarray, labels: np.ndarray, thr: float, floor: float) -> np.ndarray:
    k = int(labels.max()) + 1
    size = np.bincount(labels, minlength=k)
    Cm = centroids(U, labels)
    coh = np.einsum("ij,ij->i", U, Cm[labels])
    free = ((size[labels] >= 2) & (coh < floor)) | (size[labels] == 1)
    if not free.any():
        return labels
    solid = np.where(free, -1, labels)
    solid_ids = np.flatnonzero(np.bincount(solid[solid >= 0], minlength=k) >= 2)
    out = labels.copy()
    nxt = k
    free_idx = np.flatnonzero(free)
    if solid_ids.size:
        remap = {int(c): j for j, c in enumerate(solid_ids)}
        sub = np.array([remap[int(c)] if int(c) in remap else -1 for c in solid[solid >= 0]])
        keep = np.flatnonzero(solid >= 0)
        keep = keep[sub >= 0]
        Cs = centroids(U[keep], np.array([remap[int(c)] for c in solid[keep]]))
        for b in range(0, len(free_idx), 2048):
            idx = free_idx[b:b + 2048]
            Sb = U[idx] @ Cs.T
            j = Sb.argmax(axis=1)
            ok = Sb[np.arange(len(idx)), j] >= thr
            out[idx[ok]] = solid_ids[j[ok]]
            for i in idx[~ok]:
                out[i] = nxt
                nxt += 1
    else:
        for i in free_idx:
            out[i] = nxt
            nxt += 1
    return _renumber(out)


def _split_large(U: np.ndarray, labels: np.ndarray, cap: int) -> np.ndarray:
    labels = labels.copy()
    nxt = int(labels.max()) + 1
    queue = [c for c in np.flatnonzero(np.bincount(labels)) if (labels == c).sum() > cap]
    while queue:
        c = queue.pop()
        idx = np.flatnonzero(labels == c)
        X = U[idx]
        cen = X.mean(axis=0)
        cen /= (np.linalg.norm(cen) or 1.0)
        a = X[int(np.argmin(X @ cen))]
        b = X[int(np.argmin(X @ a))]
        side = None
        for _ in range(5):
            side = (X @ b) > (X @ a)
            if side.all() or (~side).all():
                break
            a, b = X[~side].mean(axis=0), X[side].mean(axis=0)
            a /= (np.linalg.norm(a) or 1.0)
            b /= (np.linalg.norm(b) or 1.0)
        if side is None or side.all() or (~side).all():
            continue                                    # cannot be split: leave it
        labels[idx[side]] = nxt
        for cc in (c, nxt):
            if (labels == cc).sum() > cap:
                queue.append(cc)
        nxt += 1
    return _renumber(labels)


def seed_cluster(U: np.ndarray, P: Optional[dict] = None) -> np.ndarray:
    """Cluster label per row of U (unit vectors, rows in a fixed order). Deterministic for a given order."""
    P = P or C.PARAMS
    n = len(U)
    if n == 0:
        return np.zeros(0, dtype=np.int64)
    U = np.ascontiguousarray(U, dtype=np.float32)
    rows, cols, _ = neighbour_graph(U, P["v2_window_cos"])
    o = np.argsort(rows, kind="stable")
    rows, cols = rows[o], cols[o]
    indptr = np.r_[0, np.cumsum(np.bincount(rows, minlength=n))]
    deg = np.diff(indptr)
    labels = np.full(n, -1, dtype=np.int64)
    cid = 0
    for s in np.lexsort((np.arange(n), -deg)):              # densest first, then earliest
        if labels[s] >= 0:
            continue
        nb = cols[indptr[s]:indptr[s + 1]]
        nb = nb[labels[nb] < 0]
        labels[nb] = cid
        labels[s] = cid
        cid += 1
    labels = _refine(U, labels, P["v2_window_cos"], P["v2_cohesion_floor"])
    return _split_large(U, labels, P["v2_cluster_cap"])


def cluster_id_for(window, first_key: str) -> str:
    return "wc_" + hashlib.sha1(f"{pd.Timestamp(window).isoformat()}|{first_key}".encode()).hexdigest()[:16]


def chain_id_for(cluster_id: str) -> str:
    return "ch_" + hashlib.sha1(cluster_id.encode()).hexdigest()[:14]


# --------------------------------------------------------------------------
# titles
# --------------------------------------------------------------------------
_STOP = frozenset("""the and for with from that this have has had are was were will would could should about after before over into than then
their there which while what when where who whom his her its our your they them also been being more most said says say new news
amid per via not but all any can may out off one two""".split())
_TOKEN = re.compile(r"[a-z][a-z'\-]{2,}")


def title_tokens(title) -> frozenset:
    if not isinstance(title, str):
        return frozenset()
    return frozenset(t for t in _TOKEN.findall(title.lower()) if t not in _STOP)


def clean_title(title) -> str:
    """Strip a trailing ' - Publisher' / ' | Publisher' / ' – Publisher' suffix."""
    if not isinstance(title, str):
        return ""
    t = re.sub(r"\s+[\-|–—]\s+[^\-|–—]{2,40}$", "", title.strip())
    return t[:200]


# --------------------------------------------------------------------------
# linking
# --------------------------------------------------------------------------
def _codes(a: pd.Series, b: pd.Series) -> tuple[np.ndarray, np.ndarray]:
    both = pd.concat([a, b], ignore_index=True)
    cod, _ = pd.factorize(both)          # NaN/None -> -1
    return cod[:len(a)], cod[len(a):]


def is_template(n_articles: int, n_publishers: int, P: Optional[dict] = None) -> bool:
    """A 'story' that is really a feed: many look-alike items from very few sources (earnings-call transcripts, CVE records, horoscopes,
    shareholder-alert spam). A real event is reported by many outlets, each about once, so publishers / articles stays high."""
    P = P or C.PARAMS
    if n_articles < P["v2_template_min_n"]:
        return False
    r = n_publishers / n_articles
    return r < P["v2_template_ratio"] or (r < P["v2_template_ratio_few"] and n_publishers <= P["v2_template_few_pubs"])


def link_window(new: pd.DataFrame, Un: np.ndarray, pool: pd.DataFrame, Up: np.ndarray, Ua: np.ndarray,
                P: Optional[dict] = None) -> tuple[pd.DataFrame, pd.DataFrame]:
    """Parents for the clusters of ONE window among `pool` (the previous `v2_link_lookback_windows` windows).

    new:  cluster_id, first_seen, last_seen, domain_id, topic_id, category_id, country_iso, tokens   (+ Un, unit centroids)
    pool: same columns + chain_id                                                                    (+ Up centroids, Ua = unit centroid of the
                                                                                                       FIRST cluster of each pool row's chain)
    Score = cos + .03*[same topic] + .03*[same category] + .03*[same country] + .10*jaccard(title words) - .0003*gap_hours.
    A pair needs cos >= v2_link_cos (+ v2_link_unassigned_extra when either cluster has no agreed domain), a matching domain
    when both have one, score >= v2_link_score and - drift guard - cosine >= v2_link_anchor_cos to the chain's first cluster.
    -> (assign: cluster_id, parent_id, chain_id (None = starts a new chain), score, cos ;  links: child_id, parent_id, kind, score, cos, components)"""
    P = P or C.PARAMS
    n = len(new)
    empty = pd.DataFrame(columns=["child_id", "parent_id", "kind", "score", "cos", "components"])
    assign = pd.DataFrame({"cluster_id": new["cluster_id"].to_numpy(), "parent_id": None, "chain_id": None,
                           "score": np.nan, "cos": np.nan})
    if n == 0 or len(pool) == 0:
        return assign, empty
    lo = P["v2_link_cos"]
    ii, jj, cs = [], [], []
    for b in range(0, n, 1024):
        Sb = Un[b:b + 1024] @ Up.T
        r, c = np.nonzero(Sb >= lo)
        ii.append(r + b); jj.append(c); cs.append(Sb[r, c])
    ii, jj, cs = np.concatenate(ii), np.concatenate(jj), np.concatenate(cs)
    if not len(ii):
        return assign, empty
    dn, dp = _codes(new["domain_id"], pool["domain_id"])
    tn, tp = _codes(new["topic_id"], pool["topic_id"])
    kn, kp = _codes(new["category_id"], pool["category_id"])
    yn, yp = _codes(new["country_iso"], pool["country_iso"])
    d_i, d_j = dn[ii], dp[jj]
    ok = ~((d_i >= 0) & (d_j >= 0) & (d_i != d_j))                                  # different agreed domains never link
    if "chain_start" in pool.columns and pool["chain_start"].notna().any():          # blob control: a chain stops absorbing after v2_chain_max_days
        epoch = pd.Timestamp(0, tz="UTC")
        start = (pd.to_datetime(pool["chain_start"], utc=True) - epoch).dt.total_seconds().to_numpy()          # NaN = unknown -> no limit
        fn = (pd.to_datetime(new["first_seen"], utc=True) - epoch).dt.total_seconds().to_numpy()
        age = fn[ii] - start[jj]
        ok &= ~(np.isfinite(age) & (age > P["v2_chain_max_days"] * 86400.0))
    ok &= ~(((d_i < 0) | (d_j < 0)) & (cs < lo + P["v2_link_unassigned_extra"]))    # unknown domain: stricter
    ii, jj, cs, d_i = ii[ok], jj[ok], cs[ok], d_i[ok]
    if not len(ii):
        return assign, empty
    topic_eq = ((tn[ii] >= 0) & (tn[ii] == tp[jj])).astype(float)
    cat_eq = ((kn[ii] >= 0) & (kn[ii] == kp[jj])).astype(float)
    cty_eq = ((yn[ii] >= 0) & (yn[ii] == yp[jj])).astype(float)
    tok_n, tok_p = new["tokens"].to_numpy(), pool["tokens"].to_numpy()
    jac = np.fromiter((len(tok_n[i] & tok_p[j]) / len(tok_n[i] | tok_p[j]) if (tok_n[i] or tok_p[j]) else 0.0
                       for i, j in zip(ii, jj)), dtype=float, count=len(ii))
    first_n = new["first_seen"].astype("int64").to_numpy() / 1e9
    last_p = pool["last_seen"].astype("int64").to_numpy() / 1e9
    gap_h = np.maximum(0.0, (first_n[ii] - last_p[jj]) / 3600.0)
    score = cs + 0.03 * topic_eq + 0.03 * cat_eq + 0.03 * cty_eq + 0.10 * jac - 0.0003 * gap_h
    anc = np.einsum("ij,ij->i", Un[ii], Ua[jj])
    good = (score >= P["v2_link_score"]) & (anc >= P["v2_link_anchor_cos"])
    if not good.any():
        return assign, empty
    df = pd.DataFrame({"i": ii[good], "j": jj[good], "score": score[good], "cos": cs[good], "topic": topic_eq[good],
                       "category": cat_eq[good], "country": cty_eq[good], "jac": jac[good], "gap_h": gap_h[good],
                       "anchor": anc[good]})
    df["chain"] = pool["chain_id"].to_numpy()[df["j"].to_numpy()]
    df = df.sort_values(["i", "score", "j"], ascending=[True, False, True])
    best = df.groupby("i", sort=False).head(1)
    sec = df.merge(best[["i", "chain"]].rename(columns={"chain": "bchain"}), on="i")
    sec = sec[sec["chain"] != sec["bchain"]].groupby("i", sort=False).head(1)
    pid = pool["cluster_id"].to_numpy()
    cid = new["cluster_id"].to_numpy()

    def comp(r):
        return (f"cos={r.cos:.3f};topic={int(r.topic)};category={int(r.category)};country={int(r.country)};"
                f"title_jaccard={r.jac:.2f};gap_h={r.gap_h:.1f};anchor_cos={r.anchor:.3f}")
    links = pd.concat([
        pd.DataFrame({"child_id": cid[best["i"]], "parent_id": pid[best["j"]], "kind": "primary", "score": best["score"].to_numpy(),
                      "cos": best["cos"].to_numpy(), "components": [comp(r) for r in best.itertuples()]}),
        pd.DataFrame({"child_id": cid[sec["i"]], "parent_id": pid[sec["j"]], "kind": "secondary", "score": sec["score"].to_numpy(),
                      "cos": sec["cos"].to_numpy(), "components": [comp(r) for r in sec.itertuples()]})], ignore_index=True)
    k = best["i"].to_numpy()
    assign.loc[k, "parent_id"] = pid[best["j"]]
    assign.loc[k, "chain_id"] = best["chain"].to_numpy()
    assign.loc[k, "score"] = best["score"].to_numpy()
    assign.loc[k, "cos"] = best["cos"].to_numpy()
    return assign, links


# --------------------------------------------------------------------------
# episodes, phase, decay, saturation  (counts are per window, from the chain's first to its last window, zeros included)
# --------------------------------------------------------------------------
def split_episodes(counts, gap: int = 2) -> list[tuple[int, int]]:
    """Inclusive (start, end) index pairs. An episode ends after `gap` empty windows (24 h at 12 h windows) and a NEW one begins
    when, after the story had fallen to <= 25 % of its peak, it rises again to >= max(3, 50 % of that peak)."""
    c = np.asarray(counts, dtype=float)
    act = np.flatnonzero(c > 0)
    if not len(act):
        return []
    eps, start, prev = [], int(act[0]), int(act[0])
    peak, low_after = c[act[0]], False
    for t in act[1:]:
        t = int(t)
        if t - prev - 1 >= gap:
            eps.append((start, prev)); start, peak, low_after = t, c[t], False
        else:
            if c[t] >= max(3.0, 0.5 * peak) and low_after:
                eps.append((start, prev)); start, peak, low_after = t, c[t], False
            else:
                peak = max(peak, c[t])
                low_after = low_after or c[t] <= 0.25 * peak
        prev = t
    eps.append((start, prev))
    return eps


def phase_of(c, end_idx: int, last_idx: int, gap: int = 2) -> str:
    """c: counts of ONE episode (first..last window); end_idx: that episode's last window index; last_idx: the latest window built."""
    c = np.asarray(c, dtype=float)
    if last_idx - end_idx >= gap:
        return "ended"
    p = int(np.argmax(c))
    n_active = int((c > 0).sum())
    if p == len(c) - 1 and n_active <= 2:
        return "emerging"
    if p == len(c) - 1:
        return "rising"
    cur = c[-1]
    if cur >= 0.8 * c[p]:
        return "peaking"
    return "fading"


def decay_stats(c, window_hours: float = 12.0) -> dict:
    """Exponential decay after the peak of ONE episode + the share of the story's estimated total already published.
    half_life_days is NULL unless >= 4 windows after the peak fit with a positive rate (stats_primitives.fit_exp_decay);
    saturation = cumulative / (cumulative + geometric tail of the last count at the fitted rate)."""
    c = np.asarray(c, dtype=float)
    out = {"half_life_days": np.nan, "decay_ok": False, "saturation_pct": np.nan}
    if len(c) < 5:
        return out
    p = int(np.argmax(c))
    fit = S.fit_exp_decay(c[p:], min_points=4)
    lam = fit.get("decay_lambda")
    if not fit.get("ok") or lam is None or not np.isfinite(lam) or lam <= 0:
        return out
    r = math.exp(-lam)
    cum = float(c.sum())
    tail = float(c[-1]) * r / (1 - r)
    out.update(half_life_days=math.log(2) / lam * window_hours / 24.0, decay_ok=True,
               saturation_pct=100.0 * cum / (cum + tail) if cum + tail > 0 else np.nan)
    return out


# --------------------------------------------------------------------------
# names
# --------------------------------------------------------------------------
def keywords_for(titles_by_chain: dict, top: int = 4) -> dict:
    """c-TF-IDF over the titles of every chain of the run: words frequent in this chain and rare in the others."""
    from collections import Counter
    tf = {k: Counter(w for t in v for w in title_tokens(t)) for k, v in titles_by_chain.items()}
    n = max(1, len(tf))
    df = Counter()
    for c in tf.values():
        df.update(c.keys())
    out = {}
    for k, c in tf.items():
        sc = sorted(((tfv * math.log((n + 1.0) / (df[w] + 1.0)), w) for w, tfv in c.items()), key=lambda x: (-x[0], x[1]))
        out[k] = [w for _, w in sc[:top]]
    return out


def tidy_place(place) -> Optional[str]:
    """'Kerala, Kerala, India' -> 'Kerala, India' (GDELT repeats a place whose region has the same name)."""
    if not isinstance(place, str) or not place.strip():
        return None
    out = []
    for p in (x.strip() for x in place.split(",")):
        if p and (not out or out[-1].lower() != p.lower()):
            out.append(p)
    return ", ".join(out) or None


def chain_name(rep_title, place: Optional[str]) -> str:
    t = clean_title(rep_title) or "(untitled story)"
    place = tidy_place(place)
    return f"{t} ({place})" if place and place.lower() not in t.lower() else t


def episode_name(name: str, phase: str, start, end) -> str:
    s, e = pd.Timestamp(start), pd.Timestamp(end)
    span = s.strftime("%d %b") if s.date() == e.date() else f"{s.strftime('%d %b')}-{e.strftime('%d %b')}"
    return f"{name} - {phase}, {span}"
