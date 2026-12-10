"""Pass discovery and the pass registry (Phase 2): group granules by pass folder, mark completeness, write the JSON."""
from __future__ import annotations

import json

from ingestion_service.infrastructure.nightlight import process


def _touch(path):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(b"x")


def test_discover_passes_groups_and_marks_completeness(tmp_path):
    night = "2026-01-05"
    passes = tmp_path / "nights" / "2026" / night / "passes"
    p1 = passes / f"pass_01_{night}_2342IST_noaa21"
    p2 = passes / f"pass_02_{night}_0124IST_noaa21"
    for kind in ("dnb", "geo", "cloud"):
        _touch(p1 / f"noaa21_{night}_2342IST_{kind}.nc")
    _touch(p2 / f"noaa21_{night}_0124IST_dnb.nc")
    _touch(p2 / f"noaa21_{night}_0124IST_geo.nc")
    found = {x["pass_id"]: x for x in process.discover_passes(tmp_path, "noaa21", night)}
    assert found[p1.name]["status"] == "complete"
    assert found[p1.name]["granules"] == 1 and found[p1.name]["time_ist"] == "23:42"
    assert found[p2.name]["status"] == "incomplete"
    assert found[p2.name]["missing_cloud"] == 1


def test_write_pass_registry(tmp_path):
    night = "2026-01-06"
    passes = tmp_path / "data" / "nights" / "2026" / night / "passes"
    p1 = passes / f"pass_01_{night}_2342IST_noaa20"
    for kind in ("dnb", "geo", "cloud"):
        _touch(p1 / f"noaa20_{night}_2342IST_{kind}.nc")
    out = tmp_path / "root"
    data = process.write_pass_registry(out, night, tmp_path / "data")
    assert data["summary"]["passes"] == 1 and data["summary"]["complete"] == 1
    saved = json.loads((out / "nights" / "2026" / night / "pass_registry.json").read_text())
    assert saved["satellites"]["noaa20"][0]["pass_id"] == p1.name
    assert saved["satellites"]["noaa20"][0]["satellite"] == "noaa20"


def test_night_status_rules():
    from datetime import date

    assert process.night_status({"passes": 0, "incomplete": 0}, "2026-01-05", date(2026, 1, 10))[0] == "provisional"
    assert process.night_status({"passes": 6, "incomplete": 2}, "2026-01-05", date(2026, 1, 10))[0] == "provisional"
    assert process.night_status({"passes": 6, "incomplete": 0}, "2026-01-05", date(2026, 1, 6))[0] == "complete"
    assert process.night_status({"passes": 6, "incomplete": 0}, "2026-01-05", date(2026, 1, 10))[0] == "final"


def test_registry_records_status(tmp_path):
    night = "2026-01-06"
    passes = tmp_path / "data" / "nights" / "2026" / night / "passes"
    p1 = passes / f"pass_01_{night}_2342IST_noaa20"
    for kind in ("dnb", "geo", "cloud"):
        _touch(p1 / f"noaa20_{night}_2342IST_{kind}.nc")
    data = process.write_pass_registry(tmp_path / "root", night, tmp_path / "data")
    assert data["status"] in ("provisional", "complete", "final")
    assert data["status_reason"]
