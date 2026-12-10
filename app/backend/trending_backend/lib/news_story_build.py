"""v2 build: window clusters -> chains -> episodes, written to the v2 tables of schema `news_engine` (lib/news_chains.py has the maths).

SAFETY (user rule: nothing but our own new tables is ever written):
  * PostgreSQL sources (`raw.*`, `tmc.*`, `news_media.*`) and OpenSearch are read through `news_sources.ReadOnlyPG` /
    `ReadOnlyOpenSearch`, which refuse anything but SELECT / search;
  * the existing tables of `news_engine` (article_fact, article_geo, event_cluster ...) are only READ;
  * every write goes through `_put` / `_del`, which refuse any table that is not in `news_store.V2_TABLES`.

Resumable and incremental: `v2_window_done` holds one row per window. A window is 'done' once it is older than its length + a grace
for late articles; younger windows are 'open' and are rebuilt (together with every later window, because links point backwards)
the next time. `run()` therefore does the whole history the first time and only the newest windows afterwards.
"""
from __future__ import annotations

import datetime as dt
import os
import time
from pathlib import Path
from typing import Optional

import numpy as np
import pandas as pd

from . import news_chains as CH
from . import news_config as C
from . import news_relevance as NR
from .news_cluster import DIM, valid_vector
from .news_store import V2_TABLES, V2_VIEWS, Store, now_utc
from .news_taxonomy import assign_paths

GRACE_H = 6
DONE_DRIFT_MIN, DONE_DRIFT_SHARE = 5, 0.005        # a closed window is rebuilt only when its article count moved by more than max(5, 0.5 %)
KEEP_VECTOR_FILES = 4
VEC_DIR = C.STATE_DIR / "v2_vec"

ART_SQL = """SELECT f.source_table, f.article_id, f.os_id, f.published_at, f.source_domain, f.title, f.url, f.domain_id, f.topic_id,
                    f.category_id, f.subtopic_id, f.gdelt_event_id, g.ev_country_iso, g.loc_status, g.ev_place
             FROM article_fact f LEFT JOIN article_geo g USING (source_table, article_id)
             WHERE NOT COALESCE(f.is_duplicate, false) AND f.published_at >= ? AND f.published_at < ?
             ORDER BY f.published_at, f.source_table, f.article_id"""


def _put(st: Store, table: str, df: pd.DataFrame, replace_all: bool = True) -> int:
    if table not in V2_TABLES:
        raise PermissionError(f"v2 may only write its own tables, not {table!r}")
    return st.upsert(table, df, replace_all=replace_all)


def _del(st: Store, table: str, where: str, params: Optional[list] = None) -> None:
    if table not in V2_TABLES:
        raise PermissionError(f"v2 may only delete from its own tables, not {table!r}")
    st.delete_where(table, where, params)


def _py_ts(t) -> dt.datetime:
    return pd.Timestamp(t).to_pydatetime()


# --------------------------------------------------------------------------
# embeddings: read-only from OpenSearch, with a small on-disk cache so that a window that is rebuilt is not fetched again
# --------------------------------------------------------------------------
def _vec_file(w0) -> Path:
    return VEC_DIR / f"{pd.Timestamp(w0):%Y%m%dT%H}.npz"


def _load_vec_cache(w0) -> tuple[dict, set]:
    f = _vec_file(w0)
    if not f.exists():
        return {}, set()
    try:
        z = np.load(f, allow_pickle=False)
        return dict(zip(z["ids"].tolist(), z["vec"])), set(z["miss"].tolist())
    except Exception:
        return {}, set()


def _save_vec_cache(w0, vecs: dict, miss: set) -> None:
    VEC_DIR.mkdir(parents=True, exist_ok=True)
    ids = list(vecs)
    tmp = _vec_file(w0).with_suffix(".tmp.npz")
    np.savez(tmp, ids=np.array(ids, dtype=str), miss=np.array(sorted(miss), dtype=str),
             vec=np.stack([vecs[i] for i in ids]) if ids else np.zeros((0, DIM), dtype=np.float16))
    os.replace(tmp, _vec_file(w0))


def _prune_vec_cache(keep: int = KEEP_VECTOR_FILES) -> None:
    if VEC_DIR.exists():
        for f in sorted(VEC_DIR.glob("*.npz"))[:-keep]:
            f.unlink(missing_ok=True)


def fetch_vectors(osc, df: pd.DataFrame, w0, log=print) -> tuple[np.ndarray, np.ndarray]:
    """-> (unit float32 matrix aligned with df, boolean mask of rows that have a valid vector). Vectors are rounded to float16 once
    (as cached), so a rebuilt window sees exactly what the first build saw."""
    vecs, miss = _load_vec_cache(w0)
    need = [o for o in df["os_id"].tolist() if o not in vecs and o not in miss]
    for i in range(0, len(need), 2000):
        chunk = need[i:i + 2000]
        hits = osc.fetch_by_ids(chunk, include_embedding=True, batch=200)
        for o in chunk:
            h = hits.get(o)
            v, _ = valid_vector((h or {}).get("_source", {}).get("embedding") if h else None)
            if v is None:
                miss.add(o)
            else:
                vecs[o] = v.astype(np.float16)
    if need:
        _save_vec_cache(w0, vecs, miss)
    ok = np.array([o in vecs for o in df["os_id"]], dtype=bool)
    U = np.zeros((len(df), DIM), dtype=np.float32)
    if ok.any():
        U[ok] = np.stack([vecs[o] for o in df["os_id"][ok]]).astype(np.float32)
        nrm = np.linalg.norm(U[ok], axis=1, keepdims=True)
        U[ok] = U[ok] / np.where(nrm > 0, nrm, 1.0)
    return U, ok


