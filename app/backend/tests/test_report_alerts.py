"""Offline tests for report_alerts_backend: how runs become notifications, seen marks, ownership and the routes."""

from __future__ import annotations

import contextlib
import datetime as dt

import pytest
from fastapi.testclient import TestClient

from auth.deps import require_user
from report_alerts_backend import main as rmain
from report_alerts_backend import store

UTC = dt.timezone.utc
USER = {"id": 7, "username": "ann", "role": "user"}


def run(source, rid, day, *, sid=1, name="Daily", status="sent", n=3, summary="## Heading\n**Bold** text of the summary " + "x" * 400, hour=8):
    return {"source": source, "run_id": rid, "session_id": sid, "name": name, "run_at": dt.datetime(*day, hour, 0, tzinfo=UTC),
            "window_start": dt.datetime(*day, 0, 0, tzinfo=UTC), "window_end": dt.datetime(*day, hour, 0, tzinfo=UTC), "status": status,
            "n_items": n, "summary": summary, "day": dt.date(*day)}


@pytest.fixture
def fake(monkeypatch):
    class F:
        runs, seen, marked = [], set(), []
    f = F()
    f.runs, f.seen, f.marked = [], set(), []
    monkeypatch.setattr(store, "_run_rows", lambda source, uid, *, day=None, days=30, limit=300: [r for r in f.runs if r["source"] == source and (day is None or r["day"].isoformat() == day)])
    monkeypatch.setattr(store, "_seen_ids", lambda uid, rows: {(r["source"], str(r["run_id"])) for r in rows if (r["source"], str(r["run_id"])) in f.seen})
    monkeypatch.setattr(store, "_today", lambda: "2026-10-28")

    @contextlib.contextmanager
    def conn():
        class Cur:
            rowcount = 1
            def __enter__(s): return s
            def __exit__(s, *a): return False
            def execute(s, sql, args=()): f.marked.append((sql.split()[0], args))
        class C:
            def cursor(s, **k): return Cur()
        yield C()
    monkeypatch.setattr(store, "news_conn", conn)
    return f


def test_excerpt_strips_markdown_and_is_short():
    e = store.excerpt("## Title\n\n**Bold** and *italic* text " + "word " * 100)
    assert "#" not in e and "*" not in e and len(e) <= store.EXCERPT_CHARS + 1 and e.endswith("…")
    assert store.excerpt(None) == "" and store.excerpt("short") == "short"


def test_news_and_social_runs_are_one_feed_newest_first_with_seen(fake):
    fake.runs = [run("news", 1, (2026, 10, 28), hour=9), run("social", 5, (2026, 10, 28), hour=10), run("news", 2, (2026, 10, 27))]
    fake.seen = {("news", "2")}
    items = store.feed(7)
    assert [i["key"] for i in items] == ["social:5", "news:1", "news:2"]
    assert [i["seen"] for i in items] == [False, False, True]
    assert items[0]["count"] == 3 and items[0]["name"] == "Daily" and items[0]["day"] == "2026-10-28"
    assert store.feed(7, status="unseen")[0]["key"] == "social:5" and len(store.feed(7, status="unseen")) == 2
    assert [i["key"] for i in store.feed(7, status="seen")] == ["news:2"]
    assert [i["key"] for i in store.feed(7, day="2026-10-27")] == ["news:2"]


def test_days_count_per_day_and_unseen(fake):
    fake.runs = [run("news", 1, (2026, 10, 28)), run("social", 5, (2026, 10, 28)), run("news", 2, (2026, 10, 27))]
    fake.seen = {("news", "1")}
    assert store.days(7) == [{"day": "2026-10-28", "total": 2, "unseen": 1}, {"day": "2026-10-27", "total": 1, "unseen": 1}]
    assert store.unread(7) == {"count": 2, "today": 1}


def test_marking_seen_only_touches_the_callers_own_runs(fake):
    fake.runs = [run("news", 1, (2026, 10, 28)), run("social", 5, (2026, 10, 28))]
    n = store.mark_seen(7, ["news:1", "news:999", "social:5", "junk", "other:1", "news:x"])
    assert n == 2                                                          # 999 is not the caller's, junk / other / x are not keys
    assert sorted(a for sql, a in fake.marked if sql == "INSERT") == [(7, "news", "1"), (7, "social", "5")]
    assert store.mark_seen(7, ["news:999"]) == 0
    fake.marked.clear()
    assert store.mark_seen(7, all_=True, day="2026-10-28") == 2 and len(fake.marked) == 2
    fake.runs = []
    assert store.mark_seen(7, all_=True) == 0


def test_parse_key():
    assert store.parse_key("news:12") == ("news", "12") and store.parse_key("social:3") == ("social", "3")
    assert store.parse_key("social:75146a17957a4795a6442e3611c837b8") == ("social", "75146a17957a4795a6442e3611c837b8")   # Social run ids are hex text
    for bad in ("news", "news:", "mail:4", "", None, "news:1;drop", "social:" + "a" * 65, "news:a b"):
        assert store.parse_key(bad) is None


def test_only_content_runs_are_notifications():
    assert store.CONTENT_STATUSES == ("sent", "partial")


@pytest.fixture
def client(monkeypatch):
    rmain.app.dependency_overrides[require_user] = lambda: USER
    c = TestClient(rmain.app)
    yield c
    rmain.app.dependency_overrides.clear()


