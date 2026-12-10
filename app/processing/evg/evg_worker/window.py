"""Window stages: working set -> grouping (incremental, persistent ids) -> casualties -> severity -> stories -> dynamics.

The working set is the last WINDOW_DAYS of items (items_enriched shape + lane/event_time/time_basis) with their text embeddings.
It is a cache owned by the single-writer worker; the system of record is the Postgres schema. Files are replaced atomically.
"""
from __future__ import annotations

import datetime as dt
import json
import os
import shutil
import subprocess
import time
from pathlib import Path

import numpy as np
import pandas as pd

import stages

HERE = Path(__file__).resolve().parent
STATE = HERE / "state"
WORK = STATE / "work"
WINDOW_DAYS = 7
TME = stages.TME
PY = stages.PY


def _atomic_parquet(df: pd.DataFrame, path: Path) -> None:
    tmp = path.with_suffix(".tmp.parquet")
    df.to_parquet(tmp, index=False)
    os.replace(tmp, path)


def _atomic_npy(arr: np.ndarray, path: Path) -> None:
    tmp = path.with_suffix(".tmp.npy")
    np.save(tmp, arr)
    os.replace(tmp, path)


def load_working_set() -> tuple[pd.DataFrame, np.ndarray]:
    p, e = WORK / "items_window.parquet", WORK / "emb_window.npy"
    if p.exists() and e.exists():
        return pd.read_parquet(p), np.load(e)
    return pd.DataFrame(), np.zeros((0, 1024), np.float16)


def drop_unpersisted(evg_conn) -> int:
    """A slice that fails after the working set was updated but before its persist leaves items in the working set that were never stored. Events built on them would break the
    foreign key of event_members, so items without a stored row are taken out at the start of the next slice (their articles are not stored either, so the range is fetched
    again). Returns how many were dropped."""
    W, E = load_working_set()
    if not len(W):
        return 0
    uids = W.item_uid.tolist()
    have: set = set()
    cur = evg_conn.cursor()
    for i in range(0, len(uids), 5000):
        cur.execute("select item_uid from items where item_uid = any(%s)", (uids[i:i + 5000],))
        have |= {r[0] for r in cur.fetchall()}
    evg_conn.rollback()
    keep = W.item_uid.isin(have).values
    if keep.all():
        return 0
    rows = W.emb_row.values[keep]
    W2 = W[keep].reset_index(drop=True)
    W2["emb_row"] = np.arange(len(W2))
    _atomic_parquet(W2, WORK / "items_window.parquet")
    _atomic_npy(E[rows], WORK / "emb_window.npy")
    return int((~keep).sum())


def update_working_set(X_new: pd.DataFrame, E_new: np.ndarray, extra: pd.DataFrame, as_of: dt.date) -> tuple[pd.DataFrame, np.ndarray]:
    """Append the tick's items, drop items older than the window, re-index emb_row. `extra` = article_id -> lane,event_time,time_basis."""
    WORK.mkdir(parents=True, exist_ok=True)
    W, E = load_working_set()
    if len(X_new):
        N = X_new.merge(extra, on="article_id", how="left")
        N["emb_row"] = N["emb_row"].astype(int) + len(E)
        N["event_time"] = N["event_time"].astype(str)
        W = pd.concat([W, N], ignore_index=True) if len(W) else N
        E = np.concatenate([E, E_new.astype(np.float16)]) if len(E) else E_new.astype(np.float16)
    W = W.drop_duplicates("item_uid", keep="last")
    if len(W):
        cutoff = (as_of - dt.timedelta(days=WINDOW_DAYS)).isoformat()
        keep = (W.published_date.astype(str).str[:10] >= cutoff).values
        rows = W.emb_row.values[keep]
        W = W[keep].reset_index(drop=True)
        E = E[rows]
        W["emb_row"] = np.arange(len(W))
    _atomic_parquet(W, WORK / "items_window.parquet")
    _atomic_npy(E, WORK / "emb_window.npy")
    return W, E


def run_group(as_of: dt.date, *, verify_band: int = 0, stories: bool = True) -> dict:
    """group.run_daily in incremental mode against the previous window events (ids persist), with stories."""
    prev = WORK / "win_events.parquet"
    cmd = [PY, str(HERE / "group_runner.py"), str(STATE / "cache"), "--",
           "--items", str(WORK / "items_window.parquet"), "--emb-txt", str(WORK / "emb_window.npy"),
           "--as-of", as_of.isoformat(), "--window-days", str(WINDOW_DAYS)] + (["--stories"] if stories else []) + [
           "--out-prefix", str(WORK / "win_events")]          # file name must contain 'events' (stories path = replace('events','stories'))
    if prev.exists():
        cmd += ["--prev-events", str(prev)]
    if verify_band:
        cmd += ["--verify-band", str(verify_band)]
    t = time.time()
    env = dict(os.environ, OMP_NUM_THREADS="4", MKL_NUM_THREADS="4", OPENBLAS_NUM_THREADS="4", TEACHER_CONC="2")
    r = subprocess.run(cmd, cwd=TME, env=env, capture_output=True, text=True, timeout=7200)
    (STATE / "last_group.log").write_text(r.stdout + "\n" + r.stderr)
    if r.returncode != 0:
        raise RuntimeError("grouping failed: " + (r.stderr or r.stdout)[-500:])
    return {"secs": round(time.time() - t, 1), "stdout_tail": r.stdout.strip().splitlines()[-4:]}


