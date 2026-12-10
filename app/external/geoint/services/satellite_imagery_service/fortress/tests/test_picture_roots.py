"""The GeoInt picture folders: the NAS marker guard, the atomic tile save, locations/regions folders and the path migration."""
from __future__ import annotations

import io
import json
import stat
import os

import pytest
from PIL import Image

from geoint.modules.imagery.infrastructure import planet_adapter, roots
from fortress.modules.imagery.maintenance.application import restructure


@pytest.fixture()
def tree(tmp_path, monkeypatch):
    live, border = tmp_path / "locations", tmp_path / "regions"
    live.mkdir(); border.mkdir()
    monkeypatch.setenv("FORTRESS_LIVE_IMAGE_ROOT", str(live))
    monkeypatch.setenv("FORTRESS_BORDER_IMAGE_ROOT", str(border))
    monkeypatch.delenv("FORTRESS_REQUIRE_NAS_MARKER", raising=False)
    return live, border


def test_marker_guard_blocks_an_unmounted_share_for_both_roots(tree, monkeypatch):
    live, border = tree
    monkeypatch.setenv("FORTRESS_REQUIRE_NAS_MARKER", "on")
    for location_id in (7, 1_000_000_001):
        with pytest.raises(OSError):
            roots.download_root(location_id)
    (live / roots.NAS_MARKER).write_text("ok"); (border / roots.NAS_MARKER).write_text("ok")
    assert roots.download_root(7) == live.resolve()
    assert roots.download_root(1_000_000_001, "arunachal-pradesh_chn") == border.resolve() / "arunachal-pradesh_chn"


def test_a_place_goes_to_locations_and_a_border_block_to_its_region(tree):
    live, border = tree
    assert roots.download_root(7) == live.resolve()
    assert roots.download_root(1_000_000_005, "sikkim_btn") == border.resolve() / "sikkim_btn"
    assert roots.download_root(1_000_000_005) == border.resolve() / "unassigned"
    assert roots.within_allowed(border / "sikkim_btn" / "zoom_15" / "x") and roots.within_allowed(live / "zoom_15" / "x")
    assert not roots.within_allowed(live.parent / "elsewhere")


def test_a_missing_or_read_only_share_is_an_error_never_a_silent_other_disk(tree, tmp_path):
    live, _ = tree
    live.chmod(stat.S_IRUSR | stat.S_IXUSR)
    try:
        if os.geteuid() != 0:
            with pytest.raises(OSError):
                roots.download_root(7)
    finally:
        live.chmod(stat.S_IRWXU)
    live.rmdir()
    with pytest.raises(OSError):
        roots.download_root(7)


def test_region_folder_names():
    assert roots.region_folder({"states": ["ARUNACHAL PRADESH:CHN"]}, "Any name", "cf874e10-0000") == "arunachal-pradesh_chn"
    assert roots.region_folder(json.dumps({"states": ["SIKKIM:BTN"]})) == "sikkim_btn"
    assert roots.region_folder({"states": ["SIKKIM:BTN", "ARUNACHAL PRADESH:CHN"]}) == "arunachal-pradesh_chn+sikkim_btn"
    assert roots.region_folder({}, "Two clicked points", "ABCDEF12-1") == "two-clicked-points_abcdef12"
    assert roots.region_folder(None, None, None) == roots.UNASSIGNED_GROUP


def test_region_of_path(tree):
    _, border = tree
    assert roots.region_of_path(border / "sikkim_btn" / "zoom_15" / "x" / "d") == "sikkim_btn"
    assert roots.region_of_path(border / "x.png") is None


def test_tile_save_is_atomic_and_leaves_no_temp_files(tmp_path):
    buf = io.BytesIO(); Image.new("RGB", (8, 8), (10, 20, 30)).save(buf, format="PNG")
    out = tmp_path / "t.png"
    planet_adapter._save_rgb_png(buf.getvalue(), out)
    assert out.is_file() and sorted(p.name for p in tmp_path.iterdir()) == ["t.png"]
    with pytest.raises(Exception):
        planet_adapter._save_rgb_png(b"not a png", tmp_path / "bad.png")
    assert not (tmp_path / "bad.png").exists() and sorted(p.name for p in tmp_path.iterdir()) == ["t.png"]