# --------------------------------------------------------------------------
# tone / severity inputs (GDELT, read-only): GKG tone per document, events' Goldstein scale and quad class
# --------------------------------------------------------------------------
GKG_SQL = ("SELECT m.article_id, g.v1_5tone FROM tmc.article_gkg_map m JOIN raw.gdelt_gkg g ON g.gkgrecordid = m.gkgrecordid "
           "WHERE m.source_table = %s AND m.article_id = ANY(%s)")
EV_SQL = "SELECT globaleventid, avgtone, goldsteinscale, quadclass FROM raw.gdelt_events WHERE globaleventid = ANY(%s)"


def _f(x):
    try:
        v = float(x)
        return v if np.isfinite(v) else None
    except (TypeError, ValueError):
        return None


def parse_gkg_tone(s) -> Optional[tuple]:
    """GKG V1.5TONE = tone, positive, negative, polarity, activity ref density, self/group density, word count."""
    if not isinstance(s, str):
        return None
    p = s.split(",")
    if len(p) < 3:
        return None
    t, pos, neg = _f(p[0]), _f(p[1]), _f(p[2])
    return None if t is None else (t, pos, neg)


def ensure_tone(st: Store, pg, d: pd.DataFrame, batch: int = 4000, log=print) -> int:
    """Fetch tone for the articles of `d` that have no article_tone row yet (read-only on the sources). Returns rows written.
    Articles with neither a GKG record nor a GDELT event get an 'none' row so that they are not asked for again."""
    keys = d[["source_table", "article_id"]].drop_duplicates()
    st.con.register("_k", keys)
    try:
        todo = st.df("SELECT k.source_table, k.article_id FROM _k k LEFT JOIN article_tone t USING (source_table, article_id) "
                     "WHERE t.article_id IS NULL")
    finally:
        st.con.unregister("_k")
    if not len(todo):
        return 0
    todo = todo.merge(d[["source_table", "article_id", "gdelt_event_id"]].drop_duplicates(["source_table", "article_id"]),
                      on=["source_table", "article_id"], how="left")
    gkg: dict = {}
    for t, g in todo.groupby("source_table"):
        ids = [int(x) for x in g["article_id"]]
        for i in range(0, len(ids), batch):
            for r in pg.query(GKG_SQL, (t, ids[i:i + batch])):
                p = parse_gkg_tone(r["v1_5tone"])
                if p:
                    gkg[(t, int(r["article_id"]))] = p
    evs: dict = {}
    eids = sorted({str(e) for e in todo["gdelt_event_id"].dropna()})
    for i in range(0, len(eids), batch):
        for r in pg.query(EV_SQL, (eids[i:i + batch],)):
            evs[str(r["globaleventid"])] = (_f(r["avgtone"]), _f(r["goldsteinscale"]), r["quadclass"])
    rows = []
    for r in todo.itertuples():
        k = (r.source_table, int(r.article_id))
        e = evs.get(str(r.gdelt_event_id)) if isinstance(r.gdelt_event_id, str) else None
        g = gkg.get(k)
        if g:
            tone, pos, neg, src = g[0], g[1], g[2], "gkg"
        elif e and e[0] is not None:
            tone, pos, neg, src = e[0], None, None, "event"
        else:
            tone, pos, neg, src = None, None, None, "none"
        rows.append({"source_table": r.source_table, "article_id": int(r.article_id), "tone": tone, "positive": pos, "negative": neg,
                     "goldstein": e[1] if e else None, "quad_class": int(e[2]) if e and e[2] is not None else None,
                     "src": src, "fetched_at": now_utc()})
    out = pd.DataFrame(rows)
    _put(st, "article_tone", out, replace_all=True)
    return len(out)


# --------------------------------------------------------------------------
# one window -> cluster rows
# --------------------------------------------------------------------------
def _mode(s: pd.Series):
    s = s.dropna()
    return s.value_counts().index[0] if len(s) else None


def _place_mode(s: pd.Series, n_located: int, P: dict):
    """The place most articles agree on - or None: a place needs >= v2_place_min_n articles and >= v2_place_min_share of the located ones
    (otherwise the story name carries no place rather than a wrong one)."""
    s = s.dropna()
    if not len(s):
        return None
    vc = s.value_counts()
    return vc.index[0] if (vc.iloc[0] >= P["v2_place_min_n"] and vc.iloc[0] >= P["v2_place_min_share"] * max(1, n_located)) else None


