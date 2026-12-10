"""The daily online backup: consistent, small, verified, pruned, restorable."""
from __future__ import annotations

import json
from datetime import datetime, timedelta
from pathlib import Path

import duckdb
import pytest

from geoint.platform import backup as bk


def make_db(path: Path, rows: int = 500) -> duckdb.DuckDBPyConnection:
    c = duckdb.connect(str(path))
    c.execute("CREATE TABLE locations (location_id INTEGER PRIMARY KEY, name TEXT)")
    # a foreign key: COPY FROM DATABASE fails on this, EXPORT/IMPORT must not
    c.execute("CREATE TABLE changes (id INTEGER PRIMARY KEY, location_id INTEGER REFERENCES locations(location_id), km2 DOUBLE)")
    c.execute("CREATE SCHEMA access")
    c.execute("CREATE TABLE access.users (user_id TEXT PRIMARY KEY, email TEXT)")
    c.execute(f"INSERT INTO locations SELECT i, 'loc' || i FROM range(1, 11) t(i)")
    c.execute(f"INSERT INTO changes SELECT i, 1 + (i % 10), i * 0.5 FROM range(1, {rows + 1}) t(i)")
    c.execute("INSERT INTO access.users VALUES ('u1', 'a@x.org'), ('u2', 'b@x.org')")
    return c


def stamp(day: datetime) -> str:
    return f"{bk.PREFIX}{day.strftime(bk.STAMP_FORMAT)}"


def fake(root: Path, when: datetime) -> Path:
    p = root / stamp(when)
    p.mkdir(parents=True)
    (p / "MANIFEST.json").write_text("{}")
    return p


def test_backup_is_verified_and_restorable(tmp_path):
    conn = make_db(tmp_path / "live.duckdb")
    folder = bk.create_backup(conn, tmp_path / "backups", now=datetime(2026, 10, 19, 3, 0, 0))
    m = json.loads((folder / "MANIFEST.json").read_text())
    assert m["tables"]["main.locations"] == 10 and m["tables"]["main.changes"] == 500 and m["tables"]["access.users"] == 2
    assert (folder / "SHA256SUMS").exists() and not list((tmp_path / "backups").glob("*.partial"))
    conn.close()
    restored = tmp_path / "restored.duckdb"
    msg = bk.restore_latest(restored, tmp_path / "backups")
    assert "3 tables" in msg
    c = duckdb.connect(str(restored))
    assert c.execute("SELECT count(*) FROM changes").fetchone()[0] == 500
    assert c.execute("SELECT email FROM access.users WHERE user_id='u2'").fetchone()[0] == "b@x.org"
    c.close()


def test_restore_never_overwrites_a_database(tmp_path):
    (tmp_path / "geoint_master.duckdb").write_bytes(b"x")
    with pytest.raises(RuntimeError, match="refusing"):
        bk.restore_latest(tmp_path / "geoint_master.duckdb", tmp_path / "backups")


def test_a_damaged_backup_is_detected_and_older_one_is_used(tmp_path):
    conn = make_db(tmp_path / "live.duckdb")
    root = tmp_path / "backups"
    older = bk.create_backup(conn, root, now=datetime(2026, 10, 18, 3, 0, 0))
    newer = bk.create_backup(conn, root, now=datetime(2026, 10, 19, 3, 0, 0))
    conn.close()
    victim = next((newer / "export").glob("*.parquet"))
    victim.write_bytes(victim.read_bytes()[:-5] + b"XXXXX")
    with pytest.raises(RuntimeError, match="checksum"):
        bk.verify_backup(newer, root)
    msg = bk.restore_latest(tmp_path / "r.duckdb", root)
    assert older.name in msg                                   # fell back to the older, intact backup


def test_failed_backup_leaves_nothing_and_prunes_nothing(tmp_path):
    root = tmp_path / "backups"
    good = fake(root, datetime(2026, 10, 1, 3, 0, 0))
    class Broken:
        def cursor(self):
            raise RuntimeError("boom")
    with pytest.raises(RuntimeError):
        bk.create_backup(Broken(), root, now=datetime(2026, 10, 19, 3, 0, 0))
    assert not list(root.glob("*.partial")) and good.exists()


def test_retention_keeps_daily_then_weekly(tmp_path):
    root = tmp_path / "b"
    start = datetime(2026, 10, 19, 3, 0, 0)
    made = [fake(root, start - timedelta(days=n)) for n in range(0, 45)]      # one a day for 45 days
    keep = bk.select_to_keep(bk.list_backups(root), daily=7, weekly=4)
    names = {p.name for p in keep}
    assert len(keep) == 7 + 4
    for n in range(7):
        assert stamp(start - timedelta(days=n)) in names                      # the last 7 days are all there
    older = [p for p in keep if _day(p) < (start - timedelta(days=6)).date()]
    assert len(older) == 4 and len({_week(p) for p in older}) == 4            # one per week for 4 weeks beyond
    assert len(made) == 45