def _load_event_files():
    E = pd.read_parquet(WORK / "win_events.parquet")
    emb = np.load(WORK / "win_events_emb.npy")
    sp = WORK / "win_stories_events.parquet"
    return E, emb, (pd.read_parquet(sp) if sp.exists() else None)


def plan_continuation(evg_conn, mode: str = "live", **kw) -> dict:
    """Which events of the last grouping continue an older event (continuation.py). mode 'live': the NEW events (ids not stored yet) against every stored open event with a
    centroid (still in the window or long gone). mode 'retro': every event of the window against the earlier ones, oldest first (links events that are already stored).
    Reads files and the database; writes nothing."""
    import continuation as C
    E, emb, S = _load_event_files()
    recs = E.to_dict("records")
    rows = [C.row_from_event(r) for r in recs]
    ids = [r["event_id"] for r in recs]
    seeds, svecs, archived = [], [], set()
    if mode == "live":
        cur = evg_conn.cursor()
        cur.execute("select event_id from events where event_id = any(%s)", (ids,))
        stored = {r[0] for r in cur.fetchall()}
        new_idx = [i for i, r in enumerate(recs) if r["event_id"] not in stored]
        cur.execute("select e.event_id, e.first_seen, e.last_seen, e.primary_domain, e.country, e.admin1, e.initiators, e.targets, c.vec, c.n "
                    "from events e join event_centroid c using (event_id) where e.status = 'open' and not e.stray")
        cols = ["event_id", "first_seen", "last_seen", "primary_domain", "country", "admin1", "initiators", "targets", "vec", "n"]
        have = set(ids)
        for r in cur.fetchall():
            d = dict(zip(cols, r))
            seeds.append(C.row_from_db(d))
            svecs.append(np.frombuffer(bytes(d["vec"]), dtype=np.float16).astype(np.float32))
            if d["event_id"] not in have:
                archived.add(d["event_id"])
    else:
        new_idx = list(range(len(recs)))
    links = C.link_groups(seeds, svecs, [rows[i] for i in new_idx], [emb[i] for i in new_idx], **kw)
    return {"E": E, "emb": emb, "S": S, "recs": recs, "rows": rows, "links": links, "archived": archived, "n_new": len(new_idx), "n_seeds": len(seeds)}


def run_continuation(evg_conn, mode: str = "live", dry_run: bool = False, **kw) -> dict:
    """Fold the continuing events into their older events: rewrites win_events.parquet, win_events_emb.npy and win_stories_events.parquet (ids, members, centroids) so that
    severity, dynamics, persist and the NEXT incremental grouping all see the final ids. Returns {'applied': [...links...], 'n_new', 'n_seeds', ...}."""
    import continuation as C
    plan = plan_continuation(evg_conn, mode, **kw)
    out = {"n_new": plan["n_new"], "n_seeds": plan["n_seeds"], "candidate_links": len(plan["links"]), "applied": []}
    if not plan["links"]:
        return out
    recs, emb, id_map, applied = C.apply_links(plan["recs"], plan["emb"], plan["links"], plan["archived"])
    out["applied"] = applied
    if dry_run or not applied:
        return out
    E = plan["E"]
    _atomic_parquet(pd.DataFrame(recs, columns=list(E.columns)), WORK / "win_events.parquet")
    _atomic_npy(emb.astype(np.float32), WORK / "win_events_emb.npy")
    if plan["S"] is not None and len(plan["S"]):
        _atomic_parquet(pd.DataFrame(C.map_story_event_ids(plan["S"].to_dict("records"), id_map), columns=list(plan["S"].columns)), WORK / "win_stories_events.parquet")
    return out


def fix_duplicate_story_ids() -> int:
    """Give a story id that TME handed to two storylines a new id for the smaller one (win_stories.parquet and win_stories_events.parquet, atomically). Returns how many were renamed."""
    import continuation as C
    sp, sep = WORK / "win_stories.parquet", WORK / "win_stories_events.parquet"
    if not sp.exists() or not sep.exists():
        return 0
    S, SE = pd.read_parquet(sp), pd.read_parquet(sep)
    if S.story_id.is_unique:
        return 0
    rs, rse, n = C.dedupe_story_ids(S.to_dict("records"), SE.to_dict("records"))
    _atomic_parquet(pd.DataFrame(rs, columns=list(S.columns)), sp)
    _atomic_parquet(pd.DataFrame(rse, columns=list(SE.columns)), sep)
    return n


