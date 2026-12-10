"""Tests for the one-way data diode JSON spool, collector, and consumer pipeline."""

from __future__ import annotations

import os
import sys
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from pathlib import Path
from unittest.mock import MagicMock

import pytest

_ADSB_BACKEND = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
_INGESTOR_DIR = os.path.join(_ADSB_BACKEND, "ingestor")
for _p in (_ADSB_BACKEND, _INGESTOR_DIR):
    if _p not in sys.path:
        sys.path.insert(0, _p)

import diode_collector  # noqa: E402
import diode_consumer  # noqa: E402
import diode_spool  # noqa: E402
import ingest_shakti  # noqa: E402


def test_spool_atomic_roundtrip_and_order(tmp_path):
    spool = diode_spool.DiodeSpool(tmp_path, compress=True, processed_ttl_hours=24)
    t1 = datetime(2026, 12, 4, 7, 0, 0, tzinfo=timezone.utc)
    t2 = t1 + timedelta(seconds=5)

    e1 = diode_spool.make_envelope(
        "live_poll",
        [{"hex": "AABBCC", "eta": t1, "alt": Decimal("32000.5")}],
        collected_at=t1,
        poll_count=0,
        refreshed_sources=["fr24"],
    )
    e2 = diode_spool.make_envelope(
        "live_poll",
        [{"hex": "DDEEFF"}],
        collected_at=t2,
        poll_count=3,
        refreshed_sources=["adsb"],
    )

    p2 = spool.write_batch(e2)
    p1 = spool.write_batch(e1)
    inbox = spool.list_inbox()
    assert [p.name for p in inbox] == [p1.name, p2.name]

    loaded = spool.read_batch(p1)
    assert loaded["batch_id"] == e1["batch_id"]
    assert loaded["records"][0]["alt"] == 32000.5
    assert loaded["records"][0]["eta"] == t1.isoformat()

    archived = spool.mark_processed(p1)
    assert not p1.exists()
    assert archived.exists()
    assert len(spool.list_inbox()) == 1

    # Prune with 0h retention removes archived file when mtime is backdated
    old_ts = (datetime.now(timezone.utc) - timedelta(hours=10)).timestamp()
    os.utime(archived, (old_ts, old_ts))
    assert spool.prune_processed(keep_hours=1.0) == 1
    assert not archived.exists()


def test_collector_does_not_touch_db_and_skips_idle_ticks(tmp_path, monkeypatch):
    spool = diode_spool.DiodeSpool(tmp_path, compress=False)
    collector = diode_collector.DiodeCollector(spool=spool)

    # Ensure collector never attempts DB connection
    monkeypatch.setattr(ingest_shakti, "get_conn", lambda: pytest.fail("collector must not connect to DB"))

    fr24_ts = datetime(2026, 12, 4, 7, 1, 0, tzinfo=timezone.utc)

    def fake_adsb(poll_count=0):
        rows = [({"hex": "4CA123", "lat": 28.5, "lon": 77.2}, "ADSB")]
        ingest_shakti._adsb_cache = {"ADSB_SWEEP": rows}
        return rows

    def fake_fr24(force=False):
        rows = [({"hex": "800AAA", "lat": 19.1, "lon": 72.8, "eta": fr24_ts}, "FR24")]
        ingest_shakti._fr24_cache = rows
        ingest_shakti._fr24_last_fetch = fr24_ts
        return rows

    def fake_opensky(force=False):
        rows = [({"hex": "760BBB", "lat": 22.5, "lon": 88.3}, "opensky")]
        ingest_shakti._opensky_cache = rows
        return rows

    monkeypatch.setattr(ingest_shakti, "fetch_adsb_sources", fake_adsb)
    monkeypatch.setattr(ingest_shakti, "fetch_fr24_worldwide", fake_fr24)
    monkeypatch.setattr(ingest_shakti, "fetch_opensky_api", fake_opensky)
    monkeypatch.setattr(ingest_shakti, "_emg_fetch_fi", lambda: None)

    out0 = collector.collect_live_poll(poll_count=0)
    assert out0 is not None and out0.exists()
    env = spool.read_batch(out0)
    assert env["feed_type"] == "live_poll"
    assert set(env["refreshed_sources"]) == {"adsb", "fr24", "opensky"}
    assert env["record_count"] == 3

    # Poll 1 has no source due -> no redundant JSON written
    assert collector.collect_live_poll(poll_count=1) is None