def _day(p):
    return bk._parse_stamp(p).date()


def _week(p):
    return bk._parse_stamp(p).date().isocalendar()[:2]


def test_prune_never_removes_the_newest_and_daily_is_at_least_one(tmp_path, monkeypatch):
    root = tmp_path / "b"
    for n in range(5):
        fake(root, datetime(2026, 10, 19 - n, 3, 0, 0))
    monkeypatch.setenv("GEOINT_BACKUP_DAILY", "0")
    monkeypatch.setenv("GEOINT_BACKUP_WEEKLY", "0")
    assert bk.keep_counts() == (1, 0)
    removed = bk.prune(root)
    assert len(removed) == 4 and [p.name for p in bk.list_backups(root)] == [stamp(datetime(2026, 10, 19, 3, 0, 0))]


def test_two_backups_the_same_day_keep_only_the_newest(tmp_path):
    root = tmp_path / "b"
    early = fake(root, datetime(2026, 10, 19, 3, 0, 0))
    late = fake(root, datetime(2026, 10, 19, 15, 30, 0))
    keep = bk.select_to_keep(bk.list_backups(root), 7, 4)
    assert keep == {late} and early not in keep


def test_schedule_and_catchup(tmp_path):
    assert bk.next_run(datetime(2026, 10, 19, 2, 0), "03:00") == datetime(2026, 10, 19, 3, 0)
    assert bk.next_run(datetime(2026, 10, 19, 3, 0), "03:00") == datetime(2026, 10, 20, 3, 0)
    root = tmp_path / "b"
    assert bk.needs_catchup(root)                                              # none yet
    fake(root, datetime(2026, 10, 19, 3, 0, 0))
    assert not bk.needs_catchup(root, datetime(2026, 10, 19, 20, 0, 0))
    assert bk.needs_catchup(root, datetime(2026, 10, 20, 5, 30, 0))            # a missed night (26 h)


def test_partial_and_unfinished_folders_are_not_backups(tmp_path):
    root = tmp_path / "b"
    (root / (stamp(datetime(2026, 10, 19, 3, 0, 0)) + ".partial")).mkdir(parents=True)
    (root / stamp(datetime(2026, 10, 18, 3, 0, 0))).mkdir()                      # no MANIFEST.json: unfinished
    assert bk.list_backups(root) == []


def test_audit_anchors_travel_with_the_backup_and_come_back(tmp_path, monkeypatch):
    anchors = tmp_path / "live" / "audit-anchors.log"
    anchors.parent.mkdir()
    anchors.write_text("2026-10-19 seq=42 hash=abc\n")
    monkeypatch.setenv("GEOINT_AUDIT_ANCHORS_FILE", str(anchors))
    conn = make_db(tmp_path / "live.duckdb")
    folder = bk.create_backup(conn, tmp_path / "backups", now=datetime(2026, 10, 19, 3, 0, 0))
    conn.close()
    assert (folder / "audit-anchors.log").read_text() == anchors.read_text()
    restored_dir = tmp_path / "newserver"
    bk.restore_latest(restored_dir / "geoint_master.duckdb", tmp_path / "backups")
    assert (restored_dir / "audit-anchors.log").read_text() == anchors.read_text()


def test_an_operator_can_ask_for_a_backup_with_a_marker_file(tmp_path, monkeypatch):
    """`tools/geoint.sh backup` drops a marker; the loop inside the application takes the backup once and removes the marker."""
    import asyncio
    from geoint.platform import backup

    calls = []
    monkeypatch.setattr(backup, "run_backup_now", lambda: calls.append(1))

    async def go():
        task = asyncio.create_task(backup.backup_trigger_loop(poll=0.02, root=tmp_path))
        await asyncio.sleep(0.1)
        assert calls == []                                        # nothing asked: nothing done
        (tmp_path / backup.TRIGGER_FILE).write_text("")
        await asyncio.sleep(0.3)
        task.cancel()
    asyncio.run(go())
    assert calls == [1] and not (tmp_path / backup.TRIGGER_FILE).exists()


def test_a_failing_backup_does_not_stop_the_trigger_loop(tmp_path, monkeypatch):
    import asyncio
    from geoint.platform import backup

    calls = []

    def boom():
        calls.append(1)
        raise RuntimeError("disk full")
    monkeypatch.setattr(backup, "run_backup_now", boom)

    async def go():
        task = asyncio.create_task(backup.backup_trigger_loop(poll=0.02, root=tmp_path))
        (tmp_path / backup.TRIGGER_FILE).write_text("")
        await asyncio.sleep(0.2)
        (tmp_path / backup.TRIGGER_FILE).write_text("")
        await asyncio.sleep(0.2)
        assert not task.done()
        task.cancel()
    asyncio.run(go())
    assert len(calls) == 2
