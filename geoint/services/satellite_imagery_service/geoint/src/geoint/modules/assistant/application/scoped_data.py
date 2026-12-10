"""Region-scoped copies of the analytics views for callers whose access is limited to some locations.

Aggregates ("total change in 2024", "top regions") can only be made safe by computing them over the data the caller may
see, so for a restricted caller the template plans and the NL-to-SQL snapshot run against *per-scope in-memory copies*
of the ``geoint_*`` views, filtered by ``location_id``. Copies are cached (LRU, TTL) per distinct set of locations.
Unrestricted callers (and shadow mode) never touch this module.
"""
from __future__ import annotations

import logging
import threading
import time
from collections import OrderedDict
from typing import Optional

import duckdb

logger = logging.getLogger(__name__)

SCOPED_VIEWS = ("geoint_locations", "geoint_mosaics", "geoint_change_events", "geoint_feature_shapes", "geoint_coverage")
MAX_SCOPES = 16
TTL_SECONDS = 300

_lock = threading.Lock()
_cache: "OrderedDict[tuple, tuple[float, duckdb.DuckDBPyConnection]]" = OrderedDict()


def _read_master(sql: str):
    from geoint.platform.database import get_shared_duckdb, shared_duckdb_lock
    from geoint.platform.master_db import ensure_master_views, master_db_path

    db_path = str(master_db_path())
    with shared_duckdb_lock(db_path):
        conn = get_shared_duckdb(db_path, load_spatial=True, read_only=False)
        cur = conn.cursor()
        try:
            ensure_master_views(cur)
            result = cur.execute(sql)
            return [d[0] for d in result.description], result.fetchall()
        finally:
            cur.close()


def _materialise(mem: duckdb.DuckDBPyConnection, name: str, cols: list, rows: list) -> None:
    import pandas as pd

    mem.register("_incoming", pd.DataFrame.from_records(rows, columns=cols))
    try:
        mem.execute(f"CREATE TABLE {name} AS SELECT * FROM _incoming")
    finally:
        mem.unregister("_incoming")


def _build(allowed: frozenset[int]) -> duckdb.DuckDBPyConnection:
    mem = duckdb.connect(":memory:", config={"autoinstall_known_extensions": False, "autoload_known_extensions": False})
    ids = ",".join(str(int(i)) for i in sorted(allowed)) or "NULL"
    for view in SCOPED_VIEWS:
        cols, _ = _read_master(f"SELECT * FROM {view} LIMIT 0")
        keep = ", ".join(c for c in cols if not c.endswith("_geojson"))     # heavy payloads are never needed by analytics
        cols2, rows = _read_master(f"SELECT {keep} FROM {view} WHERE location_id IN ({ids})")
        _materialise(mem, view, cols2, rows)
    mem.execute("SET enable_external_access = false")
    mem.execute("SET memory_limit = '512MB'")
    mem.execute("SET threads = 2")
    mem.execute("SET lock_configuration = true")
    return mem


def scoped_views_cursor(allowed: frozenset[int]) -> duckdb.DuckDBPyConnection:
    """A cursor on the in-memory ``geoint_*`` copies restricted to ``allowed`` locations."""
    key = tuple(sorted(int(i) for i in allowed))
    now = time.monotonic()
    with _lock:
        hit = _cache.get(key)
        if hit and now - hit[0] < TTL_SECONDS:
            _cache.move_to_end(key)
            return hit[1].cursor()
    built = _build(allowed)
    with _lock:
        old = _cache.pop(key, None)
        _cache[key] = (time.monotonic(), built)
        while len(_cache) > MAX_SCOPES:
            _, (_, evicted) = _cache.popitem(last=False)
            try:
                evicted.close()
            except Exception:
                pass
    if old:
        try:
            old[1].close()
        except Exception:
            pass
    return built.cursor()


def clear_cache() -> None:
    with _lock:
        for _, (_, c) in _cache.items():
            try:
                c.close()
            except Exception:
                pass
        _cache.clear()


def out_of_scope_reply(query: str) -> Optional[str]:
    """For a region-limited account: if the question names a monitored location the account is not assigned to, answer
    deterministically (no model call, no tools, no data). Returns ``None`` when the question is fine to run.

    The reply is the same however the question is phrased and never contains data about the other location."""
    from geoint.sdk import scope as _scope

    visible = _scope.visible_locations()
    if visible is None:
        return None
    try:
        from geoint.platform.mosaic_catalog import catalog_locations

        everything: dict[int, str] = {}
        for source in ("live", "historical"):
            for row in catalog_locations(source):
                everything.setdefault(int(row["location_id"]), str(row["location_name"]))
    except Exception:                                   # no catalog -> let the normal (scoped) path answer
        return None

    def norm(text: str) -> str:
        return "".join(ch for ch in str(text).lower() if ch.isalnum())

    q = norm(query)
    mine = sorted(name for lid, name in everything.items() if lid in visible)
    mine_norm = [norm(n) for n in mine]
    for lid, name in everything.items():
        n = norm(name)
        if lid in visible or len(n) < 4 or n not in q:
            continue
        if any(n in m for m in mine_norm):              # e.g. "Chuti Chang La" inside an assigned "Chuti Chang La_1"
            continue
        if mine:
            return ("I can only answer about the sectors assigned to your account: " + ", ".join(mine[:12])
                    + (f" and {len(mine) - 12} more" if len(mine) > 12 else "") + ". Please ask about one of them.")
        return "No sectors are assigned to your account yet. Please ask an administrator to assign you some."
    return None
