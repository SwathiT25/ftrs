"""Acquisition unit tests (no database writes): master list, downloader, ingest helpers, and a read-only parity check of the DDL against
the live raw tables."""

import json
import os
from datetime import datetime, timedelta, timezone

import psycopg
import pytest

from gtm.acquire import config, download, ingest, masterlist
from gtm.acquire.schema import SCHEMAS
from tests.acquire_support import FakeSession, Resp, entry, make_row, make_zip, masterlist_line, zip_name


@pytest.fixture
def sandbox(tmp_path, monkeypatch):
    """point every acquisition path at a temp dir"""
    monkeypatch.setattr(config, "STATE_DIR", tmp_path / "state")
    monkeypatch.setattr(config, "SOURCE_DIR", tmp_path / "source")
    monkeypatch.setattr(config, "MASTERLIST", tmp_path / "source" / "masterfilelist.txt")
    monkeypatch.setattr(config, "MASTERLIST_META", tmp_path / "state" / "masterlist.meta.json")
    monkeypatch.setattr(config, "MANIFEST", tmp_path / "state" / "manifest.json")
    monkeypatch.setattr(config, "DATA_DIR", tmp_path / "data")
    monkeypatch.setattr(config, "LOG_DIR", tmp_path / "logs")
    return tmp_path


def _write_list(path, n_slots=400, end="20261106163000"):
    """n_slots 15-minute slots ending at `end`, three files each, with real md5 of an empty body (only the format matters here)"""
    t = datetime.strptime(end, "%Y%m%d%H%M%S")
    lines = []
    for i in range(n_slots - 1, -1, -1):
        ts = (t - timedelta(minutes=15 * i)).strftime("%Y%m%d%H%M%S")
        for ft in ("export", "mentions", "gkg"):
            lines.append(f"100 {'a' * 32} http://data.gdeltproject.org/gdeltv2/{zip_name(ts, ft)}")
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("\n".join(lines) + "\n")
    return lines


# ------------------------------------------------------------------------------------------------------------------ master list
def test_parse_line_handles_both_zip_cases_and_rejects_garbage():
    e = masterlist.parse_line(f"100 {'a' * 32} http://x/gdeltv2/20261106161500.export.CSV.zip")
    assert e[:2] == ("20261106161500", "export") and e[5] == "20261106161500.export.CSV.zip"
    g = masterlist.parse_line(f"100 {'b' * 32} http://x/gdeltv2/20261106161500.gkg.csv.zip")
    assert g[1] == "gkg" and g[5].endswith(".gkg.csv.zip")
    for bad in ("", "garbage", f"100 {'a' * 31} http://x/20261106161500.export.CSV.zip", f"100 {'a' * 32} http://x/20261106161500.other.CSV.zip"):
        assert masterlist.parse_line(bad) is None


def test_tail_reading_returns_exactly_the_window_in_order(sandbox):
    lines = _write_list(config.MASTERLIST, n_slots=3000)               # ~9000 lines, bigger than the first 1 MiB chunk is not needed; force a small chunk too
    since = "20261105000000"
    got = masterlist.read_entries(since)
    expect = [masterlist.parse_line(x) for x in lines if x.split("/")[-1][:14] >= since]
    assert [e[5] for e in got] == sorted([e[5] for e in expect], key=lambda z: (z[:14], z.split(".")[1]))
    assert got[0][0] >= since and got[-1][0] == "20261106163000"
    assert masterlist.newest_ts() == "20261106163000"


def test_tail_reading_whole_file_when_since_is_older_than_everything(sandbox):
    _write_list(config.MASTERLIST, n_slots=20)
    assert len(masterlist.read_entries("20000101000000")) == 60


def test_lag_minutes_uses_the_newest_entry_not_the_mtime(sandbox):
    _write_list(config.MASTERLIST, n_slots=4, end="20261106120000")
    now = datetime(2026, 11, 6, 12, 40, tzinfo=timezone.utc)
    assert masterlist.lag_minutes(now=now) == pytest.approx(40.0)
    assert masterlist.lag_minutes(path=config.MASTERLIST.with_name("missing.txt")) is None


