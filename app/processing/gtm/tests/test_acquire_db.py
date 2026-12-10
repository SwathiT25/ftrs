"""Acquisition against a throwaway committed schema (tmc_stage_raw*), dropped afterwards. Run:  TMC_STAGING_TESTS=1 pytest tests/test_acquire_db.py"""

import fcntl
import threading
import time
from datetime import datetime, timedelta, timezone

import psycopg
import pytest

from gtm.acquire import config, download, ingest, loop, masterlist
from tests.acquire_support import FakeSession, entry, make_row, make_zip, masterlist_line, raw_stage, zip_name
from tests.test_acquire import sandbox  # noqa: F401  (fixture)

pytestmark = pytest.mark.staging_db


@pytest.fixture
def schema(dsn):
    with raw_stage(dsn) as s:
        yield s


@pytest.fixture
def conn(dsn, schema):
    """depends on `schema` so it is torn down FIRST: an open read transaction would otherwise block the schema's DROP ... CASCADE"""
    c = psycopg.connect(dsn)
    yield c
    c.rollback()
    c.close()


def _files(tmp_path, ftype, spec):
    """spec = {ts: [keys]} -> [(zip_name, path)] with real CSV files (header + rows)"""
    out = []
    for ts, keys in spec.items():
        p = tmp_path / f"{ts}.{ftype}.csv"
        p.write_text("\t".join(["h"] * 3) + "\n" + "\n".join(make_row(ftype, k) for k in keys) + "\n")
        out.append((zip_name(ts, ftype), p))
    return out


def _n(conn, schema, ftype):
    return conn.execute(f'SELECT count(*) FROM "{schema}"."{config.TABLES[ftype]}"').fetchone()[0]


def test_ensure_tables_creates_once_and_builds_indexes_only_for_new_tables(conn, schema):
    c1 = ingest.ensure_tables(conn, schema)
    assert all(c1.values())
    idx = {r[0] for r in conn.execute("SELECT indexname FROM pg_indexes WHERE schemaname=%s", (schema,)).fetchall()}
    assert {"events_dateadded_idx", "mentions_globaleventid_idx", "gkg_v2documentidentifier_idx"} <= idx
    n_before = len(idx)
    assert not any(ingest.ensure_tables(conn, schema).values())                       # second call: nothing created
    assert len(conn.execute("SELECT indexname FROM pg_indexes WHERE schemaname=%s", (schema,)).fetchall()) == n_before


@pytest.mark.parametrize("ftype", ["export", "mentions", "gkg"])
def test_ingest_loads_and_is_idempotent(conn, schema, tmp_path, ftype):
    ingest.ensure_tables(conn, schema)
    files = _files(tmp_path, ftype, {"20261106120000": [1, 2, 3], "20261106121500": [4, 5]})
    r = ingest.ingest_files(conn, schema, ftype, files, reject_dir=tmp_path)
    assert (r["claimed"], r["skipped_claimed"], r["inserted"]) == (2, 0, 5) and _n(conn, schema, ftype) == 5
    assert conn.execute(f'SELECT filename, ftype, rows_inserted FROM "{schema}"."{config.PROCESSED_TABLE}" ORDER BY 1').fetchall() == \
        [(files[0][0], ftype, 3), (files[1][0], ftype, 2)]
    src = {x[0] for x in conn.execute(f'SELECT DISTINCT source_file FROM "{schema}"."{config.TABLES[ftype]}"').fetchall()}
    assert src == {files[0][0], files[1][0]}                                          # source_file is the ZIP name
    r2 = ingest.ingest_files(conn, schema, ftype, files, reject_dir=tmp_path)         # the same files again
    assert (r2["claimed"], r2["skipped_claimed"], r2["inserted"]) == (0, 2, 0) and _n(conn, schema, ftype) == 5


def test_mentions_are_never_duplicated_even_if_a_file_is_offered_twice(conn, schema, tmp_path):
    ingest.ensure_tables(conn, schema)
    files = _files(tmp_path, "mentions", {"20261106120000": [1, 1, 2]})               # same (event, url)? no natural key: all 3 rows load once
    ingest.ingest_files(conn, schema, "mentions", files, reject_dir=tmp_path)
    ingest.ingest_files(conn, schema, "mentions", files, reject_dir=tmp_path)
    assert _n(conn, schema, "mentions") == 3
    ids = [r[0] for r in conn.execute(f'SELECT id FROM "{schema}".gdelt_mentions ORDER BY id').fetchall()]
    assert len(ids) == len(set(ids)) == 3                                             # identity column filled


