"""Run TME group.run_daily.main() with the worker's own caches and stories log (TME source and TME/store stay untouched).

    python group_runner.py <cache_dir> -- <group.run_daily args...>

Isolations applied before main() runs:
* group.emb.CACHE / group.rerank.CACHE -> <cache_dir> (the originals are read-modify-write files shared with other jobs)
* story.build.build_stories(log_path=...) -> <cache_dir>/stories_log.jsonl (the original appends to store/stories_log.jsonl); built by storysplit.py (fast link matrix, big storylines split,
  titles from the most central event) unless EVG_STORY_SPLIT=0
* G2_LABELS -> an empty labels file, so the uncalibrated rule scorer is used
"""
import os
import sys
from pathlib import Path

from evg_paths import TME  # noqa: E402  (EVG_TME_DIR)
sys.path.insert(0, str(TME))
cache_dir = Path(sys.argv[1])
args = sys.argv[sys.argv.index("--") + 1:]
cache_dir.mkdir(parents=True, exist_ok=True)

import numpy as np
import pandas as pd

empty = cache_dir / "g2_labels_empty.parquet"
if not empty.exists():
    pd.DataFrame({"id_a": pd.Series(dtype="object"), "id_b": pd.Series(dtype="object"), "same_event": pd.Series(dtype="float")}).to_parquet(empty, index=False)
os.environ["G2_LABELS"] = str(empty)

import group.emb as _ge
import group.rerank as _gr
_ge.CACHE = cache_dir / "group_emb_hs.npz"
_gr.CACHE = cache_dir / "group_rerank_cache.parquet"

import story.build as _sb
_orig = _sb.build_stories


def _build(*a, **k):
    k["log_path"] = cache_dir / "stories_log.jsonl"
    if os.environ.get("EVG_STORY_SPLIT", "1") != "0":          # storysplit.py: fast link matrix, oversized communities split, central-event titles (EVG_STORY_SPLIT=0: TME's own builder)
        import storysplit
        return storysplit.build_stories(*a, **k)
    return _orig(*a, **k)


_sb.build_stories = _build

import group.run_daily as G

# TME bug in incremental mode: when no candidate pair involves a new item, candidate_pairs returns an empty frame with object-dtype
# columns and fit_scorer then fails indexing with them. A quiet live tick must not crash, so give the empty frame integer columns.
_orig_candidate_pairs = G.candidate_pairs


def _candidate_pairs(*a, **k):
    C = _orig_candidate_pairs(*a, **k)
    if len(C) == 0:
        C = pd.DataFrame({"a": np.array([], dtype=np.int64), "b": np.array([], dtype=np.int64), "cos_hs": np.array([], dtype=np.float32)})
    return C


G.candidate_pairs = _candidate_pairs

# Same edge one step later: with no candidate pairs score_candidates returns a frame without a/b/score, which main() then indexes.
_orig_score_candidates = G.score_candidates


def _score_candidates(P, E_hs, E_txt, C, scorer, *a, **k):
    if len(C) == 0:
        return pd.DataFrame({"a": np.array([], dtype=np.int64), "b": np.array([], dtype=np.int64), "score": np.array([], dtype=np.float32)})
    return _orig_score_candidates(P, E_hs, E_txt, C, scorer, *a, **k)


G.score_candidates = _score_candidates

# TME bug in group/prep.py (line ~127): `sorted({(country, admin1) ...})` raises TypeError when a place has a state but no country (None next to a string). It stopped the
# backfill at 2026-12-01 01:18. The module's own name `sorted` is replaced by one that retries with None sorted before any text; everything else is unchanged.
import group.prep as _gp


def _safe_sorted(iterable, *a, **k):
    items = list(iterable)
    try:
        return sorted(items, *a, **k)
    except TypeError:
        def fix(t):
            return tuple("" if x is None else x for x in t) if isinstance(t, tuple) else ("" if t is None else t)
        return sorted(items, key=fix, **{kk: vv for kk, vv in k.items() if kk != "key"})


_gp.sorted = _safe_sorted

sys.argv = ["group.run_daily"] + args
G.main()
