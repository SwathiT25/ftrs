"""v2 trending (READ-ONLY): chains are the stories; the ranking code is the existing `news_trending.trending` with the v2 weights
and the components it does not compute itself.

Components (percentile ranks inside the view; a component with no data for a story is dropped and the weights renormalised -
never counted as zero; same convention as before):
  volume, breadth, growth, recency, evidence   exactly as in news_trending (articles / publishers in the window, ln((a+1)/(a_prev+1)),
                                               hours since the latest article, the pipeline's own FDR-controlled tests)
  velocity   new publishers + new countries that appear in the window for the first time in this chain, averaged (as ranks) with their
             change against the previous window of the same length (spread acceleration)
  phase      where the story is in its life from the chain's per-window counts: rising 1.0, emerging .9, peaking .7, fading .3, ended 0
  impact     severity (share of GDELT events that are material conflict, Goldstein scale) and the size of the shift in GDELT document
             tone against the chain's OWN earlier coverage (so the generally negative level of security news cancels out); each only
             where enough tone-bearing articles exist (v2_tone_min_articles / v2_tone_min_coverage), otherwise dropped

Nothing here writes anything. GDELT tone/Goldstein are the inputs read once by the v2 build into `article_tone`.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Callable, Optional

import warnings

import numpy as np
import pandas as pd

from . import news_chains as CH
from . import news_config as C
from . import news_relevance as NR
from . import news_trending as TR
from . import stats_primitives as S
from .news_store import Store

SLOT_H = None   # window length is read from the parameters


@dataclass
class V2Data:
    trend: TR.TrendData
    chains: pd.DataFrame = field(default_factory=pd.DataFrame)       # indexed by chain_id
    cwm: dict = field(default_factory=dict)                          # chain_id -> chain_window_metrics rows (window_start ascending)
    old_ids: dict = field(default_factory=dict)                      # chain_id -> first-release event ids (for the pipeline's own tests)
    first_pub: pd.DataFrame = field(default_factory=pd.DataFrame)    # story_id, ts: first appearance of a publisher in the chain
    first_cty: pd.DataFrame = field(default_factory=pd.DataFrame)    # story_id, ts: first appearance of a (located) country in the chain
    episodes: pd.DataFrame = field(default_factory=pd.DataFrame)


def ready(st: Store) -> bool:
    """True when the v2 tables exist and hold at least one chain (otherwise the caller falls back to the first-release ranking)."""
    try:
        # checked without touching the table, so that a missing table / missing privilege cannot abort the reader's transaction
        ok = st.scalar("SELECT to_regclass('chain') IS NOT NULL AND has_table_privilege(to_regclass('chain'), 'select') "
                       "AND to_regclass('chain_window_metrics') IS NOT NULL AND has_table_privilege(to_regclass('chain_window_metrics'), 'select') "
                       "AND to_regclass('window_cluster_member') IS NOT NULL AND has_table_privilege(to_regclass('window_cluster_member'), 'select') "
                       "AND to_regclass('episode') IS NOT NULL AND has_table_privilege(to_regclass('episode'), 'select')")
        return bool(ok) and bool(st.scalar("SELECT count(*) FROM chain WHERE COALESCE(is_event, true)"))
    except Exception:
        return False


def load(st: Store, P: Optional[dict] = None) -> V2Data:
    P = P or C.PARAMS
    ch = st.df("SELECT * FROM chain WHERE COALESCE(is_event, true)")          # events only (every chain >= 2 articles is stored)
    empty = V2Data(TR.TrendData(pd.DataFrame(), pd.DataFrame(), pd.NaT, pd.NaT, 0))
    if not len(ch):
        return empty
    mem = st.df("""SELECT c.chain_id AS story_id, c.cluster_id, f.cluster_id AS old_event_id, m.source_table, m.article_id, f.published_at,
                          f.source_domain, f.title, f.url, f.has_label, f.domain_id, f.topic_id, f.category_id, f.subtopic_id,
                          g.ev_country_iso, g.ev_place, g.loc_status, g.geo_inconsistent
                   FROM window_cluster c JOIN window_cluster_member m USING (cluster_id)
                   JOIN article_fact f ON f.source_table = m.source_table AND f.article_id = m.article_id
                   LEFT JOIN article_geo g ON g.source_table = m.source_table AND g.article_id = m.article_id
                   WHERE c.chain_id IN (SELECT chain_id FROM chain WHERE COALESCE(is_event, true))""")
    if not len(mem):
        return empty
    mem["published_at"] = pd.to_datetime(mem["published_at"], utc=True)
    mem["ts"] = TR.epoch_seconds(mem["published_at"])
    mem["event_id"] = mem["cluster_id"]
    g = mem.groupby("story_id")
    sd = pd.DataFrame({"n_articles": g.size(), "n_publishers": g["source_domain"].nunique(), "first_ts": g["ts"].min(), "last_ts": g["ts"].max()})
    cid = ch.set_index("chain_id")
    sd["event_ids"] = g["cluster_id"].agg(lambda s: sorted(set(s))).reindex(sd.index)
    sd["title"] = cid["name"].reindex(sd.index)
    sd["ref_sim"] = cid["ref_sim"].reindex(sd.index)
    sd["ref_votes"] = [NR.parse_votes(v) for v in cid["ref_votes"].reindex(sd.index)]
    for tier, col in (("domain", "domain_id"), ("topic", "topic_id"), ("category", "category_id"), ("subtopic", "subtopic_id")):
        sd[tier] = cid[col].reindex(sd.index) if col in cid else None
    sd["tax_status"] = cid["tax_status"].reindex(sd.index).fillna("unlabelled")
    sd["country"] = cid["country_iso"].reindex(sd.index)
    sd["n_located"] = cid["n_located"].reindex(sd.index).fillna(0).astype(int)
    sd["loc_share"] = cid["loc_share"].reindex(sd.index).astype(float)
    sd["n_in_country"] = (sd["loc_share"] * sd["n_located"]).round().fillna(0).astype(int)
    sd["place"] = cid["place"].reindex(sd.index)
    sd = sd.reset_index()
    # centroid of the largest window cluster of each chain: lets the view fold two chains that are really the same story
    cen = st.df("""SELECT chain_id, centroid FROM (SELECT chain_id, centroid, row_number() OVER (PARTITION BY chain_id ORDER BY n_articles DESC, cluster_id) rn
                   FROM window_cluster WHERE chain_id IN (SELECT chain_id FROM chain WHERE COALESCE(is_event, true))) x WHERE rn = 1""")
    pos = {c: i for i, c in enumerate(sd["story_id"])}
    V = np.zeros((len(sd), C.EMBEDDING_DIM), dtype=np.float32)
    for r in cen.itertuples():
        if r.chain_id in pos and r.centroid is not None:
            v = np.frombuffer(r.centroid, dtype=np.float16).astype(np.float32)
            n = float(np.linalg.norm(v))
            if n > 0:
                V[pos[r.chain_id]] = v / n
    trend = TR.TrendData(sd, mem, mem["published_at"].max(), mem["published_at"].min(), int(len(ch)), V, list(sd["story_id"]))
    cw = st.df("SELECT * FROM chain_window_metrics ORDER BY chain_id, window_start")
    cw["window_start"] = pd.to_datetime(cw["window_start"], utc=True)
    fp = mem.groupby(["story_id", "source_domain"])["ts"].min().reset_index()
    loc = mem[(mem["loc_status"] == "located") & mem["ev_country_iso"].notna()]
    fc = loc.groupby(["story_id", "ev_country_iso"])["ts"].min().reset_index()
    # the pipeline's tests (emerging event, new development) are stored under the chain id; tests made before the single clustering are stored
    # under the first-release event id of the same articles - both are looked up, so the older period keeps its evidence
    old = {k: sorted(set(v) | {k}) for k, v in mem[mem["old_event_id"].notna()].groupby("story_id")["old_event_id"]}
    for k in sd["story_id"]:
        old.setdefault(k, [k])
    ep = st.df("SELECT * FROM episode")
    for c in ("start_at", "end_at", "peak_at"):
        ep[c] = pd.to_datetime(ep[c], utc=True)
    return V2Data(trend, cid, {k: v.reset_index(drop=True) for k, v in cw.groupby("chain_id")}, old, fp, fc, ep)


# --------------------------------------------------------------------------
# per-story values at the view's end time
# --------------------------------------------------------------------------
def phase_at(df: pd.DataFrame, as_of: pd.Timestamp, P: dict) -> dict:
    """Episode phase, decay and saturation of the chain as seen at `as_of` (so a past period is judged by what was known then). A
    window that is still filling (as_of inside it) is left out when there is an earlier one, so a half-filled window cannot read as 'fading'."""
    hours, gap = int(P["v2_window_hours"]), P["v2_episode_gap_windows"]
    ws = pd.to_datetime(df["window_start"], utc=True)
    last = CH.window_start(as_of, hours)
    if as_of < last + pd.Timedelta(hours=hours) - pd.Timedelta(minutes=30) and (ws < last).any():
        last = last - pd.Timedelta(hours=hours)
    d = df[ws <= last]
    if not len(d):
        return {"phase": None}
    slots = pd.date_range(ws[ws <= last].min(), last, freq=f"{hours}h")
    c = pd.Series(d["n_articles"].to_numpy(), index=pd.to_datetime(d["window_start"], utc=True)).reindex(slots, fill_value=0).to_numpy(dtype=float)
    nz = np.flatnonzero(c > 0)
    if not len(nz):
        return {"phase": None}
    eps = CH.split_episodes(c[nz[0]:nz[-1] + 1], gap)
    a, b = eps[-1]
    off = int(nz[0])
    cur = c[off + a:off + b + 1]
    out = {"phase": CH.phase_of(cur, off + b, len(c) - 1, gap), "episode_start": slots[off + a],
           "episode_end": slots[off + b] + pd.Timedelta(hours=hours), "episode_peak": slots[off + a + int(np.argmax(cur))]}
    out.update(CH.decay_stats(cur, hours))
    return out


def _wavg(values, weights):
    v, w = np.asarray(values, dtype=float), np.asarray(weights, dtype=float)
    ok = np.isfinite(v) & (w > 0)
    return float((v[ok] * w[ok]).sum() / w[ok].sum()) if ok.any() else np.nan


class Ranker:
    """Holds the per-story numbers that `extra` computes so that `enrich` can explain them in the card."""

    def __init__(self, data: V2Data, P: dict):
        self.d, self.P, self.info = data, P, {}

    # ---- the components that news_trending does not know -------------------------------------------------------------
    def extra(self, rows: list, as_of: pd.Timestamp, W_h: float) -> dict:
        P, d = self.P, self.d
        hours = int(P["v2_window_hours"])
        sids = [x["story"].story_id for x in rows]
        T, W = as_of.timestamp(), W_h * 3600.0

        def count(df, lo, hi):
            if not len(df):
                return pd.Series(dtype=int)
            m = df[df["story_id"].isin(sids) & (df["ts"] > lo) & (df["ts"] <= hi)]
            return m.groupby("story_id").size()
        p0, p1 = count(d.first_pub, T - W, T), count(d.first_pub, T - 2 * W, T - W)
        c0, c1 = count(d.first_cty, T - W, T), count(d.first_cty, T - 2 * W, T - W)
        vel, acc, phase, sev, shift = [], [], [], [], []
        w_lo, w_hi = as_of - pd.Timedelta(hours=W_h), as_of
        for x in rows:
            sid = x["story"].story_id
            v0 = int(p0.get(sid, 0)) + int(c0.get(sid, 0))
            v1 = int(p1.get(sid, 0)) + int(c1.get(sid, 0))
            vel.append(float(v0))
            acc.append(float(v0 - v1))
            inf = {"new_publishers": int(p0.get(sid, 0)), "new_countries": int(c0.get(sid, 0)),
                   "prev_new_publishers": int(p1.get(sid, 0)), "prev_new_countries": int(c1.get(sid, 0))}
            df = d.cwm.get(sid)
            if df is not None and len(df):
                ph = phase_at(df, as_of, P)
                inf.update(ph)
                phase.append(P["v2_phase_score"].get(ph.get("phase"), np.nan) if ph.get("phase") else np.nan)
                end = df["window_start"] + pd.Timedelta(hours=hours)
                cur = df[(end > w_lo) & (df["window_start"] <= w_hi)]
                prev = df[end <= w_lo]
                s, sh = self._impact(cur, prev, inf)
            else:
                phase.append(np.nan)
                s, sh = np.nan, np.nan
            sev.append(s)
            shift.append(sh)
            self.info[sid] = inf
        rv, ra = S.rank_pct(vel), S.rank_pct(acc)
        rs, rh = S.rank_pct(sev), S.rank_pct(np.abs(shift))
        with warnings.catch_warnings():
            warnings.simplefilter("ignore", RuntimeWarning)         # all-NaN column -> NaN (that component is dropped for the story)
            velocity = np.nanmean(np.vstack([rv, ra]), axis=0) if len(rows) else np.array([])
            impact = np.nanmean(np.vstack([rs, rh]), axis=0) if len(rows) else np.array([])
        return {"velocity": list(velocity), "phase": phase, "impact": list(impact)}

    def _impact(self, cur: pd.DataFrame, prev: pd.DataFrame, inf: dict) -> tuple[float, float]:
        P = self.P
        n_cur = float(cur["n_articles"].sum()) if len(cur) else 0.0
        mat = _wavg(cur["material_share"], cur["n_articles"]) if len(cur) else np.nan
        gold = _wavg(cur["goldstein_mean"], cur["n_articles"]) if len(cur) else np.nan
        parts = [v for v in (mat, float(np.clip(-gold / 10.0, 0, 1)) if np.isfinite(gold) else np.nan) if np.isfinite(v)]
        sev = float(np.mean(parts)) if parts else np.nan
        inf["severity"] = {"material_share": None if not np.isfinite(mat) else mat, "goldstein": None if not np.isfinite(gold) else gold}
        tn_c = float(cur["tone_n"].sum()) if len(cur) else 0.0
        tn_p = float(prev["tone_n"].sum()) if len(prev) else 0.0
        n_prev = float(prev["n_articles"].sum()) if len(prev) else 0.0
        ok = (tn_c >= P["v2_tone_min_articles"] and tn_p >= P["v2_tone_min_articles"] and n_cur > 0 and n_prev > 0
              and tn_c / n_cur >= P["v2_tone_min_coverage"] and tn_p / n_prev >= P["v2_tone_min_coverage"])
        shift = np.nan
        if ok:
            t_c, t_p = _wavg(cur["tone_mean"], cur["tone_n"]), _wavg(prev["tone_mean"], prev["tone_n"])
            if np.isfinite(t_c) and np.isfinite(t_p):
                shift = t_c - t_p
                inf["tone"] = {"current": t_c, "previous": t_p, "shift": shift, "n_current": int(tn_c), "n_previous": int(tn_p)}
        return sev, shift

    # ---- explanation on the card -------------------------------------------------------------------------------------
    def enrich(self, story: dict) -> None:
        sid, inf = story["story_id"], self.info.get(story["story_id"], {})
        ch = self.d.chains.loc[sid] if sid in self.d.chains.index else None
        ep = self.d.episodes[self.d.episodes["chain_id"] == sid]
        epn = None
        if len(ep):
            e = ep.sort_values("start_at").iloc[-1]
            epn = {"name": e["name"], "start": e["start_at"].isoformat(), "end": e["end_at"].isoformat(), "peak_articles": int(e["peak_articles"]),
                   "n_episodes": int(len(ep))}
        story["chain"] = {"id": sid, "keywords": [k for k in str(ch["keywords"] or "").split(", ") if k] if ch is not None else [],
                          "n_windows": int(len(self.d.cwm.get(sid, []))), "n_clusters": int(ch["n_clusters"]) if ch is not None else None,
                          "phase": inf.get("phase"), "episode": epn,
                          "half_life_days": inf.get("half_life_days") if inf.get("decay_ok") else None,
                          "saturation_pct": inf.get("saturation_pct") if inf.get("decay_ok") else None}
        story["spread"] = {k: inf.get(k) for k in ("new_publishers", "new_countries", "prev_new_publishers", "prev_new_countries")}
        story["tone"] = inf.get("tone")
        story["severity"] = inf.get("severity")
        r = story["reasons"]
        n = story["chain"]["n_windows"]
        if inf.get("phase"):
            r.append(f"Storyline of {n} half-day window{'s' if n != 1 else ''}; now {inf['phase']}"
                     + (f" (episode “{epn['name']}”)." if epn else "."))
        if inf.get("new_publishers") is not None:
            r.append(f"Spreading: {inf['new_publishers']} new publishers and {inf['new_countries']} new countries reached this story in the window "
                     f"(previous window: {inf['prev_new_publishers']} and {inf['prev_new_countries']}).")
        t = inf.get("tone")
        if t:
            r.append(f"Tone of the coverage moved from {t['previous']:+.1f} to {t['current']:+.1f} "
                     f"({'more negative' if t['shift'] < 0 else 'less negative'}; GDELT document tone, {t['n_current']} articles now vs {t['n_previous']} before).")
        sv = inf.get("severity") or {}
        if sv.get("material_share") is not None or sv.get("goldstein") is not None:
            bits = []
            if sv.get("material_share") is not None:
                bits.append(f"{100 * sv['material_share']:.0f}% of its GDELT events are material conflict")
            if sv.get("goldstein") is not None:
                bits.append(f"mean Goldstein score {sv['goldstein']:+.1f} (−10 most conflictual … +10 most cooperative)")
            r.append("Severity: " + "; ".join(bits) + ".")
        if story["chain"]["half_life_days"]:
            r.append(f"Decay: coverage halves about every {story['chain']['half_life_days']:.1f} days; roughly "
                     f"{story['chain']['saturation_pct']:.0f}% of the story's estimated total coverage is already published.")

    def evidence_fn(self, st: Store, names: dict) -> Callable:
        def fn(cands: list, as_of: pd.Timestamp, W_h: float) -> dict:
            mapped = [{**c, "event_ids": self.d.old_ids.get(c["story_id"], [])} for c in cands]
            return TR.pipeline_evidence(st, mapped, as_of, W_h, names)
        return fn


def trending(st: Store, data: V2Data, *, country=None, tax=None, window="3d", date_from=None, date_to=None, top_n=None,
             scope_name="", names=None, P: Optional[dict] = None, restrict: Optional[set] = None) -> dict:
    """Same arguments and result shape as `news_trending.trending`; stories are chains. Adds `chain`, `spread`, `tone`, `severity`
    and `components` to each story."""
    P = P or C.PARAMS
    rk = Ranker(data, P)
    res = TR.trending(data.trend, country=country, tax=tax, window=window, date_from=date_from, date_to=date_to, top_n=top_n,
                      scope_name=scope_name, names=names, P=P, evidence_fn=rk.evidence_fn(st, names or {}), enrich=rk.enrich,
                      weights=P["v2_weights"], extra=rk.extra, restrict=restrict)
    res["engine"] = "v2"
    return res