def test_primary_key_conflicts_record_the_true_inserted_count(conn, schema, tmp_path):
    ingest.ensure_tables(conn, schema)
    files = _files(tmp_path, "export", {"20261106120000": [1, 2, 3], "20261106121500": [3, 4]})   # event 3 appears in both
    r = ingest.ingest_files(conn, schema, "export", files, reject_dir=tmp_path)
    assert _n(conn, schema, "export") == 4 and r["inserted"] == 4 and r["rows_read"] == 5
    rows = dict(conn.execute(f'SELECT filename, rows_inserted FROM "{schema}"."{config.PROCESSED_TABLE}"').fetchall())
    assert sum(rows.values()) == 4


def test_wrong_width_rows_are_quarantined_not_loaded(conn, schema, tmp_path):
    ingest.ensure_tables(conn, schema)
    p = tmp_path / "20261106120000.export.csv"
    p.write_text("h\n" + make_row("export", 1) + "\nonly\ttwo\n")
    r = ingest.ingest_files(conn, schema, "export", [(zip_name("20261106120000", "export"), p)], reject_dir=tmp_path)
    assert r["inserted"] == 1 and r["rejected"] == 1
    assert "only\ttwo" in (tmp_path / "ingest_rejects.export.tsv").read_text()


def test_a_failure_mid_batch_rolls_back_data_and_file_log_together(conn, schema, tmp_path):
    ingest.ensure_tables(conn, schema)
    good = _files(tmp_path, "export", {"20261106120000": [1, 2]})
    missing = [(zip_name("20261106121500", "export"), tmp_path / "does_not_exist.csv")]
    with pytest.raises(FileNotFoundError):
        ingest.ingest_files(conn, schema, "export", good + missing, reject_dir=tmp_path)
    assert _n(conn, schema, "export") == 0
    assert conn.execute(f'SELECT count(*) FROM "{schema}"."{config.PROCESSED_TABLE}"').fetchone()[0] == 0     # nothing marked loaded
    r = ingest.ingest_files(conn, schema, "export", good, reject_dir=tmp_path)                                 # and a retry works
    assert r["inserted"] == 2


def test_a_file_claimed_by_someone_else_is_skipped_not_loaded(conn, schema, tmp_path):
    ingest.ensure_tables(conn, schema)
    files = _files(tmp_path, "mentions", {"20261106120000": [1, 2]})
    conn.execute(f'INSERT INTO "{schema}"."{config.PROCESSED_TABLE}" (filename, ftype, rows_inserted) VALUES (%s, %s, %s)', (files[0][0], "mentions", 2))
    conn.commit()
    r = ingest.ingest_files(conn, schema, "mentions", files, reject_dir=tmp_path)
    assert r["skipped_claimed"] == 1 and _n(conn, schema, "mentions") == 0


def test_two_concurrent_writers_load_a_mentions_file_exactly_once(dsn, schema, tmp_path):
    """writer A claims the file inside an open transaction; writer B (a second host, or the external feed) must wait for A and then skip"""
    with psycopg.connect(dsn) as setup:
        ingest.ensure_tables(setup, schema)
    files = _files(tmp_path, "mentions", {"20261106120000": [1, 2, 3, 4]})
    a, b = psycopg.connect(dsn), psycopg.connect(dsn)
    try:
        a.execute(f'INSERT INTO "{schema}"."{config.PROCESSED_TABLE}" (filename, ftype, rows_inserted) VALUES (%s, %s, NULL)', (files[0][0], "mentions"))
        a.execute(f'INSERT INTO "{schema}".gdelt_mentions (globaleventid, source_file) VALUES (%s, %s)', ("1", files[0][0]))   # A's load, uncommitted
        out = {}

        def run_b():
            out["r"] = ingest.ingest_files(b, schema, "mentions", files, reject_dir=tmp_path)

        t = threading.Thread(target=run_b)
        t.start()
        time.sleep(1.5)
        assert t.is_alive(), "B must block on A's uncommitted claim"
        a.commit()
        t.join(30)
        assert not t.is_alive() and out["r"]["skipped_claimed"] == 1 and out["r"]["inserted"] == 0
        assert a.execute(f'SELECT count(*) FROM "{schema}".gdelt_mentions').fetchone()[0] == 1       # only A's row, B loaded nothing
    finally:
        a.close()
        b.close()


def test_day_log_matches_the_per_file_sums_and_status_follows_missing_published_files(conn, schema, tmp_path):
    ingest.ensure_tables(conn, schema)
    spec = {"20261104183000": [1, 2], "20261104184500": [3], "20261105181500": [4, 5, 6]}         # all inside the IST day 20261105
    files = _files(tmp_path, "export", spec)
    ingest.ingest_files(conn, schema, "export", files, reject_dir=tmp_path)
    published = {"export": [f[0] for f in files] + [zip_name("20261104190000", "export")]}         # one published file is not loaded
    out = ingest.update_day_log(conn, schema, [(z[:14], "export") for z, _ in files], published)
    assert out == [("20261105", "export", "partial", 6)]
    out = ingest.update_day_log(conn, schema, [("20261104183000", "export")], {"export": [f[0] for f in files]})
    assert out == [("20261105", "export", "done", 6)]
    assert conn.execute(f'SELECT target_date, ftype, status, rows_inserted FROM "{schema}"."{config.DAY_LOG_TABLE}"').fetchall() == \
        [("20261105", "export", "done", 6)]


