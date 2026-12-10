"""Adaptive concurrency: keep the server busy, back off when it is overloaded.

``adaptive_map`` behaves like ``Executor.map`` (results in input order) but the
number of tasks in flight is re-evaluated every few seconds from live CPU load
and free memory instead of being a fixed worker count.
"""
from __future__ import annotations

import multiprocessing
import os
import time
from concurrent.futures import FIRST_COMPLETED, ProcessPoolExecutor, wait

import psutil

CPU_TARGET = float(os.environ.get("ADAPT_CPU_TARGET", 40))   # grow below this CPU %
CPU_MAX = float(os.environ.get("ADAPT_CPU_MAX", 60))         # shrink above this CPU %
MEM_FLOOR_GB = float(os.environ.get("ADAPT_MEM_FLOOR_GB", 20))  # shrink below this free RAM
MEM_SAFE_GB = float(os.environ.get("ADAPT_MEM_SAFE_GB", 30))    # only grow above this free RAM
INTERVAL = float(os.environ.get("ADAPT_INTERVAL", 5))
HARD_CAP = int(os.environ.get("ADAPT_MAX_WORKERS", 4))  # absolute safety ceiling
IDLE_SHARE = float(os.environ.get("ADAPT_IDLE_SHARE", 0.03))  # use at most this share of the currently idle cores


def _decide(limit, lo, hi):
    """Return the new in-flight limit and a reason string.

    The ceiling is dynamic: only a small share of the cores that are idle *right now* may be
    used, so it drops automatically when other jobs load the machine and rises when it is quiet.
    """
    ncpu = os.cpu_count() or 1
    cpu = psutil.cpu_percent(interval=None)
    free = psutil.virtual_memory().available / 2**30
    ceiling = max(lo, min(hi, int(ncpu * (1 - cpu / 100) * IDLE_SHARE)))
    if cpu > CPU_MAX or free < MEM_FLOOR_GB:
        new = max(lo, limit - max(1, limit // 2))
        return new, f"cpu={cpu:.0f}% free={free:.0f}GB -> back off"
    if limit > ceiling:
        return ceiling, f"cpu={cpu:.0f}% idle-ceiling={ceiling} -> ease down"
    if cpu < CPU_TARGET and free > MEM_SAFE_GB and limit < ceiling:
        return limit + 1, f"cpu={cpu:.0f}% free={free:.0f}GB ceiling={ceiling} -> grow"
    return limit, ""


def adaptive_imap(func, items, min_workers=1, max_workers=None, start=1, log=print, mp_context="spawn"):
    """Yield results in input order as they finish, tuning concurrency live."""
    items = list(items)
    hi = min(max_workers or HARD_CAP, HARD_CAP)
    lo = max(1, min_workers)
    limit = min(max(start, lo), hi)
    results, pending, nxt, emit, last = {}, {}, 0, 0, 0.0
    psutil.cpu_percent(interval=None)  # prime the counter
    with ProcessPoolExecutor(max_workers=hi, mp_context=multiprocessing.get_context(mp_context)) as pool:
        while emit < len(items):
            now = time.monotonic()
            if now - last >= INTERVAL:
                last = now
                new, why = _decide(limit, lo, hi)
                if new != limit:
                    log(f"[adaptive] concurrency {limit} -> {new} ({why})", flush=True)
                    limit = new
            while nxt < len(items) and len(pending) < limit:
                pending[pool.submit(func, items[nxt])] = nxt
                nxt += 1
            done, _ = wait(pending, timeout=INTERVAL, return_when=FIRST_COMPLETED)
            for fut in done:
                results[pending.pop(fut)] = fut.result()
            while emit in results:
                yield results.pop(emit)
                emit += 1


def adaptive_map(func, items, **kw):
    return list(adaptive_imap(func, items, **kw))