# ------------------------------------------------------------------------------------------------ database paths
def _layout_db():
    import duckdb

    c = duckdb.connect(":memory:")
    c.execute("CREATE TABLE monitoring_imagery_runs (artifact_root VARCHAR, location_id BIGINT)")
    c.execute("CREATE TABLE monitoring_imagery_tiles (file_path VARCHAR)")
    c.execute("CREATE TABLE catalog_mosaics (mosaic_path VARCHAR, preview_path VARCHAR, worldfile_path VARCHAR, cog_path VARCHAR)")
    c.execute("CREATE TABLE fortress_operations (operation_id VARCHAR, name VARCHAR, params_json VARCHAR, created_at TIMESTAMP)")
    return c


def test_path_migration_points_old_layouts_at_locations_and_regions_once(tree):
    live, border = tree
    c = _layout_db()
    b, l = str(border), str(live)
    c.execute("INSERT INTO fortress_operations VALUES ('cf874e10-aaaa', 'Arunachal-China border 17+17 tiles', ?, now())", [json.dumps({"states": ["ARUNACHAL PRADESH:CHN"]})])
    c.execute("INSERT INTO monitoring_imagery_runs VALUES (?, 1000000001), (?, 5), (?, 6)", [
        b + "/borders/arunachal-china-border-17-17-tiles_cf874e10/zoom_15/Border CHN B6 1/2026-11-08", b + "/places/zoom_15/Kaju La/2026-11-11", l + "/zoom_15/Kept/2026-09-01"])
    c.execute("INSERT INTO monitoring_imagery_tiles VALUES (?), (?)", [b + "/borders/arunachal-china-border-17-17-tiles_cf874e10/zoom_15/Border CHN B6 1/2026-11-08/a.png", b + "/places/zoom_15/Kaju La/2026-11-11/a.png"])
    c.execute("INSERT INTO catalog_mosaics VALUES (?, ?, ?, NULL)", [b + "/places/zoom_15/Kaju La/mosaics/m.png"] * 3)
    c.execute("INSERT INTO catalog_mosaics VALUES ('/mnt/geoint-mosaics/other/m.png', NULL, NULL, NULL)")
    assert restructure.migrate(c, dry_run=True)["prefixes"] == 2 and c.execute("SELECT count(*) FROM monitoring_imagery_runs WHERE artifact_root LIKE '%/places/%'").fetchone()[0] == 1
    assert restructure.migrate(c)["prefixes"] == 2
    assert sorted(x[0] for x in c.execute("SELECT artifact_root FROM monitoring_imagery_runs").fetchall()) == sorted([
        b + "/arunachal-pradesh_chn/zoom_15/Border CHN B6 1/2026-11-08", l + "/zoom_15/Kaju La/2026-11-11", l + "/zoom_15/Kept/2026-09-01"])
    assert c.execute("SELECT mosaic_path FROM catalog_mosaics WHERE mosaic_path LIKE '%Kaju%'").fetchone()[0] == l + "/zoom_15/Kaju La/mosaics/m.png"
    assert c.execute("SELECT count(*) FROM catalog_mosaics WHERE mosaic_path = '/mnt/geoint-mosaics/other/m.png'").fetchone()[0] == 1
    assert c.execute("SELECT file_path FROM monitoring_imagery_tiles WHERE file_path LIKE '%B6 1%'").fetchone()[0] == b + "/arunachal-pradesh_chn/zoom_15/Border CHN B6 1/2026-11-08/a.png"
    assert restructure.migrate(c)["prefixes"] == 0                                     # nothing old left: a second start changes nothing
