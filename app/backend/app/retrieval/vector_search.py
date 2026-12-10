"""Client-side FAISS vector search.

We index client-side in FAISS rather than relying on pgvector's ANN index
(`CREATE INDEX ... USING hnsw/ivfflat`) because that operation reproducibly
crashes this Postgres host regardless of data volume or parallelism settings.
Postgres remains the source of truth for the vectors and all content; FAISS
is purely a nearest-neighbor lookup that resolves back to (table, pk).

PLATFORM SCOPING - why partitioning exists
------------------------------------------
The index is one combined flat index across all 10 tables, so a platform-scoped
search originally over-fetched a global top-`max(top_k*8, 200)` and then filtered
by table. That silently fails for low-cardinality platforms: snapchat holds ~10
vectors out of ~105k and pinterest ~77, so neither reliably appears anywhere in a
global top-240. `search_snapchat_posts` would return nothing even when relevant
snapchat content existed - a recall bug that looked like "no results found".

For a requested platform set small enough to be cheap, we now reconstruct those
rows' vectors out of the combined index and search a dedicated sub-index
exhaustively, which is exact by construction. Larger sets keep the over-fetch +
post-filter path, which is fine for them because they have enough mass to survive
a global top-k.

Safe because of how the index is built (`ingestion/build_faiss_index.py`): it is
an `IndexIDMap2` (not `IndexIDMap`, so `reconstruct()` is supported) populated via
`add_with_ids` with `ids = np.arange(len(vectors))`, and `id_map.json` is written
in that same append order - so faiss id == id_map key. Vectors are also
L2-normalized before `add`, so reconstructed vectors need no renormalization
before going into a sub-index that uses inner product as cosine.
"""
import json
import logging
import threading

import faiss
import numpy as np

from app.config import FAISS

logger = logging.getLogger(__name__)

# Guards EVERY call into a FAISS index object - not just the load/partition-cache
# bookkeeping. Originally only wrapped `_load()` and `_partitions` cache writes,
# leaving `_index.search()` (called from every concurrent fan-out branch, unlocked)
# free to run at the same time as `_build_partition()`'s `_index.reconstruct()` loop
# (called while holding the lock). That let a locked reconstruct() and an unlocked
# search() touch the same FAISS index object from different threads simultaneously -
# under concurrent retrieval (2+ subqueries each fanning out across platforms), this
# reproducibly segfaulted the whole process with no Python traceback, since a native
# crash happens below anything the interpreter can catch. FAISS's docs guarantee
# `search()` is safe for concurrent *readers*, but say nothing about a concurrent
# `reconstruct()` sharing the same index object, so every call - search AND
# reconstruct, global index AND partitions - is now serialized through this one lock.
# These are all fast in-memory operations, so serializing them costs far less than
# the LLM calls that dominate a query's wall-clock time.
_lock = threading.Lock()
_index = None
_id_map: dict[str, dict] = {}
_ids_by_table: dict[str, list[int]] = {}
# Cache of platform-set -> dedicated sub-index. Bounded implicitly: only sets whose
# total vector count is <= FAISS.partition_max_vectors are ever built, so each entry
# is at most partition_max_vectors * dim * 4 bytes (~20MB at the 5k default).
_partitions: dict[frozenset[str], "faiss.Index | None"] = {}


def _load():
    global _index, _id_map, _ids_by_table
    with _lock:
        if _index is not None:
            return
        index = faiss.read_index(str(FAISS.index_path))
        with open(FAISS.id_map_path) as f:
            id_map = json.load(f)

        ids_by_table: dict[str, list[int]] = {}
        for raw_id, entry in id_map.items():
            ids_by_table.setdefault(entry["table"], []).append(int(raw_id))

        _index, _id_map, _ids_by_table = index, id_map, ids_by_table
        logger.info(
            "FAISS loaded: %d vectors across %d tables (%s)",
            index.ntotal, len(ids_by_table),
            ", ".join(f"{t}={len(v)}" for t, v in sorted(ids_by_table.items())),
        )


