"""Planet problems in plain words: each answer maps to one stable code, retrying is stopped when it cannot help."""
from __future__ import annotations

from datetime import date
from pathlib import Path

import pytest
import requests
from shapely.geometry import box

from geoint.modules.imagery.infrastructure import planet_adapter as pa
from geoint.modules.medium_resolution.store import schema


@pytest.mark.parametrize("status,text,code,retryable", [
    (401, "", "planet_auth", False),
    (403, "forbidden", "planet_auth", False),
    (403, "You have exceeded your quota", "planet_quota", False),
    (402, "", "planet_quota", False),
    (429, "", "planet_rate_limited", True),
    (400, "bad geometry", "planet_bad_request", False),
    (422, "", "planet_bad_request", False),
    (500, "", "planet_unavailable", True),
    (503, "", "planet_unavailable", True),
    (418, "", "planet_unavailable", True),
])
def test_every_planet_answer_has_a_code_and_a_plain_message(status, text, code, retryable):
    err = pa.planet_error_for(status, text)
    assert (err.code, err.retryable, err.status) == (code, retryable, status)
    assert isinstance(err, RuntimeError) and len(err.message) > 20 and str(err) == err.message


class _Resp:
    def __init__(self, status, payload=None, text=""):
        self.status_code, self._payload, self.text = status, payload or {}, text

    def json(self):
        return self._payload


class _Session:
    def __init__(self, answer):
        self.answer = answer

    def post(self, *a, **k):
        if isinstance(self.answer, Exception):
            raise self.answer
        return self.answer

    def get(self, *a, **k):
        return self.answer


def _search(monkeypatch, answer):
    monkeypatch.setattr(pa, "_metadata_session", lambda *a, **k: _Session(answer))
    return pa._search_day("key", box(0, 0, 1, 1), date(2026, 11, 12))


def test_a_search_answer_becomes_a_planet_error(monkeypatch):
    with pytest.raises(pa.PlanetError) as err:
        _search(monkeypatch, _Resp(401))
    assert err.value.code == "planet_auth"
    with pytest.raises(pa.PlanetError) as err:
        _search(monkeypatch, _Resp(429))
    assert err.value.code == "planet_rate_limited" and err.value.retryable
    with pytest.raises(pa.PlanetError) as err:
        _search(monkeypatch, requests.exceptions.ConnectTimeout("slow"))
    assert err.value.code == "planet_unavailable" and err.value.retryable
    with pytest.raises(pa.PlanetError) as err:
        _search(monkeypatch, requests.exceptions.RetryError("too many 429 error responses"))
    assert err.value.code == "planet_rate_limited"
    with pytest.raises(pa.PlanetError) as err:
        _search(monkeypatch, requests.exceptions.RetryError("too many 503 error responses"))
    assert err.value.code == "planet_unavailable"
    assert _search(monkeypatch, _Resp(200, {"features": [{"id": "x"}], "_links": {}})) == [{"id": "x"}]       # a good answer is unchanged


def test_tiles_refused_for_one_reason_are_reported_as_that_reason(monkeypatch, tmp_path):
    scene = pa.Scene("S1", box(99.7, 40.3, 99.9, 40.5), 1.0, "2026-11-12T00:00:00Z")
    monkeypatch.setattr(pa, "_search_day", lambda *a, **k: [{"id": "S1"}])
    monkeypatch.setattr(pa, "_scenes", lambda items: [scene])
    monkeypatch.setattr(pa, "_build_tile_plan", lambda tiles, zoom, scenes, cov, log, cloud: ([{"x": x, "y": y, "z": zoom, "scene_id": "S1", "cloud_percent": 1.0} for x, y in tiles], []))
    for status, code in ((401, "planet_auth"), (429, "planet_rate_limited")):
        monkeypatch.setattr(pa, "_request_scene_tile", lambda key, entry, path, session, check=None, status=status: (False, status, f"HTTP {status}"))
        with pytest.raises(pa.PlanetError) as err:
            pa.download_scene(api_key="k", requested_date=date(2026, 11, 12), latitude=40.4, longitude=99.8, radius_m=600, zoom=15, output_root=tmp_path,
                              location_key="x", imagery_run_id="r", location_name="X")
        assert err.value.code == code and "tiles failed" in err.value.message
    monkeypatch.setattr(pa, "_request_scene_tile", lambda key, entry, path, session, check=None: (False, 500, "HTTP 500"))      # a mixed or generic failure keeps the old message
    with pytest.raises(RuntimeError) as err:
        pa.download_scene(api_key="k", requested_date=date(2026, 11, 12), latitude=40.4, longitude=99.8, radius_m=600, zoom=15, output_root=tmp_path,
                          location_key="x", imagery_run_id="r", location_name="X")
    assert not isinstance(err.value, pa.PlanetError) and "incomplete" in str(err.value)


def test_the_error_code_is_stored_and_a_bad_key_is_not_retried(tmp_path, monkeypatch):
    from fortress.modules.medium_resolution.daily_scan.application import pipeline

    monkeypatch.setenv("FORTRESS_OPS_DB_PATH", str(tmp_path / "ops.duckdb"))
    schema.ensure_schema(tmp_path / "ops.duckdb")
    now = __import__("datetime").datetime(2026, 11, 12)
    schema.with_ops_write(lambda c: c.execute(
        "INSERT INTO monitoring_imagery_runs (imagery_run_id, location_id, aoi_id, requested_date, status, zoom_level, artifact_root, manifest_path, created_at) "
        "VALUES ('i1', 1, 'a', DATE '2026-11-12', 'searching', 15, '', '', ?)", [now]))
    pipeline._mark_imagery_failed("i1", pa.planet_error_for(401))
    row = schema.with_ops_read(lambda c: c.execute("SELECT status, error_code FROM monitoring_imagery_runs WHERE imagery_run_id = 'i1'").fetchone())
    assert row == ("failed", "planet_auth")
    source = (Path(pipeline.__file__)).read_text()
    assert source.count("NOT IN ('planet_auth', 'planet_quota', 'planet_bad_request')") == 4        # every retry rule skips what retrying cannot fix
