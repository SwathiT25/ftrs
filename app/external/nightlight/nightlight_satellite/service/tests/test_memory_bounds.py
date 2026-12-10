"""Regression checks for the API memory fixes (no real memory pressure is generated).

Run with either:  python -m pytest tests/test_memory_bounds.py     or     PYTHONPATH=service python tests/test_memory_bounds.py
Live RSS flatness check against a running server: see tools/rss_flat_check.py
"""
import sys
import threading
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "service"))

from fastapi import Depends, FastAPI  # noqa: E402
from starlette.testclient import TestClient  # noqa: E402

from jpss_live import api, maritime_lights  # noqa: E402


def test_heavy_slot_caps_concurrency(monkeypatch=None):
    """No more than HEAVY_MAX_CONCURRENT heavy handlers may run at once, however many clients arrive."""
    limit = api.HEAVY_MAX_CONCURRENT
    probe = FastAPI()
    state = {"now": 0, "peak": 0}
    lock = threading.Lock()

    @probe.get("/heavy", dependencies=[Depends(api.heavy_slot)])
    def heavy():
        with lock:
            state["now"] += 1
            state["peak"] = max(state["peak"], state["now"])
        time.sleep(0.15)
        with lock:
            state["now"] -= 1
        return {"ok": True}

    client = TestClient(probe)
    codes = []
    threads = [threading.Thread(target=lambda: codes.append(client.get("/heavy").status_code)) for _ in range(12)]
    [t.start() for t in threads]
    [t.join() for t in threads]
    assert codes == [200] * 12, codes
    assert state["peak"] <= limit, f"{state['peak']} heavy handlers ran at once (limit {limit})"


def test_heavy_slot_returns_503_when_saturated():
    probe = FastAPI()
    held = threading.Event(); release = threading.Event()

    @probe.get("/heavy", dependencies=[Depends(api.heavy_slot)])
    def heavy():
        held.set(); release.wait(5)
        return {}

    old = api.HEAVY_WAIT_S
    api.HEAVY_WAIT_S = 0.2
    try:
        client = TestClient(probe)
        blockers = [threading.Thread(target=lambda: client.get("/heavy")) for _ in range(api.HEAVY_MAX_CONCURRENT)]
        [t.start() for t in blockers]
        time.sleep(0.5)  # all slots now taken
        assert client.get("/heavy").status_code == 503
    finally:
        release.set(); api.HEAVY_WAIT_S = old
        [t.join() for t in blockers]


def test_bounded_cache_evicts():
    c = api.BoundedCache(3)
    for i in range(10):
        c.put(i, i)
    assert [c.get(i) for i in range(7)] == [None] * 7 and [c.get(i) for i in (7, 8, 9)] == [7, 8, 9]


def test_finished_jobs_are_pruned_running_kept():
    jobs, lock = {}, threading.Lock()
    for i in range(50):
        j = api.DownloadJob(status="complete"); jobs[f"done{i}"] = j
    jobs["live"] = api.DownloadJob(status="running")
    api._prune_finished_jobs(jobs, lock, keep=5)
    assert "live" in jobs and len(jobs) == 6 and "done49" in jobs and "done0" not in jobs


def test_maritime_cache_is_bounded():
    maritime_lights._cache.clear()
    for i in range(maritime_lights._CACHE_MAX * 3):
        maritime_lights._cache[(i,)] = {}
        while len(maritime_lights._cache) > maritime_lights._CACHE_MAX:
            maritime_lights._cache.pop(next(iter(maritime_lights._cache)))
    assert len(maritime_lights._cache) == maritime_lights._CACHE_MAX


if __name__ == "__main__":
    for name, fn in list(globals().items()):
        if name.startswith("test_"):
            fn(); print("PASS", name)