# ------------------------------------------------------------------------------------------------------------------ whole cycle
def _publish(sandbox, slots):
    """write a master list + fake HTTP routes for `slots` timestamps x 3 types; -> (session, {zip: body})"""
    routes, lines = {}, []
    for ts, keys in slots.items():
        for ft in ("export", "mentions", "gkg"):
            body = make_zip(ft, keys)
            e = entry(ts, ft, body)
            routes[e[4]] = body
            lines.append(masterlist_line(e))
    config.MASTERLIST.parent.mkdir(parents=True, exist_ok=True)
    config.MASTERLIST.write_text("\n".join(lines) + "\n")
    return FakeSession(routes), routes


def test_acquire_once_end_to_end(dsn, schema, sandbox, monkeypatch):
    now = datetime(2026, 11, 6, 17, 0, tzinfo=timezone.utc)
    session, routes = _publish(sandbox, {"20261106160000": [1, 2], "20261106161500": [3]})
    monkeypatch.setattr(download, "make_session", lambda *_a, **_k: session)
    r = loop.acquire_once(dsn, raw_schema=schema, tmc_schema=None, lookback_hours=6, now=now)
    assert r["result"] == "ok" and r["published"] == 6 and r["loaded_files"] == 6 and r["rows_inserted"] == 2 * 3 + 1 * 3
    assert r["newest_loaded"] == "20261106161500" and r["errors"] == {}
    assert not list((sandbox / "data").rglob("*.csv"))                                  # CSVs removed after loading (GTM_KEEP_CSV=0)
    assert {x[1] for x in r["day_log"]} == {"export", "mentions", "gkg"}
    r2 = loop.acquire_once(dsn, raw_schema=schema, tmc_schema=None, lookback_hours=6, now=now)
    assert r2["result"] == "idle" and r2["todo"] == 0 and r2["already_loaded"] == 6
    with psycopg.connect(dsn) as c:
        assert [_n(c, schema, ft) for ft in ("export", "mentions", "gkg")] == [3, 3, 3]


def test_acquire_once_retries_a_failed_file_next_cycle_and_loads_the_rest(dsn, schema, sandbox, monkeypatch):
    now = datetime(2026, 11, 6, 17, 0, tzinfo=timezone.utc)
    session, routes = _publish(sandbox, {"20261106160000": [1], "20261106161500": [2]})
    flaky = next(u for u in routes if u.endswith("20261106161500.export.CSV.zip"))
    good = routes[flaky]
    routes[flaky] = b"corrupt-not-the-advertised-bytes"
    monkeypatch.setattr(download, "make_session", lambda *_a, **_k: session)
    r = loop.acquire_once(dsn, raw_schema=schema, tmc_schema=None, lookback_hours=6, now=now)
    assert r["result"] == "partial" and r["download_errors"] == 1 and r["loaded_files"] == 5
    routes[flaky] = good                                                                  # upstream fixed
    r2 = loop.acquire_once(dsn, raw_schema=schema, tmc_schema=None, lookback_hours=6, now=now)
    assert r2["result"] == "ok" and r2["loaded_files"] == 1 and r2["todo"] == 1
    with psycopg.connect(dsn) as c:
        assert _n(c, schema, "export") == 2


def test_acquire_once_dry_run_writes_nothing_and_a_held_lock_returns_locked(dsn, schema, sandbox, monkeypatch):
    now = datetime(2026, 11, 6, 17, 0, tzinfo=timezone.utc)
    session, _ = _publish(sandbox, {"20261106160000": [1]})
    monkeypatch.setattr(download, "make_session", lambda *_a, **_k: session)
    r = loop.acquire_once(dsn, raw_schema=schema, tmc_schema=None, lookback_hours=6, dry_run=True, now=now)
    assert r["result"] == "dry_run" and r["todo"] == 3 and not session.calls
    with psycopg.connect(dsn) as c:
        assert c.execute("SELECT to_regclass(%s)", (f"{schema}.gdelt_events",)).fetchone()[0] is None   # nothing created
    config.STATE_DIR.mkdir(parents=True, exist_ok=True)
    with open(config.STATE_DIR / "acquire.lock", "w") as fh:
        fcntl.flock(fh, fcntl.LOCK_EX)
        assert loop.acquire_once(dsn, raw_schema=schema, tmc_schema=None, lookback_hours=6, now=now)["result"] == "locked"


def test_acquire_once_with_a_stale_or_missing_master_list_fails_loudly(dsn, schema, sandbox):
    r = loop.acquire_once(dsn, raw_schema=schema, tmc_schema=None, lookback_hours=6)
    assert r["result"] == "failed" and "master-list" in r["note"]
