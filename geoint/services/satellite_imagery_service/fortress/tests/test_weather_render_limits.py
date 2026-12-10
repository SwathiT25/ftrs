"""Weather rendering must not be able to take over the backend: bounded cache, bounded concurrency."""
import asyncio
import threading
import time

from fortress.modules.weather.api import routes
from fortress.modules.weather.infrastructure import tile_store


def test_tile_cache_is_lru_not_wipe_on_full():
    c = tile_store._LruBytes(3)
    for k in "abc":
        c[k] = k.encode()
    assert c.get("a") == b"a"            # touch a, so b is now the oldest
    c["d"] = b"d"
    assert c.get("b") is None and c.get("a") == b"a" and c.get("c") == b"c" and c.get("d") == b"d"
    assert len(c) == 3


def test_renders_never_exceed_the_worker_limit(monkeypatch):
    monkeypatch.setenv("FORTRESS_WEATHER_RENDER_WORKERS", "2")
    monkeypatch.setattr(routes, "_GATE", None)
    from concurrent.futures import ThreadPoolExecutor
    monkeypatch.setattr(routes, "_POOL", ThreadPoolExecutor(max_workers=2))
    live, peak, lock = 0, 0, threading.Lock()

    def slow():
        nonlocal live, peak
        with lock:
            live += 1; peak = max(peak, live)
        time.sleep(0.05)
        with lock:
            live -= 1
        return 1

    async def run():
        return await asyncio.gather(*[routes._render(slow) for _ in range(12)])

    assert sum(asyncio.run(run())) == 12
    assert peak <= 2
