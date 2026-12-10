"""Fortress_SICD module manifest, catalog helpers and ingestion layout parsing."""
from __future__ import annotations

from datetime import date

import pytest

from fortress.module import build_manifest


def test_manifest_declares_engines_and_ports():
    m = build_manifest()
    assert m.id == "fortress_sicd" and m.api_prefix == "/fortress"
    assert m.engines == ("mosaics", "assistant", "ingestion", "alerts", "trend_analysis", "scans")
    assert m.mosaic_backend is not None and m.access_policy is not None and callable(m.database_path)
    assert set(m.region_resolvers) == {"location", "change_run", "imagery_run", "mosaic", "alert", "cd_output"}


def test_engines_named_by_the_manifest_exist_in_geoint():
    from geoint.platform.engines import ENGINE_NAMES

    assert set(build_manifest().engines) <= set(ENGINE_NAMES)


def test_live_mosaic_ids_are_negative_and_stable():
    from fortress.modules.imagery.mosaics.catalog import stable_live_mosaic_id

    a = stable_live_mosaic_id(7, "2026-01-02", 15)
    assert a < 0 and a == stable_live_mosaic_id(7, "2026-01-02", 15)
    assert a != stable_live_mosaic_id(7, "2026-01-03", 15) and a != stable_live_mosaic_id(8, "2026-01-02", 15)


def test_nas_layout_helpers():
    from fortress.modules.imagery.ingestion.application import scanner

    assert scanner.parse_date_flexible("2024-05-06") == date(2024, 5, 6)
    assert scanner.parse_date_flexible("not a date") is None
    assert scanner.normalize_name("Galwan  Valley_1") == scanner.normalize_name("galwan valley_1")
    assert scanner.unc_path("a", "b").count("\\") >= 2


def test_region_resolvers_fail_closed_on_bad_ids():
    from fortress.platform.regions import region_resolvers

    r = region_resolvers()
    assert r["location"]("12") == 12 and r["location"]("x") is None
    assert r["alert"]("not-a-number") is None


def test_only_administrators_hold_scan_and_catalog_permissions():
    """Daily-scan visibility is admin-only: no operator role may carry a scan/configuration permission."""
    from fortress.platform.policy import FortressAccessPolicy

    sensitive = ("geoint.scan.", "geoint.locations.manage", "geoint.catalog.sync", "geoint.alerts.config", "geoint.alerts.email", "geoint.admin.")
    for role in FortressAccessPolicy().roles():
        if role.role_id in ("customer_admin", "platform_admin"):
            continue
        assert not [p for p in role.permissions if p.startswith(sensitive)], (role.role_id, role.permissions)


def test_ops_location_lookup_reads_the_operations_database(tmp_path, monkeypatch, caplog):
    """Regression: the host seam must forward the explicit database path (it once raised TypeError, logged as a warning)."""
    from geoint.modules.medium_resolution.store import schema
    from fortress.modules.imagery.mosaics import catalog

    db = tmp_path / "ops.duckdb"
    monkeypatch.setenv("FORTRESS_OPS_DB_PATH", str(db))
    monkeypatch.setenv("GEOINT_MASTER_DB_PATH", str(tmp_path / "other.duckdb"))
    schema._SCHEMA_READY.clear()
    schema.ensure_schema(db)
    with caplog.at_level("WARNING"):
        assert catalog._ops_location_lookup() == {}
    assert not [r for r in caplog.records if "operations locations" in r.getMessage()]
