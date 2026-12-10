from datetime import datetime, timedelta, timezone

import pytest

from ingestion_service.infrastructure.delivery.base import Deliverer
from ingestion_service.infrastructure.delivery.http import HttpSink
from ingestion_service.platform.errors import DeliveryError, NotConfigured
from ingestion_service.runner.feed import Stage, backfill, due, run_feed
from ingestion_service.runner.ledger import Ledger
from ingestion_service.runner.retry import backoff_delays, retry_call
from ingestion_service.runner.schedule import DailyAt, Every, parse_schedule

UTC = timezone.utc


class MemSink:
    def __init__(self, fail_times=0):
        self.batches, self.fail_times = [], fail_times
    def send(self, units):
        if self.fail_times > 0:
            self.fail_times -= 1
            raise DeliveryError("boom")
        self.batches.append(list(units))


class Feed:
    name = "t"
    schedule = Every(60)
    def __init__(self, stages): self._s = stages
    def stages(self): return self._s


def test_schedules():
    t = datetime(2026, 11, 21, 1, 0, tzinfo=UTC)
    assert Every(90).next_after(t) == t + timedelta(seconds=90)
    # 02:30 IST = 21:00 UTC the previous day; after 01:00 UTC the next one is 21:00 UTC the same day
    assert DailyAt(2, 30, 330).next_after(t) == datetime(2026, 11, 21, 21, 0, tzinfo=UTC)
    assert parse_schedule("every:900") == Every(900) and parse_schedule("daily:02:30:330") == DailyAt(2, 30, 330)
    with pytest.raises(ValueError):
        parse_schedule("weekly:1")


def test_backoff_and_retry():
    assert backoff_delays(5, 2, 10) == [2, 4, 8, 10]
    calls, waits = [], []
    def flaky():
        calls.append(1)
        if len(calls) < 3:
            raise OSError("x")
        return "ok"
    assert retry_call(flaky, 5, 1, 4, sleep=waits.append) == "ok" and waits == [1, 2]
    with pytest.raises(OSError):
        retry_call(lambda: (_ for _ in ()).throw(OSError("always")), 3, 1, 4, sleep=lambda s: None)


def test_run_ledger_ok_partial_failed_skipped():
    led = Ledger(":memory:")
    def boom(ctx): raise RuntimeError("no")
    ok = run_feed(Feed([Stage("a", lambda c: None), Stage("b", lambda c: None)]), led)
    part = run_feed(Feed([Stage("a", lambda c: None), Stage("opt", boom, required=False), Stage("c", lambda c: None)]), led)
    bad = run_feed(Feed([Stage("a", boom), Stage("b", lambda c: None)]), led)
    assert (ok.status, part.status, bad.status) == ("ok", "partial", "failed")
    assert [s["status"] for s in part.stages] == ["ok", "failed", "ok"]       # the optional failure did not stop stage c
    assert [s["status"] for s in bad.stages] == ["failed", "skipped"]          # a required failure skips the rest
    assert [r["status"] for r in led.runs("t")] == ["failed", "partial", "ok"]
    assert led.last_success("t") is not None


def test_backfill_uses_the_same_path_and_windows():
    led = Ledger(":memory:")
    seen = []
    f = Feed([Stage("a", lambda c: seen.append(c.window))])
    rs = backfill(f, led, datetime(2026, 11, 1, tzinfo=UTC), datetime(2026, 11, 4, tzinfo=UTC), timedelta(days=1))
    assert len(rs) == 3 and seen[0] == (datetime(2026, 11, 1, tzinfo=UTC), datetime(2026, 11, 2, tzinfo=UTC))
    assert seen[-1][1] == datetime(2026, 11, 4, tzinfo=UTC)


def test_due_respects_pause_run_now_and_schedule():
    led, f = Ledger(":memory:"), Feed([])
    now = datetime(2026, 11, 21, 12, 0, tzinfo=UTC)
    assert due(f, led, now, None)
    assert not due(f, led, now, now - timedelta(seconds=10))
    assert due(f, led, now, now - timedelta(seconds=61))
    led.set_paused("t", True)
    assert not due(f, led, now, None)
    led.set_paused("t", False); led.request_run_now("t")
    assert due(f, led, now, now - timedelta(seconds=1)) and not due(f, led, now, now - timedelta(seconds=1))   # run-now is consumed once


def test_delivery_is_idempotent_and_dead_letters_instead_of_losing():
    led, sink = Ledger(":memory:"), MemSink()
    units = [{"key": f"k{i}", "payload": {"i": i}} for i in range(5)]
    d = Deliverer("t", led, sink, 1, attempts=3, base=0, cap=0, sleep=lambda s: None)
    assert d.deliver(units, batch_size=2) == (5, 0, 0)
    assert d.deliver(units, batch_size=2) == (0, 5, 0)                         # re-running the window never doubles rows
    assert sum(len(b) for b in sink.batches) == 5
    bad = Deliverer("t2", led, MemSink(fail_times=99), 2, attempts=2, base=0, cap=0, sleep=lambda s: None)
    assert bad.deliver(units[:2]) == (0, 0, 2)
    assert len(led.dead_letters("t2")) == 2 and not led.is_delivered("t2", "k0")
    ok_after = Deliverer("t3", led, MemSink(fail_times=1), 3, attempts=3, base=0, cap=0, sleep=lambda s: None)
    assert ok_after.deliver(units[:2]) == (2, 0, 0) and not led.dead_letters("t3")   # one transient failure is retried


def test_http_sink_posts_with_token_and_maps_errors():
    import httpx
    seen = {}
    def handler(req):
        seen["url"], seen["auth"], seen["body"] = str(req.url), req.headers.get("authorization"), req.content
        return httpx.Response(int(req.headers.get("x-code", "200")))
    sink = HttpSink("http://owner:1", "/internal/v1/ingest/x", "tok", transport=httpx.MockTransport(handler))
    sink.send([{"key": "a", "payload": {}}])
    assert seen["url"] == "http://owner:1/internal/v1/ingest/x" and seen["auth"] == "Bearer tok" and b'"units"' in seen["body"]
    bad = HttpSink("http://owner:1", "/p", "", transport=httpx.MockTransport(lambda r: httpx.Response(503)))
    with pytest.raises(DeliveryError):
        bad.send([])
    with pytest.raises(NotConfigured):
        HttpSink("", "/p", "")


def test_the_ledger_schema_ships_inside_the_package_so_an_installed_image_can_start():
    from ingestion_service.runner import ledger as mod
    assert mod._SCHEMA.is_file() and mod._SCHEMA.parent.name == "migrations" and mod._SCHEMA.parent.parent.name == "ingestion_service"