def test_consumer_drains_idempotently_and_isolates_corrupt_files(tmp_path, monkeypatch):
    spool = diode_spool.DiodeSpool(tmp_path, compress=True)
    consumer = diode_consumer.DiodeConsumer(spool=spool)

    t0 = datetime(2026, 12, 4, 7, 5, 0, tzinfo=timezone.utc)
    env = diode_spool.make_envelope(
        "live_poll",
        [
            {"source": "FR24", "source_group": "fr24", "ac": {"hex": "800AAA", "lat": 19.1, "lon": 72.8, "eta": t0.isoformat()}},
            {"source": "ADSB", "source_group": "adsb", "ac": {"hex": "800AAA", "lat": 19.1, "lon": 72.8}},
            {"source": "ADSB", "source_group": "adsb", "ac": {"hex": "4CA123", "lat": 28.5, "lon": 77.2}},
        ],
        collected_at=t0,
        poll_count=0,
        refreshed_sources=["fr24", "adsb"],
    )
    batch_path = spool.write_batch(env)

    # Corrupt file should move to failed/ without crashing
    corrupt_path = spool.inbox / "20261204T070501000000Z_000002_bad.json"
    corrupt_path.write_text("{not valid json", encoding="utf-8")

    ingested_ids = set()

    class FakeCursor:
        def __init__(self):
            self._row = None

        def execute(self, sql, params=None):
            if "SELECT 1 FROM flight_tracking_adsb.diode_ingest_log" in sql:
                self._row = (1,) if params[0] in ingested_ids else None
            elif "INSERT INTO flight_tracking_adsb.diode_ingest_log" in sql:
                ingested_ids.add(params[0])

        def fetchone(self):
            return self._row

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

    fake_conn = MagicMock()
    fake_conn.cursor.side_effect = lambda: FakeCursor()
    monkeypatch.setattr(ingest_shakti, "get_conn", lambda: fake_conn)

    captured = {}

    def fake_process(raw_ac, india_feat, *, collected_at=None, fi_rows=None, allow_emg_network=True):
        captured["raw_ac"] = raw_ac
        captured["collected_at"] = collected_at
        captured["allow_emg_network"] = allow_emg_network
        return ([{"hex": "800AAA", "last_seen_source": "FR24"}], [], [])

    def fake_persist(records, predictions, anomalies, *, collected_at=None):
        captured["persisted_count"] = len(records)
        captured["persist_ts"] = collected_at

    monkeypatch.setattr(ingest_shakti, "process_raw_batch", fake_process)
    monkeypatch.setattr(ingest_shakti, "persist_processed_batch", fake_persist)

    processed_count = consumer.drain_inbox(india_feat=None)
    assert processed_count == 1
    assert len(captured["raw_ac"]) == 2  # FR24 > ADSB hex dedup
    assert captured["raw_ac"][0][1] == "FR24"
    assert isinstance(captured["raw_ac"][0][0]["eta"], datetime)
    assert captured["collected_at"] == t0
    assert captured["persist_ts"] == t0
    assert captured["allow_emg_network"] is False
    assert captured["persisted_count"] == 1
    assert not batch_path.exists()
    assert (spool.failed / corrupt_path.name).exists()

    # Re-dropping the same batch_id is skipped idempotently
    spool.write_batch(env)
    assert consumer.drain_inbox(india_feat=None) == 0
    assert len(spool.list_inbox()) == 0


