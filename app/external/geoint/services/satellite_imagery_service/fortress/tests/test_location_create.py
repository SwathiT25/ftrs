"""Adding a monitored location: name + coordinates, visible to the catalog at once, no duplicates, nothing half-added on failure."""
from __future__ import annotations

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from geoint import sdk
from geoint.modules.medium_resolution.store import schema
from fortress.api.routes import router
from geoint.sdk import ModuleManifest


class Backend:
    def __init__(self):
        self.rows = {1: "Alpha", 2: "Bravo"}
        self.registered = []
        self.fail = False

    def locations(self, source):
        return [{"location_id": i, "location_name": n} for i, n in self.rows.items()] if source == "historical" else []

    def unregister_location(self, location_id):
        self.rows.pop(location_id, None)

    def register_location(self, **kw):
        if self.fail:
            raise RuntimeError("catalog down")
        self.registered.append(kw)
        self.rows[kw["location_id"]] = kw["name"]


@pytest.fixture()
def api(tmp_path, monkeypatch):
    db = tmp_path / "ops.duckdb"
    monkeypatch.setenv("FORTRESS_OPS_DB_PATH", str(db))
    monkeypatch.setenv("GEOINT_MASTER_DB_PATH", str(tmp_path / "master.duckdb"))
    schema._SCHEMA_READY.clear()
    schema.ensure_schema(db)
    backend = Backend()
    rt = sdk.CustomerRuntime(manifest=ModuleManifest(id="t", display_name="T", version="1", requires_sdk=">=1.0,<2", mosaic_backend=backend))
    sdk.set_current(rt)
    app = FastAPI()
    app.include_router(router)
    yield TestClient(app), backend
    sdk.reset()


def test_add_a_location_with_defaults(api):
    c, backend = api
    r = c.post("/fortress/locations", json={"location_name": "  New   Pass ", "center_lat": 34.5, "center_lon": 78.25})
    assert r.status_code == 201, r.text
    b = r.json()
    assert b["location_id"] == 3 and b["location_name"] == "New Pass" and b["radius_m"] == 3000 and b["active"] is True and b["source"] == "ui"
    assert backend.registered == [{"location_id": 3, "name": "New Pass", "lat": 34.5, "lon": 78.25, "radius_m": 3000.0}]
    assert any(l["location_name"] == "New Pass" for l in c.get("/fortress/locations").json())


def test_ids_keep_counting_up(api):
    c, _ = api
    ids = [c.post("/fortress/locations", json={"location_name": f"Site {i}", "center_lat": 30 + i, "center_lon": 80}).json()["location_id"] for i in range(3)]
    assert ids == [3, 4, 5]


@pytest.mark.parametrize("name", ["alpha", "ALPHA", " Al-pha ", "bravo"])
def test_duplicate_names_are_refused(api, name):
    c, _ = api
    assert c.post("/fortress/locations", json={"location_name": name, "center_lat": 30, "center_lon": 80}).status_code == 409


@pytest.mark.parametrize("body", [
    {"location_name": "X", "center_lat": 30, "center_lon": 80},                      # too short
    {"location_name": "Okay", "center_lat": 91, "center_lon": 80},
    {"location_name": "Okay", "center_lat": 30, "center_lon": 181},
    {"location_name": "Okay", "center_lat": 30, "center_lon": 80, "radius_m": 0},
    {"location_name": "Okay", "center_lat": 30, "center_lon": 80, "radius_m": 1_000_000},
    {"location_name": "Okay", "center_lat": 30, "center_lon": 80, "timezone": "Mars/Base"},
])
def test_bad_input_is_rejected(api, body):
    c, _ = api
    assert c.post("/fortress/locations", json=body).status_code in (400, 422)


def test_a_catalog_failure_leaves_nothing_behind(api):
    c, backend = api
    backend.fail = True
    assert c.post("/fortress/locations", json={"location_name": "Ghost", "center_lat": 30, "center_lon": 80}).status_code == 502
    assert not any(l["location_name"] == "Ghost" for l in c.get("/fortress/locations", params={"active_only": False}).json())
    backend.fail = False
    assert c.post("/fortress/locations", json={"location_name": "Ghost", "center_lat": 30, "center_lon": 80}).status_code == 201


def test_rename_and_move_follow_into_the_catalog(api):
    c, backend = api
    lid = c.post("/fortress/locations", json={"location_name": "Old Name", "center_lat": 30, "center_lon": 80}).json()["location_id"]
    backend.registered.clear()
    assert c.put(f"/fortress/locations/{lid}", json={"location_name": "New Name"}).status_code == 200
    assert backend.registered[-1]["name"] == "New Name"
    assert c.post(f"/fortress/locations/{lid}/aoi", json={"center_lat": 31, "center_lon": 81, "radius_m": 5000}).status_code == 200
    assert backend.registered[-1]["lat"] == 31 and backend.registered[-1]["radius_m"] == 5000


def test_a_mistaken_location_can_be_removed_but_the_original_ones_cannot(api):
    c, backend = api
    lid = c.post("/fortress/locations", json={"location_name": "Oops", "center_lat": 30, "center_lon": 80}).json()["location_id"]
    assert c.delete(f"/fortress/locations/{lid}").status_code == 204
    assert lid not in backend.rows and not any(l["location_name"] == "Oops" for l in c.get("/fortress/locations", params={"active_only": False}).json())
    # a location that did not come from the UI (the imported ones) is protected
    from geoint.modules.medium_resolution.store.schema import with_ops_write

    with_ops_write(lambda conn: conn.execute("INSERT INTO monitoring_locations (location_id, location_key, location_name, active, source, created_at, updated_at) VALUES (1, 'alpha', 'Alpha', true, 'core', now(), now())"))
    assert c.delete("/fortress/locations/1").status_code == 409
    assert c.delete("/fortress/locations/999").status_code == 404
