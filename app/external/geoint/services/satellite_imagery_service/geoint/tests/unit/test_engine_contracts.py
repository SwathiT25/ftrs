"""Contracts of the new engines (flight detection, night light, OSM status): behaviour at the boundary, no model or network needed."""
from datetime import date

import pytest

from geoint.modules.medium_resolution.flight_detection.application import run_flight_detection
from geoint.modules.medium_resolution.flight_detection.domain import Detection, DetectorNotConfigured, Picture
from geoint.modules.medium_resolution.flight_detection.infrastructure import NoDetector
from geoint.modules.nightlight.domain import BadNight, parse_night
from geoint.modules.osm.domain import BadStatus, parse_status

AREA = {"type": "Polygon", "coordinates": [[[0, 0], [0, 1], [1, 1], [1, 0], [0, 0]]]}
DAY = date(2026, 11, 20)


class Imagery:
    def __init__(self, pics): self.pics = pics
    def pictures(self, area, day): return self.pics


class Fake:
    name, version = "fake", "1"
    def detect(self, pic):
        if pic.picture_id == "bad":
            raise OSError("unreadable")
        return [Detection(pic.picture_id, 0.5, 0.5, 0.9), Detection(pic.picture_id, 0.6, 0.6, 0.2)]


def test_detections_are_filtered_sorted_and_carry_the_model():
    r = run_flight_detection(AREA, DAY, Imagery([Picture("p1", "/x", DAY)]), Fake(), min_confidence=0.5)
    assert r.count == 1 and r.detections[0].confidence == 0.9 and (r.model, r.model_version) == ("fake", "1") and r.pictures == ["p1"]


def test_no_picture_is_a_gap_not_an_empty_success_and_one_bad_picture_does_not_hide_the_rest():
    none = run_flight_detection(AREA, DAY, Imagery([]), Fake())
    assert none.count == 0 and none.gaps == ["no picture for 2026-11-20"]
    mixed = run_flight_detection(AREA, DAY, Imagery([Picture("bad", "/x", DAY), Picture("ok", "/y", DAY)]), Fake())
    assert mixed.count == 1 and mixed.detections[0].picture_id == "ok" and "picture bad failed" in mixed.gaps[0]


def test_without_a_model_it_refuses_instead_of_pretending_there_are_no_aircraft():
    with pytest.raises(DetectorNotConfigured):
        run_flight_detection(AREA, DAY, Imagery([Picture("p1", "/x", DAY)]), NoDetector())


def test_nightlight_night_unit_is_validated_by_the_owner():
    ok = {"key": "nl:2026-11-20:ab12", "payload": {"date": "2026-11-20", "version": "ab12", "satellites": [{"satellite": "noaa21", "tif": "nightly/2026/11/vnl_noaa21_20261120_radiance.tif", "valid_cells": 5}],
                                                  "display_png": "pngs_bright/2026-11-20.png"}}
    n = parse_night(ok)
    assert (n.day, n.version, n.products[0].satellite, n.display_png) == (DAY, "ab12", "noaa21", "pngs_bright/2026-11-20.png")
    bad_tif = {**ok, "payload": {**ok["payload"], "satellites": [{"satellite": "noaa21", "tif": "../etc/passwd.tif"}]}}
    for bad in ({}, {**ok, "key": "nl:other"}, bad_tif, {**ok, "payload": {**ok["payload"], "date": "nope"}}):
        with pytest.raises(BadNight):
            parse_night(bad)


def test_osm_status_unit_is_validated_by_the_owner():
    assert parse_status({"key": "osm-status:5", "payload": {"run_id": 5, "changes": 12}}).changes == 12
    for bad in ({}, {"key": "osm-status:6", "payload": {"run_id": 5, "changes": 1}}, {"key": "osm-status:5", "payload": {"run_id": 5, "changes": -1}}):
        with pytest.raises(BadStatus):
            parse_status(bad)