def run_severity() -> dict:
    """fix_casualties -> severity/run_events.py (both env-driven, outputs into WORK)."""
    env = dict(os.environ, EVENTS_FILE=str(WORK / "win_events.parquet"), ITEMS_FILE=str(WORK / "items_window.parquet"),
               EVENTS_OUT=str(WORK / "win_events_fixed.parquet"), CAS_LOG=str(WORK / "cas_changes.json"))
    t = time.time()
    r = subprocess.run([PY, str(TME / "severity/fix_casualties.py")], cwd=TME, env=env, capture_output=True, text=True, timeout=1800)
    if r.returncode != 0:
        raise RuntimeError("fix_casualties failed: " + (r.stderr or r.stdout)[-400:])
    env.update(EVENTS_FILE=str(WORK / "win_events_fixed.parquet"), SEVERITY_OUT=str(WORK / "severity.parquet"))
    r2 = subprocess.run([PY, str(TME / "severity/run_events.py")], cwd=TME, env=env, capture_output=True, text=True, timeout=1800)
    if r2.returncode != 0:
        raise RuntimeError("severity failed: " + (r2.stderr or r2.stdout)[-400:])
    return {"secs": round(time.time() - t, 1)}


_DYN_RUNNER = '''
import os, sys, pathlib
TME = pathlib.Path(os.environ["EVG_TME_DIR"])
src = (TME / "dynamics/run_stream.py").read_text()
old = 'D = config.STORE / "run_stream"'
if old in src:    # older TME: patch the hard-coded run dir; newer TME reads RUN_DIR itself
    src = src.replace(old, 'D = pathlib.Path(os.environ["EVG_DYN_DIR"])')
else:
    assert 'os.environ.get("RUN_DIR"' in src, "dynamics/run_stream.py changed: cannot redirect its run directory"
    os.environ["RUN_DIR"] = os.environ["EVG_DYN_DIR"]
loop = "for kind, rows in obs.items():"
assert loop in src, "dynamics/run_stream.py changed: cannot skip empty observation kinds"
src = src.replace(loop, "for kind, rows in [(k, v) for k, v in obs.items() if v]:")
ol_old = "ol = pd.concat([o for o in ol if len(o)], ignore_index=True)"
assert ol_old in src, "dynamics/run_stream.py changed: cannot guard the empty outlook concat"
src = src.replace(ol_old, "ol = pd.concat([o for o in ol if len(o)], ignore_index=True) if any(len(o) for o in ol) else pd.DataFrame()")   # a window with no stories/actors must not crash aggregate_obs
sys.path.insert(0, str(TME))
sys.argv = ["dynamics/run_stream.py"]
exec(compile(src, str(TME / "dynamics/run_stream.py"), "exec"), {"__name__": "__main__", "__file__": str(TME / "dynamics/run_stream.py")})
'''


def run_dynamics() -> dict:
    """TME dynamics on the window, run from a copy of the original script's source with only its run directory redirected."""
    D = WORK / "dyn"
    D.mkdir(exist_ok=True)
    for src, dst in (("items_window.parquet", "items_enriched.parquet"), ("win_events_fixed.parquet", "events.parquet"), ("severity.parquet", "severity.parquet")):
        shutil.copyfile(WORK / src, D / dst)
    # With few multi-item events grouping writes column-less empty story files; the original dynamics script groups on their columns.
    for src, dst, cols in (("win_stories.parquet", "stories.parquet", {"story_id": "object", "title": "object", "primary_domain": "object", "first_date": "object",
                                                                        "last_date": "object", "n_events": "int64", "n_items": "int64", "n_unique_sources": "int64"}),
                           ("win_stories_events.parquet", "stories_events.parquet", {"story_id": "object", "event_id": "object", "date": "object",
                                                                                     "link_to_story": "float64", "n_items": "int64"})):
        df = pd.read_parquet(WORK / src)
        if not len(df.columns):
            df = pd.DataFrame({c: pd.Series(dtype=t) for c, t in cols.items()})
        df.to_parquet(D / dst, index=False)
    env = dict(os.environ, EVG_DYN_DIR=str(D), EVG_TME_DIR=str(TME), OMP_NUM_THREADS="4")
    t = time.time()
    r = subprocess.run([PY, "-c", _DYN_RUNNER], cwd=TME, env=env, capture_output=True, text=True, timeout=1800)
    (STATE / "last_dynamics.log").write_text(r.stdout + "\n" + r.stderr)
    if r.returncode != 0:
        raise RuntimeError("dynamics failed: " + (r.stderr or r.stdout)[-500:])
    return {"secs": round(time.time() - t, 1)}
