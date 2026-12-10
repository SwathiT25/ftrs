"""SDK contract suite applied to the Fortress_SICD adapters."""
from __future__ import annotations

import duckdb
import pytest

from geoint.sdk.testing import validate_access_policy, validate_mosaic_backend


@pytest.fixture()
def backend(tmp_path, monkeypatch):
    db = tmp_path / "catalog.duckdb"
    monkeypatch.setenv("FORTRESS_CATALOG_DB_PATH", str(db))
    monkeypatch.setenv("GEOINT_MASTER_DB_PATH", str(tmp_path / "other_master.duckdb"))
    monkeypatch.setenv("GEOINT_CATALOG_LOCK_DIR", str(tmp_path / "locks"))
    from fortress.modules.imagery.mosaics.backend import FortressMosaicBackend

    b = FortressMosaicBackend()
    b.ensure_schema()
    con = duckdb.connect(str(db))
    con.execute("INSERT INTO catalog_locations VALUES (1,'Alpha',30.0,78.0,500,'historical',now()),(2,'Bravo',31.0,79.0,500,'live',now())")
    con.execute("""INSERT INTO catalog_mosaics (mosaic_id,location_id,mosaic_no,acquisition_date,zoom_level,mosaic_filename,mosaic_path,
                   provider,source,created_at) VALUES
                   (10,1,1,'2024-01-01',15,'a.png','/x/a.png','nas','historical',now()),
                   (11,1,2,'2024-02-01',15,'b.png','/x/b.png','nas','historical',now()),
                   (-12,2,1,'2024-03-01',15,'c.png','/x/c.png','planet','live',now())""")
    con.execute("""INSERT INTO catalog_changes (change_id,location_id,before_date,after_date,status,changed_area_sq_m,source,created_at)
                   VALUES ('c1',1,'2024-01-01','2024-02-01','completed',123.0,'historical',now())""")
    con.close()
    return b


def test_fortress_mosaic_backend_conforms(backend):
    assert validate_mosaic_backend(backend) == []


def test_fortress_backend_returns_expected_rows(backend):
    assert {r["location_id"] for r in backend.locations("historical")} == {1}
    assert {r["location_id"] for r in backend.locations("live")} == {2}
    assert backend.mosaic_counts("historical") == {1: 2}
    assert backend.mosaic(-12)["provider"] == "planet"
    assert backend.mosaic(999) is None
    assert [c["change_id"] for c in backend.changes("historical", 1)] == ["c1"]


def test_fortress_access_policy_conforms():
    from fortress.platform.policy import FortressAccessPolicy

    known = {
        "geoint.imagery.view", "geoint.changes.view", "geoint.changes.review", "geoint.changes.compare", "geoint.changes.run", "geoint.assistant.use",
        "geoint.alerts.view", "geoint.alerts.ack", "geoint.export", "geoint.gis.workspace",
        "geoint.gis.geoprocess", "geoint.gis.postgis", "geoint.gis.ml_stitching", "geoint.scan.view",
        "geoint.scan.run", "geoint.scan.configure", "geoint.locations.manage", "geoint.locations.create", "geoint.catalog.sync",
        "geoint.alerts.config", "geoint.alerts.email", "geoint.admin.users", "geoint.admin.regions",
        "geoint.admin.audit", "geoint.admin.system",
    }
    assert validate_access_policy(FortressAccessPolicy(), known_permissions=known) == []


def test_a_location_added_in_the_ui_is_visible_before_it_has_imagery(backend):
    backend.register_location(location_id=900, name="New Pass", lat=30.5, lon=79.5, radius_m=3000)
    live = {r["location_id"]: r for r in backend.locations("live")}
    assert 900 in live and live[900]["center_lat"] == 30.5 and live[900]["location_name"] == "New Pass"
    assert 900 not in {r["location_id"] for r in backend.locations("historical")}
    assert backend.mosaic_counts("live").get(900, 0) == 0
    backend.register_location(location_id=900, name="New Pass Renamed", lat=31.0, lon=79.5, radius_m=4000)   # idempotent edit
    assert [r["location_name"] for r in backend.locations("live") if r["location_id"] == 900] == ["New Pass Renamed"]
    backend.unregister_location(900)
    assert 900 not in {r["location_id"] for r in backend.locations("live")}


def test_a_location_with_imagery_cannot_be_unregistered(backend):
    with pytest.raises(ValueError):
        backend.unregister_location(1)          # has historical mosaics


def test_border_blocks_are_removed_from_the_shared_catalog_and_places_stay(backend):
    import duckdb as _d
    from fortress.modules.imagery.mosaics import catalog

    con = _d.connect(str(catalog.live_db_path()))
    con.execute("INSERT INTO catalog_locations VALUES (1000000001,'Border BTN B6 04079-02298',27.3,88.9,3000,'live',now())")
    con.execute("""INSERT INTO catalog_mosaics (mosaic_id,location_id,mosaic_no,acquisition_date,zoom_level,mosaic_filename,mosaic_path,provider,source,created_at)
                   VALUES (-99,1000000001,0,'2026-11-08',15,'m.png','/x/m.png','planet','live',now())""")
    con.execute("INSERT INTO catalog_changes (change_id,location_id,before_date,after_date,status,source,created_at) VALUES ('cb',1000000001,'2026-11-07','2026-11-08','completed','live',now())")
    con.close()
    assert catalog.purge_border_blocks() == {"locations": 1, "mosaics": 1, "changes": 1}
    assert catalog.purge_border_blocks() == {"locations": 0, "mosaics": 0, "changes": 0}                  # idempotent
    assert {r["location_id"] for r in backend.locations("live")} == {2}                                  # the real places are untouched
    assert {r["location_id"] for r in backend.locations("historical")} == {1} and backend.mosaic(-12) is not None
