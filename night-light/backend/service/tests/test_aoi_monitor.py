"""User-drawn AOIs: the checks on a drawn area, the draft -> monitor step and its names. The registry is a temporary file; no build process is started."""
from __future__ import annotations

import json

import pytest

from jpss_live import aoi_monitor as m

BOX = [[39.78, 98.10], [39.78, 98.21], [39.86, 98.21], [39.86, 98.10]]


@pytest.fixture()
def reg(tmp_path, monkeypatch):
    monkeypatch.setattr(m, "FILE", tmp_path / "aoi_monitors.json")
    monkeypatch.setattr(m, "PROG", tmp_path / "aoi_build")
    monkeypatch.setattr(m, "WEB", tmp_path / "web")
    monkeypatch.setattr(m, "WORK", tmp_path / "work")
    started = []
    monkeypatch.setattr(m, "start_build", lambda aid, stage="all": started.append((aid, stage)) or {"state": "queued"})
    return started


def test_a_drawn_box_gets_its_bounds_centre_and_area():
    g = m.geometry(BOX)
    assert g["bounds"] == [39.78, 98.1, 39.86, 98.21] and g["center"] == [39.82, 98.155] and 75 < g["area_km2"] < 95


def test_closing_point_is_dropped_and_points_are_rounded():
    g = m.geometry(BOX + [BOX[0]])
    assert len(g["polygon"]) == 4


@pytest.mark.parametrize("pts, word", [
    ([[39.0, 98.0], [39.1, 98.1]], "3 corners"),
    ([[10, 10], [10, 10.1], [10.1, 10]], "coverage"),                                  # outside the downloaded area
    ([[39, 97], [39, 100], [41, 100], [41, 97]], "too large"),                          # ~ 256 x 223 km
    ([[39.0, 98.0], [39.0001, 98.0001], [39.0002, 98.0]], "too small"),
    ([["a", 1], [2, 3], [4, 5]], "bad point"),
])
def test_bad_areas_say_why(pts, word):
    with pytest.raises(m.AoiError, match=word):
        m.geometry(pts)


def test_the_same_drawing_is_the_same_draft(reg):
    a, b = m.create_draft(BOX), m.create_draft(BOX)
    assert a["id"] == b["id"] and a["monitor"] is False and a["name"] == "" and len(m._read()["aois"]) == 1


def test_a_draft_becomes_a_monitor_with_a_unique_name_and_is_rebuilt_with_alerts(reg):
    e = m.create_draft(BOX)
    out = m.promote(e["id"], "  Harbour   north ")
    assert out["name"] == "Harbour north" and m.get(e["id"])["monitor"] is True
    assert reg == [(e["id"], "all")]                                                    # no heat file yet: the whole build runs, now with alerts
    assert [x["name"] for x in m.monitors()] == ["Harbour north"]
    other = m.create_draft([[39.9, 98.1], [39.9, 98.2], [39.95, 98.2], [39.95, 98.1]])
    with pytest.raises(m.AoiError, match="already used"):
        m.promote(other["id"], "harbour NORTH")                                         # names are unique, case-insensitive
    with pytest.raises(m.AoiError, match="already used"):
        m.promote(other["id"], "Yuquan")                                                 # ... also against the 20 monitored sites


@pytest.mark.parametrize("name", ["", " ", "x" * 41, "bad/name", "<b>", "../x"])
def test_names_are_checked(reg, name):
    e = m.create_draft(BOX)
    with pytest.raises(m.AoiError):
        m.promote(e["id"], name)


def test_only_a_monitor_is_listed_and_delete_removes_its_traces(reg, tmp_path):
    e = m.create_draft(BOX)
    assert m.monitors() == []                                                           # a draft is not a monitor
    m.promote(e["id"], "Site A")
    heat = tmp_path / "web" / "heat"
    heat.mkdir(parents=True)
    (heat / f"{e['id']}_aoi.json").write_text("{}")
    (heat / "regions.json").write_text(json.dumps(["Yuquan", e["id"]]))
    feed = tmp_path / "web" / "region_alerts.json"
    feed.write_text(json.dumps({"alerts": [{"region": "Site A"}, {"region": "Yuquan"}], "region_events": [], "peak_table": [{"region": "Site A"}], "observed_nights": {"Site A": 3, "Yuquan": 5}}))
    m.delete(e["id"])
    assert m.get(e["id"]) is None and not (heat / f"{e['id']}_aoi.json").exists()
    assert json.loads((heat / "regions.json").read_text()) == ["Yuquan"]
    f = json.loads(feed.read_text())
    assert f["alerts"] == [{"region": "Yuquan"}] and f["peak_table"] == [] and f["observed_nights"] == {"Yuquan": 5}


def test_ids_are_validated_before_they_touch_a_path(reg):
    for bad in ("../etc", "aoi-ZZZZZZZZ", "aoi-1234567", "x"):
        with pytest.raises(m.AoiError):
            m.status(bad)
        with pytest.raises(m.AoiError):
            m.delete(bad)
