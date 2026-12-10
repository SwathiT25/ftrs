"""The hand-off contract: markers, revisions, requests, state, counts. No network, no NAS: everything in a temp folder."""
import json
import os
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from nightlight_shared import handoff as h  # noqa: E402


@pytest.fixture(autouse=True)
def _roots(tmp_path, monkeypatch):
    monkeypatch.setenv("DATA_DIR", str(tmp_path / "nas"))
    monkeypatch.delenv("HANDOFF_DIR", raising=False)
    return tmp_path


def _raw(tmp_path, night, kind, sat, n):
    d = tmp_path / "nas" / "raw" / kind / sat / night
    d.mkdir(parents=True, exist_ok=True)
    for i in range(n):
        (d / f"f{i}.nc").write_bytes(b"x")


def test_handoff_dir_defaults_under_data_dir(tmp_path):
    assert h.handoff_dir() == tmp_path / "nas" / "_handoff"


def test_handoff_dir_override(tmp_path, monkeypatch):
    monkeypatch.setenv("HANDOFF_DIR", str(tmp_path / "elsewhere"))
    assert h.handoff_dir() == tmp_path / "elsewhere"


def test_counts_and_classify(tmp_path):
    n = "2026-12-08"
    for kind, a, b in (("dnb", 38, 38), ("geo", 38, 38), ("cloud", 38, 38), ("img", 38, 38), ("mod", 38, 38)):
        _raw(tmp_path, n, kind, "NOAA20", a)
        _raw(tmp_path, n, kind, "NOAA21", b)
    c = h.night_counts(n)
    assert c["dnb"] == 76 and c["cloud"] == 76 and c["fire"] == 0
    assert h.classify(c)["complete"] is True
    _raw(tmp_path, n, "cloud", "NOAA20", 0)
    c["cloud"] = 10
    cls = h.classify(c)
    assert cls["short_cld"] and not cls["complete"] and not cls["short_dnb"]


def test_ready_marker_carries_the_original_cycle_decisions_and_a_new_cycle_id_each_time():
    c = {"dnb": 70, "geo": 70}
    a = h.write_ready("2026-12-08", c, False, skip_heavy=False, had_tifs=True, why_proc="new raw files")
    b = h.write_ready("2026-12-08", c, False, skip_heavy=True, had_tifs=True, why_proc="nothing new")
    assert a["cycle"] != b["cycle"] and h.read_ready("2026-12-08")["skip_heavy"] is True
    assert (a["had_tifs"], a["why_proc"]) == (True, "new raw files")
    assert [r["night"] for r in h.list_ready()] == ["2026-12-08"]


def test_list_ready_is_oldest_first():
    for n in ("2026-12-09", "2026-12-07", "2026-12-08"):
        h.write_ready(n, {}, True, skip_heavy=False, had_tifs=False, why_proc="x")
    assert [r["night"] for r in h.list_ready()] == ["2026-12-07", "2026-12-08", "2026-12-09"]


def test_bad_night_rejected():
    with pytest.raises(ValueError):
        h.write_ready("../../etc", {}, False, skip_heavy=False, had_tifs=False, why_proc="x")
    with pytest.raises(ValueError):
        h.post_request("run", "crawler", night="tomorrow")
    with pytest.raises(ValueError):
        h.post_request("format-disk")


def test_processed_roundtrip_and_status_check():
    h.write_processed("2026-12-08", "partial", "c1", "WARNING: night 2026-12-08 processed, but: x", {"dnb": 70}, True)
    p = h.read_processed("2026-12-08")
    assert p["status"] == "partial" and p["consumed_cycle"] == "c1" and p["processed"] is True and p["last_status"].startswith("WARNING")
    with pytest.raises(ValueError):
        h.write_processed("2026-12-08", "maybe", "c1", "", {}, False)


def test_requests_are_taken_once_per_target_and_parked_when_all_took_them():
    h.post_request("run", "crawler", night="2026-12-08")
    h.post_request("toggle", "all", enabled=False)
    assert [r["action"] for r in h.take_requests("preprocessing")] == ["toggle"]
    assert h.take_requests("preprocessing") == []                      # not seen twice
    got = h.take_requests("crawler")
    assert [r["action"] for r in got] == ["run", "toggle"]
    assert h.take_requests("crawler") == []
    ctl = h.handoff_dir() / "control"
    assert not list(ctl.glob("*.json")) and len(list((ctl / "done").glob("*.json"))) == 2


def test_unreadable_request_is_parked_not_looped(tmp_path):
    ctl = h.handoff_dir() / "control"
    ctl.mkdir(parents=True)
    (ctl / "1-run.json").write_text("{not json", encoding="utf-8")
    assert h.take_requests("crawler") == []
    assert (ctl / "done" / "1-run.json").exists()


def test_state_heartbeat_and_logtail():
    t = h.LogTail("crawler", keep=3)
    for i in range(5):
        t.add(f"line {i}")
    t.push(running=True)
    st = h.read_state("crawler")
    assert st["running"] is True and len(st["recent_logs"]) == 3 and st["recent_logs"][-1].endswith("line 4")
    assert h.heartbeat_age_s(st) < 5
    assert h.heartbeat_age_s({}) is None
    assert len(h.LogTail("crawler").lines) == 3                         # a restarted service keeps its log tail


def test_days_back_is_yesterday_first():
    from datetime import datetime
    d = list(h.days_back(3, datetime(2026, 12, 10, 7, 0, tzinfo=h.IST)))
    assert d == ["2026-12-09", "2026-12-08", "2026-12-07"]


def test_no_leftover_temp_files():
    h.write_ready("2026-12-08", {"dnb": 1}, False, skip_heavy=False, had_tifs=False, why_proc="x")
    assert not [p for p in h.handoff_dir().rglob("*") if p.name.endswith(".tmp")]