def reload():
    """Force a reload, e.g. after build_faiss_index.py has rebuilt the index."""
    global _index, _id_map, _ids_by_table
    with _lock:
        _index = None
        _id_map = {}
        _ids_by_table = {}
        _partitions.clear()
    _load()


def platform_vector_counts() -> dict[str, int]:
    """Vectors per table in the live index - useful for sizing partition_max_vectors."""
    _load()
    return {t: len(ids) for t, ids in sorted(_ids_by_table.items())}


def _build_partition(tables: frozenset[str]) -> "faiss.Index | None":
    """Builds a dedicated sub-index over exactly `tables`, or returns None if the set
    is too large to be worth partitioning (caller falls back to post-filtering).
    """
    ids = [i for t in tables for i in _ids_by_table.get(t, [])]
    if not ids:
        return None
    if len(ids) > FAISS.partition_max_vectors:
        return None

    try:
        vectors = np.vstack([_index.reconstruct(int(i)) for i in ids]).astype("float32")
    except Exception as e:  # noqa: BLE001 - reconstruct unsupported/failed
        # Not fatal: the caller degrades to an exhaustive over-fetch, which is correct
        # (just slower). Logged loudly because it silently changes the search path for
        # exactly the platforms partitioning was added to fix.
        logger.warning(
            "FAISS reconstruct failed for %s (%s) - falling back to full-scan filter",
            sorted(tables), e,
        )
        return None

    sub = faiss.IndexIDMap2(faiss.IndexFlatIP(_index.d))
    sub.add_with_ids(vectors, np.array(ids, dtype="int64"))
    logger.debug("built FAISS partition for %s: %d vectors", sorted(tables), sub.ntotal)
    return sub


def _get_partition(tables: frozenset[str]) -> "faiss.Index | None":
    if tables in _partitions:
        return _partitions[tables]
    with _lock:
        if tables not in _partitions:      # re-check under lock
            _partitions[tables] = _build_partition(tables)
        return _partitions[tables]


def _resolve(scores, ids, platforms: list[str] | None, top_k: int) -> list[dict]:
    results = []
    for score, faiss_id in zip(scores, ids):
        if faiss_id == -1:
            continue
        entry = _id_map.get(str(faiss_id))
        if entry is None:
            continue
        if platforms and entry["table"] not in platforms:
            continue
        results.append({"table": entry["table"], "pk": entry["pk"], "score": float(score)})
        if len(results) >= top_k:
            break
    for rank, r in enumerate(results, start=1):
        r["rank"] = rank
    return results


def vector_search(query_vector: list[float], top_k: int = 50,
                   platforms: list[str] | None = None) -> list[dict]:
    """Returns [{"table": str, "pk": str, "score": float, "rank": int}, ...].

    When `platforms` names a small enough set of tables, searches a dedicated
    sub-index over exactly those tables (exact, no filtering loss). Otherwise
    over-fetches from the combined index and filters by table.
    """
    _load()
    qvec = np.array(query_vector, dtype="float32").reshape(1, -1)
    faiss.normalize_L2(qvec)

    if platforms:
        known = frozenset(t for t in platforms if t in _ids_by_table)
        if not known:
            return []
        partition = _get_partition(known)
        if partition is not None:
            k = min(top_k, partition.ntotal)
            if k <= 0:
                return []
            # Serialized: see the module-level note on _lock above `search()`/`reconstruct()`
            # must never run concurrently on a shared FAISS index.
            with _lock:
                scores, ids = partition.search(qvec, k)
            # No platform filter needed - the partition contains only these tables.
            return _resolve(scores[0], ids[0], None, top_k)

        # Too large to partition: over-fetch then filter. Uses a generous multiplier
        # and is capped at the index size, so this stays correct even when the
        # requested platforms are a small slice of a big index.
        fetch_k = min(max(top_k * 8, 200), _index.ntotal)
        with _lock:
            scores, ids = _index.search(qvec, fetch_k)
        return _resolve(scores[0], ids[0], platforms, top_k)

    with _lock:
        scores, ids = _index.search(qvec, min(top_k, _index.ntotal))
    return _resolve(scores[0], ids[0], None, top_k)