def cluster_rows(d: pd.DataFrame, U: np.ndarray, labels: np.ndarray, w0, ref, run_id: str, P: dict) -> tuple[pd.DataFrame, pd.DataFrame, np.ndarray]:
    """d: the window's articles (aligned with U/labels, tone columns attached). -> (window_cluster rows, member rows, centroid matrix)."""
    size = np.bincount(labels)
    keep = np.flatnonzero(size >= P["v2_min_cluster"])
    if not len(keep):
        return pd.DataFrame(), pd.DataFrame(), np.zeros((0, DIM), dtype=np.float32)
    cen = CH.centroids(U, labels)
    d = d.assign(lab=labels, sim=np.einsum("ij,ij->i", U, cen[labels]), key=d["source_table"] + "-" + d["article_id"].astype(str))
    d = d[d["lab"].isin(set(keep.tolist()))]
    # blob control: a cluster that is a feed / template (many look-alike items from very few sources) is not a story
    pub = d.groupby("lab")["source_domain"].nunique()
    n_ = d.groupby("lab").size()
    tmpl = {lab for lab in n_.index if CH.is_template(int(n_[lab]), int(pub[lab]), P)}
    if tmpl:
        d = d[~d["lab"].isin(tmpl)]
        if not len(d):
            return pd.DataFrame(), pd.DataFrame(), np.zeros((0, DIM), dtype=np.float32)
    g = d.groupby("lab")
    out = pd.DataFrame({"n_articles": g.size(), "n_publishers": g["source_domain"].nunique(),
                        "first_seen": g["published_at"].min(), "last_seen": g["published_at"].max()})
    rep = d.loc[g["sim"].idxmax()].set_index("lab")
    out["rep_source_table"], out["rep_article_id"] = rep["source_table"], rep["article_id"]
    out["rep_title"], out["rep_url"] = rep["title"], rep["url"]
    first_key = g["key"].min()
    out["cluster_id"] = [CH.cluster_id_for(w0, k) for k in first_key.reindex(out.index)]
    tx = assign_paths(d.assign(cid=d["lab"]), "cid", min_agreement=P["taxonomy_min_agreement"])
    out["domain_id"], out["topic_id"], out["category_id"] = tx["domain"], tx["topic"], tx["category"]
    out["tax_status"] = tx["tax_status"]
    loc = d[(d["loc_status"] == "located") & d["ev_country_iso"].notna()]
    if len(loc):
        cnt = loc.groupby(["lab", "ev_country_iso"]).size().rename("n").reset_index().sort_values(["lab", "n", "ev_country_iso"], ascending=[True, False, True])
        top = cnt.groupby("lab").head(1).set_index("lab")
        tot = cnt.groupby("lab")["n"].sum()
        pl = loc.merge(top[["ev_country_iso"]].rename(columns={"ev_country_iso": "tc"}).reset_index(), on="lab")
        pl = pl[pl["ev_country_iso"] == pl["tc"]]
        place = pl.groupby("lab")["ev_place"].agg(lambda s: _place_mode(s, int(tot.get(s.name, len(s))), P))
    else:                                       # nothing located in this window: no country, no place
        top = pd.DataFrame({"ev_country_iso": pd.Series(dtype=object), "n": pd.Series(dtype=int)}, index=pd.Index([], name="lab"))
        tot, place = pd.Series(dtype=int), pd.Series(dtype=object)
    out["country_iso"] = top["ev_country_iso"].reindex(out.index)
    out["n_located"] = tot.reindex(out.index).fillna(0).astype(int)
    out["loc_share"] = (top["n"] / tot).reindex(out.index) if len(tot) else np.nan
    out["place"] = place.reindex(out.index)
    # tone: GKG per article; event-level tone (shared by every article of the event) is counted once per event
    gk = d[d["src"] == "gkg"][["lab", "tone"]]
    ev = d[d["src"] == "event"].drop_duplicates(["lab", "gdelt_event_id"])[["lab", "tone"]]
    tp = pd.concat([gk, ev]).dropna()
    tg = tp.groupby("lab")["tone"].agg(["mean", "size"])
    out["tone_mean"], out["tone_n"] = tg["mean"].reindex(out.index), tg["size"].reindex(out.index).fillna(0).astype(int)
    ge = d[d["goldstein"].notna()].drop_duplicates(["lab", "gdelt_event_id"])
    out["goldstein_mean"] = ge.groupby("lab")["goldstein"].mean().reindex(out.index)
    out["material_share"] = ge.assign(m=(ge["quad_class"] == 4).astype(float)).groupby("lab")["m"].mean().reindex(out.index)
    out["window_start"] = pd.Timestamp(w0)
    out = out.sort_index()
    Ck = cen[out.index.to_numpy()]
    out["ref_sim"], out["ref_votes"] = np.nan, None
    if ref is not None:
        sim, votes = NR.score_vectors(ref, Ck)
        out["ref_sim"], out["ref_votes"] = sim, votes
    C16 = Ck.astype(np.float16)
    out["centroid"] = [c.tobytes() for c in C16]
    out["run_id"] = run_id
    mem = d[["source_table", "article_id", "lab", "sim"]].rename(columns={"sim": "sim"}).copy()
    mem["cluster_id"] = out["cluster_id"].reindex(mem["lab"]).to_numpy()
    mem = mem[["source_table", "article_id", "cluster_id", "sim"]]
    out = out.reset_index(drop=True)
    return out, mem, C16.astype(np.float32)