def test_collector_enriches_7500_squawk_and_consumer_persists(tmp_path, monkeypatch):
    spool = diode_spool.DiodeSpool(tmp_path, compress=False)
    collector = diode_collector.DiodeCollector(spool=spool)

    monkeypatch.setattr(ingest_shakti, "FR24_ENABLED", True)
    monkeypatch.setattr(ingest_shakti, "OPENSKY_ENABLED", False)

    def fake_adsb(poll_count=0):
        return []

    def fake_fr24(force=False):
        ts = datetime(2026, 12, 8, 9, 0, 0, tzinfo=timezone.utc)
        rows = [({"hex": "800750", "fr24_id": "3a998877", "squawk": "7500", "lat": 28.5, "lon": 77.2}, "FR24")]
        ingest_shakti._fr24_cache = rows
        ingest_shakti._fr24_last_fetch = ts
        return rows

    monkeypatch.setattr(ingest_shakti, "fetch_adsb_sources", fake_adsb)
    monkeypatch.setattr(ingest_shakti, "fetch_fr24_worldwide", fake_fr24)
    monkeypatch.setattr(ingest_shakti, "_emg_fetch_fi", lambda: None)
    monkeypatch.setattr(
        diode_collector.DiodeCollector,
        "_fetch_fr24_clickhandler",
        staticmethod(lambda ing, fid: {"identification": {"id": fid}, "trail": [{"lat": 28.4, "lng": 77.1, "alt": 12000, "spd": 410, "hd": 90, "ts": 1796720400}]}),
    )

    out = collector.collect_live_poll(poll_count=0)
    assert out is not None and out.exists()
    env = spool.read_batch(out)
    enrich = (env.get("extra") or {}).get("emergency_enrich") or []
    assert len(enrich) == 1
    assert enrich[0]["hex"] == "800750"
    assert enrich[0]["fr24_id"] == "3a998877"
    assert len(enrich[0]["data"]["trail"]) == 1

    # Consumer path applies emergency_enrich without network calls
    consumer = diode_consumer.DiodeConsumer(spool=spool)
    executed = []

    class FakeCur:
        def execute(self, sql, params=None):
            executed.append((sql.strip().split()[0], sql))
            if "SELECT 1 FROM flight_tracking_adsb.diode_ingest_log" in sql:
                self._row = None
            elif "SELECT id FROM flight_tracking_adsb.emergency_episodes" in sql:
                self._row = (42,)
            else:
                self._row = None

        def fetchone(self):
            return self._row

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

    fake_conn = MagicMock()
    fake_conn.cursor.side_effect = lambda: FakeCur()
    monkeypatch.setattr(ingest_shakti, "get_conn", lambda: fake_conn)
    monkeypatch.setattr(ingest_shakti, "process_raw_batch", lambda *a, **kw: ([], [], []))
    monkeypatch.setattr(ingest_shakti, "persist_processed_batch", lambda *a, **kw: None)

    assert consumer.drain_inbox(india_feat=None) == 1
    assert any("UPDATE flight_tracking_adsb.emergency_episodes SET meta" in s for _, s in executed)


def test_platform_emails_and_mirror_users_preserve_all_accounts(monkeypatch):
    import sys
    import types
    from adsb_backend import alert_config

    class FakeNewsCur:
        def execute(self, sql):
            raise RuntimeError("news db unreachable")
        def __enter__(self): return self
        def __exit__(self, *a): return False

    fake_news_mod = types.ModuleType("auth.user_store")
    fake_news_mod.NEWS_PG = types.SimpleNamespace(as_dsn_kwargs=lambda: {})
    monkeypatch.setitem(sys.modules, "auth.user_store", fake_news_mod)
    monkeypatch.setattr(ingest_shakti, "psycopg2", types.SimpleNamespace(connect=lambda **kw: (_ for _ in ()).throw(RuntimeError("no route"))))

    class MirrorCur:
        def execute(self, sql):
            self._rows = [("admin@fortress.local", "admin"), ("analyst@fortress.local", "user")]
        def fetchall(self):
            return self._rows
        def __enter__(self): return self
        def __exit__(self, *a): return False

    fake_flight_conn = MagicMock()
    fake_flight_conn.cursor.side_effect = lambda: MirrorCur()
    monkeypatch.setattr(ingest_shakti, "get_conn", lambda: fake_flight_conn)
    ingest_shakti._PLATFORM["t"] = -1e9
    ingest_shakti._platform_emails()
    assert ingest_shakti._PLATFORM["admins"] == {"admin@fortress.local"}
    assert ingest_shakti._PLATFORM["users"] == {"analyst@fortress.local"}

    monkeypatch.setenv("ADSB_DATABASE_URL", "postgresql://proc_adsb:pw@localhost/landing_flight")
    import psycopg2 as real_psycopg2
    class AlertMirrorCur:
        def execute(self, sql): pass
        def fetchall(self):
            return [("1", "admin@fortress.local", "admin", "Admin", "admin", True, ""), ("2", "u@fortress.local", "u1", "User 1", "user", True, "+919999")]
        def __enter__(self): return self
        def __exit__(self, *a): return False

    mock_c = MagicMock()
    mock_c.cursor.side_effect = lambda: AlertMirrorCur()
    monkeypatch.setattr(real_psycopg2, "connect", lambda *a, **kw: mock_c)
    users = alert_config._read_mirror_users()
    assert 1 in users and 2 in users
    assert users[2]["id"] == 2 and users[2]["role"] == "user" and users[2]["phone"] == "+919999"