def test_refresh_unchanged_keeps_the_file(sandbox):
    _write_list(config.MASTERLIST, n_slots=4)
    before = config.MASTERLIST.read_bytes()
    r = masterlist.refresh(url="http://x/list", session=FakeSession({"http://x/list": Resp(status=304)}))
    assert r["status"] == "unchanged" and config.MASTERLIST.read_bytes() == before


def test_refresh_sends_validators_after_the_first_fetch(sandbox):
    _write_list(config.MASTERLIST, n_slots=4, end="20261106120000")
    body = config.MASTERLIST.read_bytes() + (f"100 {'c' * 32} http://data.gdeltproject.org/gdeltv2/20261106121500.export.CSV.zip\n").encode()
    s = FakeSession({"http://x/list": Resp(body, headers={"ETag": '"v2"', "Last-Modified": "Fri, 06 Nov 2026 12:20:00 GMT"})})
    r = masterlist.refresh(url="http://x/list", session=s)
    assert r["status"] == "updated" and r["newest_ts"] == "20261106121500"
    s2 = FakeSession({"http://x/list": Resp(status=304)})
    masterlist.refresh(url="http://x/list", session=s2)
    assert s2.calls[0][1]["headers"]["If-None-Match"] == '"v2"'


@pytest.mark.parametrize("why,body", [("empty", b""), ("garbage", b"not a master list\n"), ("older", None), ("shrunk", None)])
def test_refresh_never_swaps_in_an_invalid_list(sandbox, why, body):
    _write_list(config.MASTERLIST, n_slots=50, end="20261106120000")
    before = config.MASTERLIST.read_bytes()
    if why == "older":
        _write_list(config.MASTERLIST.with_name("o.txt"), n_slots=50, end="20261106110000")
        body = config.MASTERLIST.with_name("o.txt").read_bytes()
    if why == "shrunk":
        body = before[: len(before) // 2]
    r = masterlist.refresh(url="http://x/list", session=FakeSession({"http://x/list": Resp(body)}))
    assert r["status"] == "failed" and r["error"], why
    assert config.MASTERLIST.read_bytes() == before
    assert not config.MASTERLIST.with_name(config.MASTERLIST.name + ".new").exists()


def test_refresh_network_failure_leaves_the_file_alone(sandbox):
    _write_list(config.MASTERLIST, n_slots=4)
    before = config.MASTERLIST.read_bytes()
    r = masterlist.refresh(url="http://x/missing", session=FakeSession())          # 404
    assert r["status"] == "failed" and config.MASTERLIST.read_bytes() == before


# ------------------------------------------------------------------------------------------------------------------ downloader
def test_download_verifies_unzips_prepends_header_and_leaves_no_partial_file(sandbox, monkeypatch):
    monkeypatch.setattr(download, "MANIFEST_DAYS", 36500)   # fixed 2026-11 fixture dates would be pruned by the real 14-day window
    body = make_zip("export", [1, 2, 3])
    e = entry("20261106120000", "export", body)
    out = download.download_entries([e], session=FakeSession({e[4]: body}), log=lambda *_: None)
    assert out["downloaded"] == 1 and out["error"] == 0
    p = download.csv_path(e[0], "export")
    lines = p.read_text().splitlines()
    assert lines[0].split("\t") == SCHEMAS["export"] and len(lines) == 4
    assert not list(p.parent.glob("*.part"))
    m = json.loads(config.MANIFEST.read_text())[e[5]]
    assert m["md5_verified"] and m["downloaded"]


def test_download_second_run_skips_and_a_checksum_mismatch_is_an_error_with_nothing_on_disk(sandbox, monkeypatch):
    monkeypatch.setattr(download, "MANIFEST_DAYS", 36500)   # fixed 2026-11 fixture dates would be pruned by the real 14-day window
    body = make_zip("mentions", [1])
    good = entry("20261106120000", "mentions", body)
    bad = (*entry("20261106121500", "mentions", body)[:3], "0" * 32, *entry("20261106121500", "mentions", body)[4:])
    s = FakeSession({good[4]: body, bad[4]: body})
    r1 = download.download_entries([good, bad], session=s, log=lambda *_: None)
    assert (r1["downloaded"], r1["error"]) == (1, 1) and bad[5] in r1["errors"] and "checksum" in r1["errors"][bad[5]]
    assert not download.csv_path(bad[0], "mentions").exists()
    r2 = download.download_entries([good], session=s, log=lambda *_: None)
    assert r2["skip"] == 1 and r2["downloaded"] == 0


def test_download_rejects_a_zip_with_two_members(sandbox):
    import io
    import zipfile
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        zf.writestr("a.csv", "x\n")
        zf.writestr("b.csv", "y\n")
    body = buf.getvalue()
    e = entry("20261106120000", "gkg", body)
    r = download.download_entries([e], session=FakeSession({e[4]: body}), log=lambda *_: None)
    assert r["error"] == 1 and "unexpected zip contents" in r["errors"][e[5]]


def test_manifest_is_pruned_and_written_atomically(sandbox):
    old = (datetime.now(timezone.utc) - timedelta(days=40)).strftime("%Y%m%d%H%M%S")
    new = datetime.now(timezone.utc).strftime("%Y%m%d%H%M%S")
    download.save_manifest({f"{old}.export.CSV.zip": {"x": 1}, f"{new}.export.CSV.zip": {"x": 2}})
    assert list(json.loads(config.MANIFEST.read_text())) == [f"{new}.export.CSV.zip"]
    assert not list(config.STATE_DIR.glob("*.tmp"))


# ------------------------------------------------------------------------------------------------------------------ ingest helpers
def test_ist_day_boundaries():
    assert ingest.ist_day_of("20261104182959") == "20261104"
    assert ingest.ist_day_of("20261104183000") == "20261105"
    assert ingest.day_window_utc("20261105") == ("20261104183000", "20261105183000")


def test_copy_sql_uses_the_load_bearing_options():
    sql = ingest.copy_sql("gkg", '"t"')
    assert "FORMAT csv" in sql and "QUOTE E'\\b'" in sql and "ESCAPE E'\\b'" in sql and "DELIMITER E'\\t'" in sql


def test_line_feed_drops_header_appends_source_file_and_quarantines_bad_widths(tmp_path):
    import io
    p = tmp_path / "f.csv"
    good, short = make_row("export", 1), "a\tb"
    p.write_text("\t".join(SCHEMAS["export"]) + "\n" + good + "\n\n" + short + "\n" + make_row("export", 2) + "\r\n")
    stats = {"rows": 0, "rejected": 0, "per_file": {}}
    rej = io.StringIO()
    out = list(ingest.line_feed([("z.zip", p)], "export", rej, stats))
    assert len(out) == 2 and all(x.endswith("\tz.zip\n") for x in out)
    assert stats["rows"] == 2 and stats["rejected"] == 1 and stats["per_file"]["z.zip"] == {"rows": 2, "rejected": 1}
    assert "z.zip" in rej.getvalue() and "\t2\t" in rej.getvalue()


def test_identifiers_are_validated():
    with pytest.raises(ValueError):
        ingest._q("raw; drop table x")
    with pytest.raises(ValueError):
        config.raw_schema("Bad-Name")


def test_config_defaults_are_inside_this_folder():
    root = config.STATE_DIR.parent
    assert (root / "gtm").is_dir() and config.MANIFEST.parent == config.STATE_DIR and config.SOURCE_DIR.parent == root


# ------------------------------------------------------------------------------------------------------------------ parity with the live tables (read-only)
def test_ddl_matches_the_live_raw_tables(dsn):
    """our generated columns must equal the live raw.gdelt_* columns (names, order, types), or the TMC joins would read different data"""
    try:
        conn = psycopg.connect(dsn, connect_timeout=10, options="-c default_transaction_read_only=on")
    except psycopg.OperationalError:
        pytest.skip("database not reachable")
    with conn:
        cur = conn.cursor()
        for ft in config.FTYPES:
            cur.execute("SELECT column_name, data_type FROM information_schema.columns WHERE table_schema='raw' AND table_name=%s "
                        "ORDER BY ordinal_position", (config.TABLES[ft],))
            live = cur.fetchall()
            if not live:
                pytest.skip(f"raw.{config.TABLES[ft]} not present")
            ours = ([("id", "bigint")] if ft == "mentions" else []) + [(c, "text") for c in ingest.columns(ft)] + \
                   [("source_file", "text"), ("ingested_at", "timestamp with time zone")]
            assert live == ours, ft


# ------------------------------------------------------------------------------------------------------------------ append-only refresh
def _range_server(remote: bytes):
    def serve(kw):
        h = kw.get("headers", {}).get("Range")
        if not h:
            return Resp(remote, headers={"ETag": '"full"'})
        off = int(h.split("=")[1].rstrip("-"))
        if off >= len(remote):
            return Resp(status=416)
        return Resp(remote[off:], status=206)
    return FakeSession({"http://x/list": serve})


def _extended(end_old="20261106120000", extra_slots=2):
    base = _write_list(config.MASTERLIST, n_slots=200, end=end_old)
    t = datetime.strptime(end_old, "%Y%m%d%H%M%S")
    add = []
    for i in range(1, extra_slots + 1):
        ts = (t + timedelta(minutes=15 * i)).strftime("%Y%m%d%H%M%S")
        add += [f"100 {'d' * 32} http://data.gdeltproject.org/gdeltv2/{zip_name(ts, ft)}" for ft in ("export", "mentions", "gkg")]
    return ("\n".join(base) + "\n").encode(), ("\n".join(base + add) + "\n").encode()


def test_refresh_appends_only_the_new_bytes(sandbox):
    local, remote = _extended()
    assert len(local) > 4096
    s = _range_server(remote)
    r = masterlist.refresh(url="http://x/list", session=s)
    assert r["status"] == "updated" and r["mode"] == "append" and r["bytes"] == len(remote) - len(local)
    assert config.MASTERLIST.read_bytes() == remote and masterlist.newest_ts() == "20261106123000"
    assert [c[1]["headers"]["Range"] for c in s.calls] == [f"bytes={len(local) - masterlist.OVERLAP}-"]       # one small request, no full download


def test_refresh_append_is_a_noop_when_nothing_is_new(sandbox):
    local, _ = _extended()
    r = masterlist.refresh(url="http://x/list", session=_range_server(local))
    assert r["status"] == "unchanged" and r["mode"] == "append" and config.MASTERLIST.read_bytes() == local


def test_refresh_falls_back_to_a_full_download_when_the_list_was_rewritten(sandbox):
    local, remote = _extended()
    rewritten = remote[:len(local) - 100] + b"X" * 100 + remote[len(local):]       # the overlap window no longer matches the local tail
    s = _range_server(rewritten)
    r = masterlist.refresh(url="http://x/list", session=s)
    assert r["mode"] == "full" and r["status"] == "updated" and config.MASTERLIST.read_bytes() == rewritten
    assert len(s.calls) == 2                                                  # the range probe, then the full GET


def test_refresh_falls_back_when_the_server_ignores_range(sandbox):
    local, remote = _extended()
    s = FakeSession({"http://x/list": Resp(remote)})                         # always 200 with the whole body
    r = masterlist.refresh(url="http://x/list", session=s)
    assert r["mode"] == "full" and config.MASTERLIST.read_bytes() == remote


def test_a_cut_last_line_after_a_crash_is_healed_by_the_next_append(sandbox):
    local, remote = _extended()
    config.MASTERLIST.write_bytes(local[:-30])                              # crash mid-line during an earlier append: file ends inside an entry
    r = masterlist.refresh(url="http://x/list", session=_range_server(remote))
    assert r["mode"] == "append" and config.MASTERLIST.read_bytes() == remote


# ------------------------------------------------------------------------------------------------------------------ not-yet-published slots
def test_a_404_on_a_just_listed_slot_is_pending_not_an_error(sandbox):
    now = datetime.now(timezone.utc)
    fresh = (now - timedelta(minutes=5)).strftime("%Y%m%d%H%M%S")
    old = (now - timedelta(days=3)).strftime("%Y%m%d%H%M%S")
    body = make_zip("gkg", [1])
    e_fresh, e_old = entry(fresh, "gkg", body), entry(old, "gkg", body)
    r = download.download_entries([e_fresh, e_old], session=FakeSession(), log=lambda *_: None)            # every URL is a 404
    assert r["pending"] == 1 and r["error"] == 1 and e_old[5] in r["errors"] and e_fresh[5] not in r["errors"]
    assert not download.csv_path(fresh, "gkg").exists()