# --------------------------------------------------------------------------
# the build
# --------------------------------------------------------------------------
class Builder:
    def __init__(self, st: Store, pg, osc, ref=None, P: Optional[dict] = None, log=print, run_id: Optional[str] = None):
        self.st, self.pg, self.osc, self.ref, self.P, self.log = st, pg, osc, ref, P or C.PARAMS, log
        self.run_id = run_id or now_utc().strftime("v2_%Y%m%dT%H%M%SZ")
        self.hours = int(self.P["v2_window_hours"])
        self.pool = pd.DataFrame()                 # clusters of the look-back windows
        self.Up = np.zeros((0, DIM), dtype=np.float32)
        self.anchor: dict[str, tuple[str, np.ndarray]] = {}    # chain_id -> (anchor cluster id, its unit centroid)
        self.chain_start: dict = {}                    # chain_id -> first_seen of its anchor cluster (blob control: a chain has a maximum age)
        self.newest: Optional[pd.Timestamp] = None      # newest published_at in article_fact (set by run())
        self.stats = {"windows": 0, "articles": 0, "no_vector": 0, "clusters": 0, "linked": 0, "new_chains": 0, "tone_rows": 0}

    def grant_reader(self) -> None:
        """Let the dashboard's read-only role see the v2 tables (best effort: the engine role owns them; no role / no right -> skip)."""
        try:
            roles = [r for r in ("news_engine_reader", "news_engine_app") if self.st.scalar("SELECT count(*) FROM pg_roles WHERE rolname = ?", [r])]
            if roles:
                from . import news_article as ART
                from . import news_meta as META
                with self.st.tx():
                    for t in list(V2_TABLES) + list(V2_VIEWS) + ["engine_meta", "reference", "article", "bell_feedback", "article_cluster"] + list(META.LEGACY) + list(ART.LEGACY):
                        for r in roles:      # the old first-release views (article_cluster) are owned by news_engine_app and read the per-article views
                            self.st.con.execute(f"GRANT SELECT ON {t} TO {r}")
        except Exception as e:
            self.log(f"[v2] could not grant read access to news_engine_reader ({type(e).__name__}): the dashboard falls back to the first-release ranking until that grant exists")

    # ---- progress ---------------------------------------------------------------------------------------------------
    def status(self) -> dict:
        return {pd.Timestamp(r[0]).tz_convert("UTC"): r[1] for r in self.st.con.execute("SELECT window_start, status FROM v2_window_done").fetchall()}

    def rollback_from(self, w0) -> set:
        """Remove the v2 rows of every window >= w0 (they are rebuilt); returns the chain ids that lost clusters."""
        st = self.st
        chains = {r[0] for r in st.con.execute("SELECT DISTINCT chain_id FROM window_cluster WHERE window_start >= ? AND chain_id IS NOT NULL",
                                              [_py_ts(w0)]).fetchall()}
        with st.tx():
            w = [_py_ts(w0)]
            _del(st, "window_cluster_member", "cluster_id IN (SELECT cluster_id FROM window_cluster WHERE window_start >= ?)", w)
            _del(st, "window_cluster", "window_start >= ?", w)
            _del(st, "v2_window_done", "window_start >= ?", w)
        return chains

    # ---- link pool --------------------------------------------------------------------------------------------------
    def load_pool(self, before) -> None:
        lo = pd.Timestamp(before) - pd.Timedelta(hours=self.hours * self.P["v2_link_lookback_windows"])
        df = self.st.df("SELECT cluster_id, window_start, first_seen, last_seen, centroid, rep_title, domain_id, topic_id, category_id, "
                        "country_iso, chain_id, anchor_cluster_id FROM window_cluster WHERE window_start >= ? AND window_start < ? "
                        "AND chain_id IS NOT NULL ORDER BY window_start, cluster_id", [_py_ts(lo), _py_ts(before)])
        self.pool = pd.DataFrame()
        self.Up = np.zeros((0, DIM), dtype=np.float32)
        self.anchor = {}
        self.chain_start = {}
        if not len(df):
            return
        self.Up = np.stack([np.frombuffer(b, dtype=np.float16) for b in df["centroid"]]).astype(np.float32)
        df["tokens"] = df["rep_title"].map(CH.title_tokens)
        self.pool = df.drop(columns=["centroid"]).reset_index(drop=True)
        need = sorted(set(df["anchor_cluster_id"].dropna()))
        for i in range(0, len(need), 5000):
            ids = need[i:i + 5000]
            a = self.st.df("SELECT cluster_id, chain_id, centroid, first_seen FROM window_cluster WHERE cluster_id IN (%s)" % ",".join("?" * len(ids)), ids)
            for r in a.itertuples():
                self.anchor[r.chain_id] = (r.cluster_id, np.frombuffer(r.centroid, dtype=np.float16).astype(np.float32))
                self.chain_start[r.chain_id] = pd.Timestamp(r.first_seen)

    def _trim_pool(self, w0) -> None:
        lo = pd.Timestamp(w0) - pd.Timedelta(hours=self.hours * self.P["v2_link_lookback_windows"])
        if len(self.pool):
            keep = (self.pool["window_start"] >= lo).to_numpy()
            self.pool, self.Up = self.pool[keep].reset_index(drop=True), self.Up[keep]

    # ---- one window -------------------------------------------------------------------------------------------------
    def build_window(self, w0) -> set:
        st, P = self.st, self.P
        w1 = pd.Timestamp(w0) + pd.Timedelta(hours=self.hours)
        df = st.df(ART_SQL, [_py_ts(w0), _py_ts(w1)])
        U, ok = fetch_vectors(self.osc, df, w0, self.log)
        n_no = int((~ok).sum())
        d, U = df[ok].reset_index(drop=True), U[ok]
        self.stats["articles"] += len(d)
        self.stats["no_vector"] += n_no
        if not len(d):
            rows, mem, Cn = pd.DataFrame(), pd.DataFrame(), np.zeros((0, DIM), dtype=np.float32)
        else:
            try:
                self.stats["tone_rows"] += ensure_tone(st, self.pg, d, log=self.log)
            except Exception as e:           # tone is optional input: without it the tone/severity components are simply unavailable
                self.log(f"[v2] tone not read for {pd.Timestamp(w0):%Y-%m-%d %H:%M} ({type(e).__name__}: {str(e)[:120]}); continuing without it")
            keys = d[["source_table", "article_id"]].drop_duplicates()
            st.con.register("_k", keys)
            try:
                tone = st.df("SELECT t.source_table, t.article_id, t.tone, t.goldstein, t.quad_class, t.src FROM article_tone t "
                             "JOIN _k USING (source_table, article_id)")
            finally:
                st.con.unregister("_k")
            d = d.merge(tone, on=["source_table", "article_id"], how="left")
            d["src"] = d["src"].fillna("none")
            labels = CH.seed_cluster(U, P)
            rows, mem, Cn = cluster_rows(d, U, labels, w0, self.ref, self.run_id, P)
        touched = set()
        if len(rows):
            assign = self.link(rows, Cn, w0)
            rows = rows.merge(assign[["cluster_id", "parent_id", "chain_id", "anchor_cluster_id", "score"]], on="cluster_id")
            rows = rows.rename(columns={"parent_id": "parent_cluster_id", "score": "link_score"})
            touched = set(rows["chain_id"])
        with st.tx():
            if len(rows):
                _put(st, "window_cluster", rows[[c for c in st.columns("window_cluster") if c in rows.columns]])
                _put(st, "window_cluster_member", mem)
            # a window is closed once the INGESTED data has moved GRACE_H past its end (not by the wall clock: if the engine was down,
            # a window the data never reached must stay open and be rebuilt when its articles arrive)
            closed = self.newest is not None and self.newest >= w1 + pd.Timedelta(hours=GRACE_H)
            _put(st, "v2_window_done", pd.DataFrame([{"window_start": pd.Timestamp(w0), "status": "done" if closed else "open",
                                                      "n_articles": int(len(df)), "n_clustered": int(len(d)), "n_clusters": int(len(rows)),
                                                      "n_no_vector": n_no, "run_id": self.run_id, "finished_at": now_utc()}]))
        self.stats["windows"] += 1
        self.stats["clusters"] += int(len(rows))
        return touched

    def link(self, rows: pd.DataFrame, Cn: np.ndarray, w0) -> pd.DataFrame:
        P = self.P
        self._trim_pool(w0)
        new = rows[["cluster_id", "first_seen", "last_seen", "domain_id", "topic_id", "category_id", "country_iso", "rep_title"]].copy()
        new["tokens"] = new["rep_title"].map(CH.title_tokens)
        if len(self.pool):
            Ua = np.stack([self.anchor[c][1] if c in self.anchor else self.Up[i] for i, c in enumerate(self.pool["chain_id"])])
        else:
            Ua = np.zeros((0, DIM), dtype=np.float32)
        if len(self.pool):
            self.pool["chain_start"] = pd.to_datetime(self.pool["chain_id"].map(self.chain_start), utc=True)
        assign, _ = CH.link_window(new, Cn, self.pool, self.Up, Ua, P)
        anchors = []
        for i, r in enumerate(assign.itertuples()):
            if r.chain_id is None or (isinstance(r.chain_id, float) and np.isnan(r.chain_id)):
                cid = CH.chain_id_for(r.cluster_id)
                assign.at[i, "chain_id"] = cid
                self.anchor[cid] = (r.cluster_id, Cn[i])
                self.chain_start[cid] = pd.Timestamp(new["first_seen"].iloc[i])
                anchors.append(r.cluster_id)
                self.stats["new_chains"] += 1
            else:
                self.stats["linked"] += 1
            anchors_id = self.anchor[assign.at[i, "chain_id"]][0]
            assign.at[i, "anchor_cluster_id"] = anchors_id
        # extend the pool with this window's clusters
        add = new.drop(columns=["rep_title"]).assign(window_start=pd.Timestamp(w0), chain_id=assign["chain_id"].to_numpy(),
                                                     anchor_cluster_id=assign["anchor_cluster_id"].to_numpy())
        add = add[["cluster_id", "window_start", "first_seen", "last_seen", "domain_id", "topic_id", "category_id", "country_iso",
                   "chain_id", "anchor_cluster_id", "tokens"]]
        self.pool = pd.concat([self.pool, add], ignore_index=True) if len(self.pool) else add.reset_index(drop=True)
        self.Up = np.concatenate([self.Up, Cn]) if len(self.Up) else Cn
        return assign

    # ---- chains, episodes, per-window metrics -----------------------------------------------------------------------
    def assemble(self, chain_ids: set, last_window) -> dict:
        """(Re)compute chain, episode and chain_window_metrics rows for `chain_ids` from the stored window clusters.
        EVERY chain is stored (is_event marks the ones that count as events: >= 3 unique articles from >= 2 publishers); episodes and
        per-window metrics exist only for events."""
        st, P = self.st, self.P
        ids = sorted(chain_ids)
        res = {"chains": 0, "episodes": 0, "events": 0}
        hours = self.hours
        # exact duplicates per original article (one scan): n_copies / syndication share of a chain = copies of its member articles
        dd = st.df("SELECT dup_of, count(*) AS n FROM article_fact WHERE is_duplicate AND dup_of IS NOT NULL GROUP BY dup_of")
        dups = dict(zip(dd["dup_of"], dd["n"]))
        for b in range(0, len(ids), 4000):
            part = ids[b:b + 4000]
            ph = ",".join("?" * len(part))
            wc = st.df(f"SELECT cluster_id, chain_id, window_start, n_articles, n_publishers, first_seen, last_seen, rep_title, rep_url, rep_source_table, "
                       f"rep_article_id, place, ref_sim, ref_votes, tone_mean, tone_n, goldstein_mean, material_share FROM window_cluster WHERE chain_id IN ({ph})", part)
            mem = st.df(f"""SELECT c.chain_id, c.window_start, m.source_table || '-' || m.article_id AS akey, f.source_domain, f.domain_id, f.topic_id,
                                   f.category_id, f.subtopic_id, g.ev_country_iso, g.ev_adm1_code, g.loc_status, g.ev_place
                            FROM window_cluster c JOIN window_cluster_member m USING (cluster_id)
                            JOIN article_fact f ON f.source_table = m.source_table AND f.article_id = m.article_id
                            LEFT JOIN article_geo g ON g.source_table = m.source_table AND g.article_id = m.article_id
                            WHERE c.chain_id IN ({ph})""", part)
            r = self._assemble_part(part, wc, mem, last_window, hours, dups)
            for k in res:
                res[k] += r[k]
        return res

    def _assemble_part(self, part: list, wc: pd.DataFrame, mem: pd.DataFrame, last_window, hours: int, dups: dict) -> dict:
        st, P = self.st, self.P
        res = {"chains": 0, "episodes": 0, "events": 0}
        now = now_utc()
        wc["window_start"] = pd.to_datetime(wc["window_start"], utc=True)
        mem["window_start"] = pd.to_datetime(mem["window_start"], utc=True)
        tot = mem.groupby("chain_id").agg(n=("source_domain", "size"), p=("source_domain", "nunique"))
        is_ev = (tot["n"] >= P["v2_eligible_articles"]) & (tot["p"] >= P["v2_eligible_publishers"])
        cand = list(tot.index[is_ev])
        with st.tx():                                   # replace every row of these chains
            for tbl in ("chain", "episode", "chain_window_metrics"):
                for i in range(0, len(part), 1000):
                    chunk = part[i:i + 1000]
                    _del(st, tbl, "chain_id IN (%s)" % ",".join("?" * len(chunk)), chunk)
        if not len(tot):
            return res
        cwm = pd.DataFrame()
        eps_by_chain: dict = {}
        if cand:
            mem_c, wc_c = mem[mem["chain_id"].isin(cand)], wc[wc["chain_id"].isin(cand)]
            # ---- per chain x window (events only)
            gw = mem_c.groupby(["chain_id", "window_start"])
            cwm = pd.DataFrame({"n_articles": gw.size(), "n_publishers": gw["source_domain"].nunique()}).reset_index()
            pubs = mem_c[["chain_id", "window_start", "source_domain"]].drop_duplicates()
            first = pubs.groupby(["chain_id", "source_domain"])["window_start"].transform("min")
            newp = pubs[pubs["window_start"] == first].groupby(["chain_id", "window_start"]).size().rename("n_new_publishers")
            cty = mem_c[(mem_c["loc_status"] == "located") & mem_c["ev_country_iso"].notna()][["chain_id", "window_start", "ev_country_iso"]].drop_duplicates()
            cwm = cwm.merge(newp.reset_index(), on=["chain_id", "window_start"], how="left")
            if len(cty):
                fc = cty.groupby(["chain_id", "ev_country_iso"])["window_start"].transform("min")
                newc = cty[cty["window_start"] == fc].groupby(["chain_id", "window_start"]).size().rename("n_new_countries")
                cwm = cwm.merge(newc.reset_index(), on=["chain_id", "window_start"], how="left")
            else:                                   # nothing located: no country is ever new
                cwm["n_new_countries"] = 0
            cwm[["n_new_publishers", "n_new_countries"]] = cwm[["n_new_publishers", "n_new_countries"]].fillna(0).astype(int)
            # per window: tone weighted by its tone-bearing articles; Goldstein / material-conflict share weighted by articles of clusters that have them
            wn = wc_c["n_articles"].astype(float)
            w = pd.DataFrame({"chain_id": wc_c["chain_id"], "window_start": wc_c["window_start"],
                              "tone_n": wc_c["tone_n"], "tn": (wc_c["tone_mean"] * wc_c["tone_n"]),
                              "gw": wn.where(wc_c["goldstein_mean"].notna(), 0.0), "gs": wc_c["goldstein_mean"] * wn,
                              "mw": wn.where(wc_c["material_share"].notna(), 0.0), "ms": wc_c["material_share"] * wn})
            agg = w.groupby(["chain_id", "window_start"]).sum(min_count=1).reset_index()
            agg["tone_mean"] = agg["tn"] / agg["tone_n"].where(agg["tone_n"] > 0)
            agg["goldstein_mean"] = agg["gs"] / agg["gw"].where(agg["gw"] > 0)
            agg["material_share"] = agg["ms"] / agg["mw"].where(agg["mw"] > 0)
            agg["tone_n"] = agg["tone_n"].fillna(0).astype(int)
            cwm = cwm.merge(agg[["chain_id", "window_start", "tone_mean", "tone_n", "goldstein_mean", "material_share"]],
                            on=["chain_id", "window_start"], how="left")
        # ---- per chain (all chains)
        tx = assign_paths(mem.assign(cid=mem["chain_id"]), "cid", min_agreement=P["taxonomy_min_agreement"])
        loc = mem[(mem["loc_status"] == "located") & mem["ev_country_iso"].notna()]
        if len(loc):
            cnt = loc.groupby(["chain_id", "ev_country_iso"]).size().rename("n").reset_index().sort_values(["chain_id", "n", "ev_country_iso"], ascending=[True, False, True])
            top = cnt.groupby("chain_id").head(1).set_index("chain_id")
            ntot = cnt.groupby("chain_id")["n"].sum()
            pl = loc.merge(top[["ev_country_iso"]].rename(columns={"ev_country_iso": "tc"}).reset_index(), on="chain_id")
            pl = pl[pl["ev_country_iso"] == pl["tc"]]
            place = pl.groupby("chain_id")["ev_place"].agg(lambda s: _place_mode(s, int(ntot.get(s.name, len(s))), P))
            adm1 = pl.groupby("chain_id")["ev_adm1_code"].agg(_mode)
        else:                                   # nothing located in this part: no country, no place
            top = pd.DataFrame({"ev_country_iso": pd.Series(dtype=object), "n": pd.Series(dtype=int)}, index=pd.Index([], name="chain_id"))
            ntot, place, adm1 = pd.Series(dtype=int), pd.Series(dtype=object), pd.Series(dtype=object)
        copies = mem["akey"].map(dups).fillna(0).groupby(mem["chain_id"]).sum()
        big = wc.sort_values(["chain_id", "n_articles", "cluster_id"], ascending=[True, False, True]).groupby("chain_id").head(1).set_index("chain_id")
        titles = {k: list(v) for k, v in wc.groupby("chain_id")["rep_title"]}
        kw = CH.keywords_for(titles)
        rs = wc.dropna(subset=["ref_sim"]).assign(rw=lambda x: x["ref_sim"] * x["n_articles"]).groupby("chain_id").agg(
            rw=("rw", "sum"), n=("n_articles", "sum"), rmin=("ref_sim", "min"))
        votes: dict = {}
        for r in wc.dropna(subset=["ref_votes"]).itertuples():
            v = votes.setdefault(r.chain_id, {})
            for k, n in NR.parse_votes(r.ref_votes).items():
                v[k] = v.get(k, 0) + n
        gl = wc.groupby("chain_id").agg(first_seen=("first_seen", "min"), last_seen=("last_seen", "max"), n_clusters=("cluster_id", "size"))
        if len(cwm):
            ser = cwm.pivot(index="chain_id", columns="window_start", values="n_articles").fillna(0)
            slots = pd.date_range(ser.columns.min(), pd.Timestamp(last_window), freq=f"{hours}h")
            ser = ser.reindex(columns=slots, fill_value=0).fillna(0)
            last_i = len(slots) - 1
        cand_set = set(cand)
        chains, eps = [], []
        for cid in tot.index:
            plc = place.get(cid) if cid in place.index else None
            plc = plc if isinstance(plc, str) and plc else None          # NaN / empty -> no place
            name = CH.chain_name(big.at[cid, "rep_title"], plc)
            phase = hl = sat = cur_id = None
            hl_ok = False
            if cid in cand_set:
                cnts = ser.loc[cid].to_numpy()
                nz = np.flatnonzero(cnts > 0)
                sp = CH.split_episodes(cnts[nz[0]:nz[-1] + 1], P["v2_episode_gap_windows"])
                off = int(nz[0])
                ep_rows = []
                for k, (a, b) in enumerate(sp):
                    c_ep = cnts[off + a:off + b + 1]
                    ph = CH.phase_of(c_ep, off + b, last_i, P["v2_episode_gap_windows"])
                    s0, s1 = slots[off + a], slots[off + b] + pd.Timedelta(hours=hours)
                    pk = slots[off + a + int(np.argmax(c_ep))]
                    ep_rows.append({"episode_id": f"{cid}_e{k + 1}", "chain_id": cid, "name": CH.episode_name(name, ph, s0, s1 - pd.Timedelta(seconds=1)),
                                    "start_at": s0, "end_at": s1, "peak_at": pk, "peak_articles": int(c_ep.max()), "n_articles": int(c_ep.sum()),
                                    "phase": ph, "is_current": k == len(sp) - 1 and ph != "ended", "_c": c_ep})
                cur = ep_rows[-1]
                dec = CH.decay_stats(cur["_c"], hours)
                for e in ep_rows:
                    e.pop("_c")
                eps += ep_rows
                phase, hl, hl_ok, sat, cur_id = cur["phase"], dec["half_life_days"], bool(dec["decay_ok"]), dec["saturation_pct"], cur["episode_id"]
            t = tx.loc[cid]
            b_ = big.loc[cid]
            chains.append({
                "chain_id": cid, "name": name, "keywords": ", ".join(kw.get(cid, [])), "anchor_cluster_id": None,
                "first_seen": gl.at[cid, "first_seen"], "last_seen": gl.at[cid, "last_seen"], "n_clusters": int(gl.at[cid, "n_clusters"]),
                "n_articles": int(tot.at[cid, "n"]), "n_publishers": int(tot.at[cid, "p"]),
                "domain_id": t["domain"], "topic_id": t["topic"], "category_id": t["category"], "subtopic_id": t["subtopic"], "tax_status": t["tax_status"],
                "country_iso": top.at[cid, "ev_country_iso"] if cid in top.index else None,
                "n_located": int(ntot.get(cid, 0)), "loc_share": float(top.at[cid, "n"] / ntot[cid]) if cid in top.index else None,
                "place": plc, "ref_sim": float(rs.at[cid, "rw"] / rs.at[cid, "n"]) if cid in rs.index else None,
                "ref_min": float(rs.at[cid, "rmin"]) if cid in rs.index else None,
                "ref_votes": ",".join(f"{k}:{n}" for k, n in sorted(votes.get(cid, {}).items(), key=lambda kv: -kv[1])) or None,
                "phase": phase, "half_life_days": hl, "decay_ok": hl_ok, "saturation_pct": sat, "current_episode_id": cur_id,
                "is_event": cid in cand_set, "n_copies": int(copies.get(cid, 0)),
                "adm1_code": adm1.get(cid) if cid in adm1.index else None, "rep_url": b_["rep_url"],
                "rep_source_table": b_["rep_source_table"], "rep_article_id": b_["rep_article_id"],
                "run_id": self.run_id, "updated_at": now})
        anchors = self.st.df("SELECT chain_id, min(anchor_cluster_id) AS a FROM window_cluster WHERE chain_id IN (%s) GROUP BY chain_id"
                             % ",".join("?" * len(part)), list(part))
        chain_df = pd.DataFrame(chains)
        chain_df["anchor_cluster_id"] = chain_df["chain_id"].map(dict(zip(anchors["chain_id"], anchors["a"])))
        with st.tx():
            _put(st, "chain", chain_df)
            if eps:
                _put(st, "episode", pd.DataFrame(eps))
            if len(cwm):
                _put(st, "chain_window_metrics", cwm)
        res["chains"], res["episodes"], res["events"] = len(chain_df), len(eps), len(cand)
        return res

    def reassemble(self) -> dict:
        """Recompute chain / episode / chain_window_metrics for EVERY chain from the stored window clusters (no clustering, no OpenSearch)."""
        ids = {r[0] for r in self.st.con.execute("SELECT DISTINCT chain_id FROM window_cluster WHERE chain_id IS NOT NULL").fetchall()}
        last = self.st.scalar("SELECT max(window_start) FROM window_cluster")
        if not ids or last is None:
            return {"chains": 0, "episodes": 0, "dropped": 0}
        self.grant_reader()
        res = self.assemble(ids, pd.Timestamp(last).tz_convert("UTC"))
        self.log(f"[v2] reassembled {len(ids):,} chain ids: {res}")
        return res

    # ---- the whole thing --------------------------------------------------------------------------------------------
    def _window_counts(self, w_first, w_end) -> dict:
        """window start -> non-duplicate articles currently stored for it (what a build of that window would read)."""
        sec = self.hours * 3600
        df = self.st.df(f"SELECT floor(extract(epoch FROM published_at) / {sec}) AS k, count(*) AS n FROM article_fact "
                        "WHERE NOT COALESCE(is_duplicate, false) AND published_at >= ? AND published_at < ? GROUP BY 1",
                        [_py_ts(w_first), _py_ts(w_end)])
        return {pd.Timestamp(int(k) * sec, unit="s", tz="UTC"): int(n) for k, n in zip(df["k"], df["n"])}

    def run(self, t0, t1=None, max_windows: Optional[int] = None) -> dict:
        """Bring the windows of [t0, t1) up to date: build every window that is missing or whose stored article count no longer matches
        article_fact (new or late articles), and every window after the first of those (links point backwards). A window that is still
        open but unchanged is just closed once the ingested data has moved past it. At most `max_windows` windows per call (the rest
        follow on the next call). Nothing changed -> nothing is read from OpenSearch. `touched_chains` = chain ids whose rows were rebuilt."""
        t1 = t1 or now_utc()
        newest = self.st.scalar("SELECT max(published_at) FROM article_fact")
        self.newest = None if newest is None else pd.Timestamp(newest).tz_convert("UTC")
        self.touched_chains: set = set()
        self.grant_reader()
        wins = CH.windows_between(t0, t1, self.hours)
        if not wins:
            return {**self.stats, "chains": 0, "episodes": 0}
        rows = {pd.Timestamp(r[0]).tz_convert("UTC"): (r[1], r[2]) for r in
                self.st.con.execute("SELECT window_start, status, n_articles FROM v2_window_done").fetchall()}
        counts = self._window_counts(wins[0], wins[-1] + pd.Timedelta(hours=self.hours))
        step = pd.Timedelta(hours=self.hours)
        close_now = []
        todo_from = None
        for w in wins:
            rec = rows.get(w)
            stored, cur = (rec[1] or 0) if rec else 0, counts.get(w, 0)
            # a CLOSED window ignores a tiny drift (a handful of late or re-dated articles must not make every later window be rebuilt:
            # links point backwards); an OPEN window is rebuilt on any change
            tol = max(DONE_DRIFT_MIN, int(DONE_DRIFT_SHARE * stored)) if rec and rec[0] == "done" else 0
            if rec is None or abs(cur - stored) > tol:
                todo_from = w
                break
            if rec[0] != "done" and self.newest is not None and self.newest >= w + step + pd.Timedelta(hours=GRACE_H):
                close_now.append(w)
        if close_now:
            with self.st.tx():
                for w in close_now:
                    self.st.con.execute("UPDATE v2_window_done SET status = 'done', finished_at = ? WHERE window_start = ?", [now_utc(), _py_ts(w)])
        if todo_from is None:
            self.log("[v2] nothing to do")
            return {**self.stats, "chains": 0, "episodes": 0}
        todo = [w for w in wins if w >= todo_from]
        if max_windows:
            todo = todo[:max_windows]
        t_start = time.time()
        self.log(f"[v2] {len(todo)} window(s) from {todo_from} ({self.hours} h windows)")
        touched = self.rollback_from(todo_from)
        self.load_pool(todo_from)
        for w in todo:
            t = time.time()
            touched |= self.build_window(w)
            self.log(f"[v2] {w:%Y-%m-%d %H:%M} clusters={self.stats['clusters']} articles={self.stats['articles']} ({time.time() - t:.0f}s)")
            _prune_vec_cache()
        res = self.assemble(touched, todo[-1])
        self.touched_chains = set(touched)
        self.stats.update(res)
        self.stats["seconds"] = round(time.time() - t_start)
        self.log(f"[v2] done: {self.stats}")
        return dict(self.stats)
