"""socialmon overview cache (utils/overview_cache.py): fresh hits, stale-while-revalidate, single flight, off switch."""

import threading
import time

from socialmon_backend.utils import overview_cache as oc


def _counter(delay=0.0, fail_after=None):
    calls = {"n": 0}

    def fn():
        calls["n"] += 1
        if fail_after is not None and calls["n"] > fail_after:
            raise RuntimeError("db down")
        time.sleep(delay)
        return {"n": calls["n"]}
    return fn, calls


def test_fresh_result_is_reused(monkeypatch):
    monkeypatch.setenv("SOCIALMON_OVERVIEW_TTL_SECONDS", "300")
    fn, calls = _counter()
    cached = oc.cache_overview("t-fresh", fn)
    assert cached() == {"n": 1} and cached() == {"n": 1} and calls["n"] == 1


def test_stale_result_is_served_while_one_refresh_runs(monkeypatch):
    monkeypatch.setenv("SOCIALMON_OVERVIEW_TTL_SECONDS", "0.05")
    fn, calls = _counter(delay=0.2)
    cached = oc.cache_overview("t-stale", fn)
    assert cached() == {"n": 1}
    time.sleep(0.1)                                  # now stale
    started = time.time()
    assert [cached() for _ in range(5)] == [{"n": 1}] * 5   # old value, instantly
    assert time.time() - started < 0.15
    time.sleep(0.35)
    assert calls["n"] == 2                           # exactly one background refresh
    monkeypatch.setenv("SOCIALMON_OVERVIEW_TTL_SECONDS", "300")
    assert cached() == {"n": 2}


def test_concurrent_first_calls_compute_once(monkeypatch):
    monkeypatch.setenv("SOCIALMON_OVERVIEW_TTL_SECONDS", "300")
    fn, calls = _counter(delay=0.2)
    cached = oc.cache_overview("t-single", fn)
    out = []
    threads = [threading.Thread(target=lambda: out.append(cached())) for _ in range(6)]
    [t.start() for t in threads]
    [t.join() for t in threads]
    assert calls["n"] == 1 and out == [{"n": 1}] * 6


def test_ttl_zero_turns_caching_off(monkeypatch):
    monkeypatch.setenv("SOCIALMON_OVERVIEW_TTL_SECONDS", "0")
    fn, calls = _counter()
    cached = oc.cache_overview("t-off", fn)
    cached(); cached()
    assert calls["n"] == 2


def test_failed_refresh_keeps_the_previous_result(monkeypatch):
    monkeypatch.setenv("SOCIALMON_OVERVIEW_TTL_SECONDS", "0.05")
    fn, calls = _counter(fail_after=1)
    cached = oc.cache_overview("t-fail", fn)
    assert cached() == {"n": 1}
    time.sleep(0.1)
    assert cached() == {"n": 1}
    time.sleep(0.1)
    assert cached() == {"n": 1}                      # refresh failed, old value kept


def test_every_platform_overview_is_cached():
    import importlib
    import pkgutil
    import socialmon_backend.services as services
    for mod in pkgutil.iter_modules(services.__path__):
        if not mod.name.endswith("_service"):
            continue
        m = importlib.import_module(f"socialmon_backend.services.{mod.name}")
        if callable(getattr(m, "get_overview", None)):
            assert hasattr(m.get_overview, "uncached"), mod.name


def test_statistics_are_cached_per_filter_set(monkeypatch):
    monkeypatch.setenv("SOCIALMON_OVERVIEW_TTL_SECONDS", "300")
    calls = []

    def get_statistics(date_range: str = "7d", pipeline: str = "all", group_by: str = "day"):
        calls.append((date_range, pipeline, group_by))
        return {"range": date_range, "group": group_by}

    cached = oc.cache_statistics("t-stats", get_statistics)
    assert cached() == {"range": "7d", "group": "day"}
    assert cached(date_range="7d", pipeline="all") == {"range": "7d", "group": "day"}   # same as the defaults
    assert cached(date_range="30d", pipeline="all", group_by="week") == {"range": "30d", "group": "week"}
    assert cached(date_range="30d", pipeline="all", group_by="week") == {"range": "30d", "group": "week"}
    assert calls == [("7d", "all", "day"), ("30d", "all", "week")]


def test_every_platform_statistics_is_cached():
    import importlib
    import pkgutil
    import socialmon_backend.services as services
    names = [m.name for m in pkgutil.iter_modules(services.__path__)
             if m.name == "statistics_service" or m.name.endswith("_statistics_service")]
    assert len(names) >= 21
    for name in names:
        mod = importlib.import_module(f"socialmon_backend.services.{name}")
        assert hasattr(mod.get_statistics, "uncached"), name