def test_routes_pass_the_account_and_filters(client, monkeypatch):
    seen = {}
    monkeypatch.setattr(store, "feed", lambda uid, **kw: seen.update(uid=uid, kw=kw) or [])
    assert client.get("/api/report-alerts/feed", params={"status": "unseen", "date": "2026-10-28", "limit": 20}).json()["items"] == []
    assert seen["uid"] == 7 and seen["kw"] == {"status": "unseen", "day": "2026-10-28", "limit": 20}
    monkeypatch.setattr(store, "days", lambda uid, n: [{"day": "2026-10-28", "total": 1, "unseen": 1}])
    assert client.get("/api/report-alerts/days", params={"days": 14}).json()["days"][0]["total"] == 1
    monkeypatch.setattr(store, "unread", lambda uid: {"count": 2, "today": 1})
    assert client.get("/api/report-alerts/unread").json() == {"count": 2, "today": 1}
    monkeypatch.setattr(store, "mark_seen", lambda uid, keys, all_=False, day=None: seen.update(mk=(uid, keys, all_, day)) or 3)
    assert client.post("/api/report-alerts/seen", json={"keys": ["news:1"]}).json() == {"marked": 3} and seen["mk"] == (7, ["news:1"], False, None)
    assert client.post("/api/report-alerts/seen", json={"all": True, "date": "2026-10-28"}).status_code == 200


def test_routes_validate_inputs(client):
    assert client.get("/api/report-alerts/feed", params={"status": "maybe"}).status_code == 422
    assert client.get("/api/report-alerts/feed", params={"date": "28/10/2026"}).status_code == 422
    assert client.get("/api/report-alerts/days", params={"days": 9999}).status_code == 422
    assert client.post("/api/report-alerts/seen", json={}).status_code == 422
    assert client.post("/api/report-alerts/seen", json={"keys": ["a"] * 501}).status_code == 422
    assert client.post("/api/report-alerts/seen", json={"all": True, "date": "bad"}).status_code == 422
    assert client.get("/api/report-alerts/run", params={"source": "email", "id": 1}).status_code == 422
    assert client.get("/api/report-alerts/run", params={"source": "news", "id": "1;drop"}).status_code == 422


def test_social_runs_are_addressed_by_their_hex_id(client, monkeypatch):
    seen = {}
    monkeypatch.setattr(store, "detail", lambda uid, source, rid: seen.update(a=(uid, source, rid)) or {"key": f"{source}:{rid}", "summary": "S", "references": []})
    assert client.get("/api/report-alerts/run", params={"source": "social", "id": "75146a17957a4795a6442e3611c837b8"}).status_code == 200
    assert seen["a"] == (7, "social", "75146a17957a4795a6442e3611c837b8")
    monkeypatch.setattr(store, "mark_seen", lambda uid, keys, all_=False, day=None: len(keys))
    assert client.post("/api/report-alerts/seen", json={"keys": ["social:75146a17957a4795a6442e3611c837b8"]}).json() == {"marked": 1}


def test_run_detail_is_404_for_someone_elses_run_and_503_when_unavailable(client, monkeypatch):
    monkeypatch.setattr(store, "detail", lambda uid, source, rid: None)
    r = client.get("/api/report-alerts/run", params={"source": "news", "id": 5})
    assert r.status_code == 404 and r.json()["error"] == "not_found"
    monkeypatch.setattr(store, "detail", lambda uid, source, rid: {"key": "news:5", "summary": "S", "references": []})
    assert client.get("/api/report-alerts/run", params={"source": "news", "id": 5}).json()["run"]["summary"] == "S"
    monkeypatch.setattr(store, "feed", lambda *a, **k: (_ for _ in ()).throw(RuntimeError("down")))
    r = client.get("/api/report-alerts/feed")
    assert r.status_code == 503 and r.json()["error"] == "service_unavailable"


def test_the_routes_need_a_signed_in_account():
    for route in rmain.router.routes:
        assert any(d.call is require_user for d in route.dependant.dependencies), route.path


def test_unified_api_routes_the_prefix_to_this_app():
    import unified_api
    assert unified_api._pick_child("/api/report-alerts/feed") is rmain.app
    assert unified_api._pick_child("/api/validation/places") is not rmain.app


def test_schema_setup_does_not_deadlock_on_its_own_pool_lock(monkeypatch):
    """Regression: ensure_schema held the lock and then asked for the same non-reentrant lock to build the pool, so the
    whole backend hung at startup. It must finish (and only once) with a fake pool."""
    import threading

    calls = []

    class Cur:
        def __enter__(self): return self
        def __exit__(self, *a): return False
        def execute(self, sql, args=()): calls.append(" ".join(str(sql).split())[:40])
        def fetchone(self): return None

    class Conn:
        def cursor(self, **k): return Cur()
        def commit(self): pass
        def rollback(self): pass

    class Pool:
        def __init__(self, *a, **k): pass
        def getconn(self): return Conn()
        def putconn(self, c): pass

    monkeypatch.setattr(store.psycopg2.pool, "ThreadedConnectionPool", Pool)
    monkeypatch.setattr(store, "social_connect", lambda: None)
    import types
    monkeypatch.setattr(store, "NEWS_PG", types.SimpleNamespace(as_dsn_kwargs=lambda: {}))
    monkeypatch.setattr(store, "_pool", None)
    monkeypatch.setattr(store, "_schema_done", False)
    t = threading.Thread(target=store.ensure_schema, daemon=True)
    t.start()
    t.join(5)
    assert not t.is_alive(), "ensure_schema hung (lock re-acquired)"
    assert store._schema_done is True
    n = len(calls)
    store.ensure_schema()                                  # a second call is a no-op
    assert len(calls) == n
