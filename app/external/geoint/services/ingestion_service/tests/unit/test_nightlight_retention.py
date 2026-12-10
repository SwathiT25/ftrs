"""Tests for 90-day (3-month) manual storage retention in ingestion_service.infrastructure.nightlight.retention."""
from __future__ import annotations

from datetime import date, timedelta
from pathlib import Path

import pytest

from ingestion_service.infrastructure.nightlight import retention as R


def _make_raw(data: Path, day: str, sat: str = "SNPP", size: int = 1024) -> Path:
    p = data / "raw" / "dnb" / sat / day / f"VNP02DNB.{day}.nc"
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_bytes(b"r" * size)
    return p


def _make_proc(root: Path, day: str, sat: str = "snpp", size: int = 256) -> Path:
    y, m, d = day.split("-")
    p = root / "nightly" / y / m / f"vnl_{sat}_{y}{m}{d}_radiance.tif"
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_bytes(b"t" * size)
    return p


def test_scan_classifies_pending_over_90_days_and_never_auto_deletes(tmp_path):
    data, root = tmp_path / "data", tmp_path / "root"
    today = date(2026, 11, 25)
    old_day = (today - timedelta(days=100)).isoformat()
    recent_day = (today - timedelta(days=10)).isoformat()
    old_raw = _make_raw(data, old_day, "SNPP", 2000)
    _make_proc(root, old_day, "snpp", 500)
    _make_raw(data, recent_day, "NOAA21", 1000)

    out = R.scan(str(data), str(root), retention_days=90, today=today)
    assert out["configured"] is True
    assert out["metrics"]["pending"] == 1 and out["metrics"]["kept"] == 0
    assert out["metrics"]["raw_bytes"] == 3000 and out["metrics"]["processed_bytes"] == 500
    by_day = {r["date"]: r for r in out["dates"]}
    assert by_day[old_day]["status"] == "pending" and by_day[old_day]["age_days"] == 100
    assert by_day[recent_day]["status"] == "active" and by_day[recent_day]["age_days"] == 10
    assert old_raw.is_file()


def test_keep_and_delete_single_date_preserves_processed_outputs(tmp_path):
    data, root = tmp_path / "data", tmp_path / "root"
    today = date(2026, 11, 25)
    old_day = (today - timedelta(days=95)).isoformat()
    old_raw = _make_raw(data, old_day, "NOAA20", 1500)
    proc = _make_proc(root, old_day, "noaa20", 300)

    kept = R.decide(str(data), old_day, "keep", actor="ops", root_dir=str(root), today=today)
    assert kept["metrics"]["kept"] == 1 and kept["metrics"]["pending"] == 0
    assert kept["dates"][0]["status"] == "kept" and kept["dates"][0]["decision_by"] == "ops"
    assert old_raw.is_file()

    deleted = R.decide(str(data), old_day, "delete", actor="ops", root_dir=str(root), today=today)
    assert deleted["freed_now_bytes"] == 1500 and deleted["deleted_now_files"] == 1
    assert deleted["metrics"]["freed_bytes"] == 1500 and deleted["metrics"]["raw_bytes"] == 0
    assert not old_raw.exists() and proc.is_file()


def test_bulk_actions_only_touch_pending_dates_and_validate_inputs(tmp_path):
    data = tmp_path / "data"
    today = date(2026, 11, 25)
    p1 = (today - timedelta(days=120)).isoformat()
    p2 = (today - timedelta(days=95)).isoformat()
    k1 = (today - timedelta(days=110)).isoformat()
    young = (today - timedelta(days=5)).isoformat()
    _make_raw(data, p1, size=400)
    _make_raw(data, p2, size=600)
    k1_file = _make_raw(data, k1, size=800)
    y_file = _make_raw(data, young, size=500)

    R.decide(str(data), k1, "keep", today=today)
    res = R.decide_all(str(data), "delete", today=today)
    assert set(res["affected_dates"]) == {p1, p2}
    assert res["freed_now_bytes"] == 1000 and res["metrics"]["pending"] == 0
    assert k1_file.is_file() and y_file.is_file()

    with pytest.raises(ValueError):
        R.decide(str(data), "../etc/passwd", "delete")
    with pytest.raises(ValueError):
        R.decide(str(data), young, "purge")


def test_unified_layout_deletes_only_passes_subfolder_and_keeps_geotiff(tmp_path):
    day = "2026-07-01"
    today = date(2026, 11, 25)
    ndir = tmp_path / "nights" / "2026" / day
    pdir = ndir / "passes" / f"pass_01_{day}_1954IST_noaa21"
    pdir.mkdir(parents=True, exist_ok=True)
    (pdir / f"noaa21_{day}_1954IST_dnb.nc").write_bytes(b"n" * 4000)
    tif = ndir / f"noaa21_{day}_radiance.tif"
    tif.write_bytes(b"t" * 512)
    qa = ndir / f"noaa21_{day}_qa.json"
    qa.write_text("{}")

    out = R.scan(str(tmp_path), str(tmp_path), retention_days=90, today=today)
    assert out["metrics"]["pending"] == 1 and out["dates"][0]["raw_bytes"] == 4000 and out["dates"][0]["processed_bytes"] == 512
    res = R.decide(str(tmp_path), day, "delete", root_dir=str(tmp_path), today=today)
    assert res["freed_now_bytes"] == 4000 and not (ndir / "passes").exists()
    assert tif.is_file() and qa.is_file()
