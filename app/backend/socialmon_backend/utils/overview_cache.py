"""Short-lived cache for the platform Overview and Statistics pages (and the dashboard, which loads every overview).

Both recount whole platform tables on each request -- COUNT(DISTINCT ...) over several columns, full scans with
sorts. Measured 26/11/2026: overviews Baidu Image 35 s (674k rows), Instagram 20 s (1.5M rows, 2.9 GB), Twitter
8-16 s; Instagram's statistics 78-87 s, past the embedded app's 30 s request timeout, so that page never showed.
Every visit by every user paid it again.

Each platform's get_overview() / get_statistics() is wrapped (cache_overview / cache_statistics, called at the
bottom of its service module); one entry per distinct set of arguments (the Statistics page's filters):
  * a result younger than SOCIALMON_OVERVIEW_TTL_SECONDS (default 300) is returned as is;
  * an older one is still returned at once, and ONE background refresh replaces it;
  * with nothing cached, the first caller computes it and concurrent callers wait for that same run
    (one slow count per platform and filter set at a time, not one per open browser tab);
  * warm_all() fills every overview and each platform's default Statistics view (7 days, all pipelines, by day)
    at startup, two at a time, so the first visitor does not wait either.
The wrapper sits on the service function, behind each route's sign-in dependency, so it never serves a
caller who failed authentication. SOCIALMON_OVERVIEW_TTL_SECONDS=0 turns caching off.
"""
from __future__ import annotations

import inspect
import logging
import os
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from functools import wraps

logger = logging.getLogger("socialmon.overview_cache")

# name -> zero-argument callable that fills that entry (overviews, and each platform's default statistics view)
_REGISTRY: dict[str, "callable"] = {}


def _ttl() -> float:
    try:
        return float(os.getenv("SOCIALMON_OVERVIEW_TTL_SECONDS", "300"))
    except ValueError:
        return 300.0


def _cached(name: str, fn):
    """Stale-while-revalidate cache around `fn`, one entry per bound argument set."""
    sig = inspect.signature(fn)
    entries: dict = {}            # key -> {"value", "at", "refreshing"}
    compute_locks: dict = {}      # key -> Lock (one run per key at a time)
    state_lock = threading.Lock()

    def key_of(args, kwargs):
        bound = sig.bind(*args, **kwargs)
        bound.apply_defaults()
        return tuple(sorted((k, repr(v)) for k, v in bound.arguments.items()))

    def compute(key, args, kwargs):
        with state_lock:
            lock = compute_locks.setdefault(key, threading.Lock())
        with lock:
            value = fn(*args, **kwargs)
            with state_lock:
                entry = entries.setdefault(key, {"refreshing": False})
                entry["value"], entry["at"] = value, time.time()
            return value

    def background_refresh(key, args, kwargs):
        try:
            compute(key, args, kwargs)
        except Exception:
            logger.exception("%s refresh failed; keeping the previous result", name)
        finally:
            with state_lock:
                entries[key]["refreshing"] = False

    @wraps(fn)
    def wrapper(*args, **kwargs):
        ttl = _ttl()
        if ttl <= 0:
            return fn(*args, **kwargs)
        key = key_of(args, kwargs)
        with state_lock:
            entry = entries.get(key)
            value = entry.get("value") if entry else None
            if value is not None and time.time() - entry["at"] >= ttl and not entry["refreshing"]:
                entry["refreshing"] = True
                threading.Thread(target=background_refresh, args=(key, args, kwargs),
                                 name=f"cache-refresh-{name}", daemon=True).start()
        if value is not None:
            return value
        with state_lock:
            lock = compute_locks.setdefault(key, threading.Lock())
        with lock:                # a concurrent caller may have filled it while we waited
            with state_lock:
                entry = entries.get(key)
                if entry and entry.get("value") is not None:
                    return entry["value"]
        return compute(key, args, kwargs)

    wrapper.uncached = fn
    return wrapper


def cache_overview(platform: str, fn):
    """Wrap a no-argument get_overview() and register it for warm-up."""
    wrapped = _cached(f"{platform} overview", fn)
    _REGISTRY[f"{platform} overview"] = wrapped
    return wrapped


def cache_statistics(platform: str, fn):
    """Wrap get_statistics(date_range, pipeline, group_by); its default view (no arguments) is warmed."""
    wrapped = _cached(f"{platform} statistics", fn)
    _REGISTRY[f"{platform} statistics"] = wrapped
    return wrapped


def warm_all(workers: int = 2) -> None:
    """Fill every registered entry (blocking; run it in a background thread)."""
    if _ttl() <= 0:
        return
    started = time.time()

    def one(item):
        name, fn = item
        try:
            fn()
        except Exception:
            logger.warning("cache warm-up failed for %s", name, exc_info=True)

    with ThreadPoolExecutor(max_workers=workers, thread_name_prefix="cache-warm") as pool:
        list(pool.map(one, list(_REGISTRY.items())))
    logger.info("socialmon overviews/statistics warmed: %d entries in %.1fs", len(_REGISTRY), time.time() - started)
