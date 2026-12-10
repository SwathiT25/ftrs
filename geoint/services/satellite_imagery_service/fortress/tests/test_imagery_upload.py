"""Uploaded pictures: a position is used as it is, no position is reported, bad files are refused, a located picture becomes the imagery of a place."""
from __future__ import annotations

from datetime import date, datetime
from pathlib import Path

import numpy as np
import pytest
import rasterio
from affine import Affine
from PIL import Image
from rasterio.crs import CRS

from fortress.modules.imagery.uploads.application import imagery_upload as iu
from geoint.modules.medium_resolution.store import schema

LAT, LON = 40.4014, 99.7894          # Dingxin
SIZE = 200
DEG = 0.0001                         # about 11 m / pixel


def _array(seed: int = 1) -> np.ndarray:
    rng = np.random.default_rng(seed)
    return rng.integers(30, 220, size=(3, SIZE, SIZE), dtype=np.uint8)


def _geotiff(path: Path, crs: str = "EPSG:4326", transform: Affine | None = None, count: int = 3, dtype: str = "uint8") -> Path:
    transform = transform or Affine(DEG, 0, LON - SIZE * DEG / 2, 0, -DEG, LAT + SIZE * DEG / 2)
    data = _array()[:count] if count != 1 else _array()[:1]
    if dtype != "uint8":
        data = (data.astype("float32") * 40.0).astype(dtype)
    with rasterio.open(path, "w", driver="GTiff", width=SIZE, height=SIZE, count=count, dtype=dtype, crs=crs, transform=transform) as dst:
        dst.write(data)
    return path


def _png(path: Path, world: tuple | None = None, suffix: str = ".pgw") -> Path:
    Image.fromarray(np.moveaxis(_array(), 0, -1), "RGB").save(path)
    if world is not None:
        path.with_suffix(suffix).write_text("\n".join(str(v) for v in world) + "\n")
    return path


def _world_4326() -> tuple:
    return (DEG, 0, 0, -DEG, LON - SIZE * DEG / 2 + DEG / 2, LAT + SIZE * DEG / 2 - DEG / 2)       # pixel-centre of the first pixel


def test_a_geotiff_in_degrees_is_located(tmp_path):
    f = _geotiff(tmp_path / "scene.tif")
    g = iu.inspect_image(f, "scene.tif")
    assert g.located and g.source == "geotiff" and g.crs == "EPSG:4326"
    w, s, e, n = g.bounds
    assert abs(w - (LON - SIZE * DEG / 2)) < 1e-9 and abs(n - (LAT + SIZE * DEG / 2)) < 1e-9
    assert 9 < g.gsd_m < 13


def test_a_projected_geotiff_is_located_and_converted_to_degrees(tmp_path):
    from pyproj import Transformer

    x, y = Transformer.from_crs("EPSG:4326", "EPSG:32647", always_xy=True).transform(LON, LAT)         # UTM 47N covers 99.79 E
    f = _geotiff(tmp_path / "utm.tif", "EPSG:32647", Affine(10, 0, x - 1000, 0, -10, y + 1000))
    g = iu.inspect_image(f, "utm.tif")
    assert g.located and g.crs == "EPSG:32647" and 8 < g.gsd_m < 12
    out_png, out_pgw = tmp_path / "o.png", tmp_path / "o.pgw"
    done = iu.convert_to_mosaic(f, None, None, None, g, out_png, out_pgw)
    vals = [float(v) for v in out_pgw.read_text().split()]
    assert vals[1] == 0 and vals[2] == 0 and vals[3] < 0                                           # north up, no rotation
    west, south, east, north = done["bounds"]
    assert abs((west + east) / 2 - LON) < 0.002 and abs((south + north) / 2 - LAT) < 0.002          # still where it was
    assert Image.open(out_png).size == (done["width"], done["height"])


def test_png_with_a_world_file_in_degrees_is_located_and_converted_without_moving_a_pixel(tmp_path):
    png = _png(tmp_path / "a.png", _world_4326())
    g = iu.inspect_image(png, "a.png", world=png.with_suffix(".pgw"))
    assert g.located and g.source == "worldfile" and g.warnings                                    # read as WGS84, with a note
    out_png, out_pgw = tmp_path / "o.png", tmp_path / "o.pgw"
    iu.convert_to_mosaic(png, png.with_suffix(".pgw"), None, None, g, out_png, out_pgw)
    assert np.array_equal(np.asarray(Image.open(out_png).convert("RGB")), np.asarray(Image.open(png).convert("RGB")))     # same pixels
    original, written = [float(v) for v in png.with_suffix(".pgw").read_text().split()], [float(v) for v in out_pgw.read_text().split()]
    assert all(abs(a - b) < 1e-12 for a, b in zip(original, written))                              # same world file


def test_world_file_in_metres_needs_a_crs_unless_a_prj_or_a_choice_says_which(tmp_path):
    from pyproj import Transformer

    x, y = Transformer.from_crs("EPSG:4326", "EPSG:32647", always_xy=True).transform(LON, LAT)
    png = _png(tmp_path / "m.png", (10, 0, 0, -10, x, y))
    g = iu.inspect_image(png, "m.png", world=png.with_suffix(".pgw"))
    assert g.needs_crs and not g.located
    g2 = iu.inspect_image(png, "m.png", world=png.with_suffix(".pgw"), crs_hint="EPSG:32647")
    assert g2.located and g2.crs == "EPSG:32647" and 8 < g2.gsd_m < 12
    prj = tmp_path / "m.prj"
    prj.write_text(CRS.from_epsg(32647).to_wkt())
    assert iu.inspect_image(png, "m.png", world=png.with_suffix(".pgw"), prj=prj).located
    with pytest.raises(iu.UploadError) as err:
        iu.inspect_image(png, "m.png", world=png.with_suffix(".pgw"), crs_hint="EPSG:99999999")
    assert err.value.code == "bad_crs"


def test_a_picture_without_a_position_is_reported_not_refused(tmp_path):
    g = iu.inspect_image(_png(tmp_path / "plain.png"), "plain.png")
    assert not g.located and g.source == "none" and "no position" in g.message
    plain_tif = tmp_path / "plain.tif"
    with rasterio.open(plain_tif, "w", driver="GTiff", width=20, height=20, count=3, dtype="uint8") as dst:
        dst.write(_array()[:, :20, :20])
    assert not iu.inspect_image(plain_tif, "plain.tif").located


def test_bad_files_are_refused_with_a_plain_code(tmp_path, monkeypatch):
    bad = tmp_path / "x.gif"
    bad.write_bytes(b"GIF89a")
    with pytest.raises(iu.UploadError) as err:
        iu.inspect_image(bad, "x.gif")
    assert err.value.code == "bad_type"
    rotated = _png(tmp_path / "r.png", (DEG, 0.00001, 0.00001, -DEG, LON, LAT))
    with pytest.raises(iu.UploadError) as err:
        iu.inspect_image(rotated, "r.png", world=rotated.with_suffix(".pgw"))
    assert err.value.code == "rotated_world_file"
    offworld = _png(tmp_path / "o.png", (DEG, 0, 0, -DEG, 500.0, 200.0))
    assert iu.inspect_image(offworld, "o.png", world=offworld.with_suffix(".pgw")).needs_crs          # could be metres somewhere: the person is asked
    with pytest.raises(iu.UploadError) as err:
        iu.inspect_image(offworld, "o.png", world=offworld.with_suffix(".pgw"), crs_hint="EPSG:4326")  # said to be degrees: off the world map
    assert err.value.code == "bad_position"
    junk = tmp_path / "j.png"
    junk.write_bytes(b"not a picture")
    with pytest.raises(iu.UploadError) as err:
        iu.inspect_image(junk, "j.png")
    assert err.value.code == "unreadable"
    monkeypatch.setenv("FORTRESS_UPLOAD_MAX_MB", "1")
    big = tmp_path / "big.png"
    big.write_bytes(b"0" * (2 * 1024 * 1024))
    with pytest.raises(iu.UploadError) as err:
        iu.inspect_image(big, "big.png")
    assert err.value.code == "too_large"
    monkeypatch.setenv("FORTRESS_UPLOAD_MAX_MEGAPIXELS", "1")
    wide = tmp_path / "wide.png"
    Image.new("RGB", (1500, 1000)).save(wide)
    with pytest.raises(iu.UploadError) as err:
        iu.inspect_image(wide, "wide.png")
    assert err.value.code == "too_many_pixels"


def test_files_are_paired_with_their_world_file_and_prj(tmp_path):
    a, b = _png(tmp_path / "A.png", _world_4326()), _png(tmp_path / "b.jpg", _world_4326(), ".jgw")
    prj = tmp_path / "A.prj"
    prj.write_text("x")
    pics = iu.pair_files([("A.png", a), ("A.pgw", a.with_suffix(".pgw")), ("A.prj", prj), ("b.jpg", b), ("b.jgw", b.with_suffix(".jgw"))])
    by = {p["name"]: p for p in pics}
    assert by["A.png"]["world"] == a.with_suffix(".pgw") and by["A.png"]["prj"] == prj
    assert by["b.jpg"]["world"] == b.with_suffix(".jgw") and by["b.jpg"]["prj"] is None
    with pytest.raises(iu.UploadError):
        iu.pair_files([("notes.txt", tmp_path / "notes.txt")])


def test_date_comes_from_the_file_or_its_name(tmp_path):
    assert iu.guess_date(_png(tmp_path / "x.png"), "scene_2026-11-12_rgb.png") == "2026-11-12"
    assert iu.guess_date(_png(tmp_path / "y.png"), "20261105.png") == "2026-11-05"
    assert iu.guess_date(_png(tmp_path / "z.png"), "nothing.png") is None
    tif = _geotiff(tmp_path / "t.tif")
    with rasterio.open(tif, "r+") as dst:
        dst.update_tags(TIFFTAG_DATETIME="2026:11:09 10:11:12")
    assert iu.guess_date(tif, "t.tif") == "2026-11-09"


def test_dates_are_validated():
    assert iu.validate_date("2026-11-12") == date(2026, 11, 12)
    for bad, code in (("12/11/2026", "bad_date"), ("2999-01-01", "future_date"), ("1999-12-31", "old_date")):
        with pytest.raises(iu.UploadError) as err:
            iu.validate_date(bad)
        assert err.value.code == code


def test_zoom_follows_the_pixel_size():
    assert iu.zoom_for(40.4, 3.5) in (14, 15)
    assert iu.zoom_for(40.4, 0.5) in (17, 18)
    assert 8 <= iu.zoom_for(40.4, 5000) <= 20


# --- storing ---------------------------------------------------------------------------------------------------------------------
class Place:
    def __init__(self, tmp: Path, monkeypatch) -> None:
        self.live = tmp / "live"; self.live.mkdir()
        (self.live / ".geoint_nas_ok").write_text("")
        monkeypatch.setenv("FORTRESS_LIVE_IMAGE_ROOT", str(self.live))
        monkeypatch.setenv("FORTRESS_BORDER_IMAGE_ROOT", str(tmp / "border"))
        monkeypatch.setenv("FORTRESS_REQUIRE_NAS_MARKER", "on")
        self.db = tmp / "ops.duckdb"
        monkeypatch.setenv("FORTRESS_OPS_DB_PATH", str(self.db))
        schema.ensure_schema(self.db)
        now = datetime(2026, 11, 1)
        schema.with_ops_write(lambda c: c.execute("INSERT INTO monitoring_locations (location_id, location_key, location_name, active, timezone, source, created_at, updated_at) "
                                                  "VALUES (94, 'dingxin', 'Dingxin Air Base', TRUE, 'Asia/Shanghai', 'ui', ?, ?)", [now, now]))
        schema.with_ops_write(lambda c: c.execute(
            "INSERT INTO monitoring_location_aois (aoi_id, location_id, version, center_lat, center_lon, radius_m, geometry_type, circle_geojson, square_geojson, aoi_geojson, "
            "square_mode, source, effective_from_utc, active, created_at) VALUES ('aoi94', 94, 1, ?, ?, 600, 'circle', '{}', '{}', '{}', 'bounding', 'ui', ?, TRUE, ?)", [LAT, LON, now, now]))
        self.location = {"location_id": 94, "location_name": "Dingxin Air Base", "center_lat": LAT, "center_lon": LON, "radius_m": 600.0, "aoi_id": "aoi94"}
        self.registered: list[dict] = []
        from geoint.platform import mosaic_catalog

        def fake_register(**kw):
            self.registered.append(kw)
            return -77
        monkeypatch.setattr(mosaic_catalog, "register_live_mosaic", fake_register)

    def rows(self, sql: str):
        return schema.with_ops_read(lambda c: c.execute(sql).fetchall())


@pytest.fixture
def place(tmp_path, monkeypatch):
    return Place(tmp_path, monkeypatch)


def _picture(tmp_path: Path, name: str = "scene_2026-11-12.tif") -> dict:
    f = _geotiff(tmp_path / name)
    return {"name": name, "path": f, "world": None, "prj": None}


def test_a_located_picture_becomes_the_imagery_of_the_place(place, tmp_path):
    pic = _picture(tmp_path)
    georef = iu.inspect_image(pic["path"], pic["name"])
    out = iu.store_upload(location=place.location, acquisition=date(2026, 11, 12), picture=pic, georef=georef, owner="user:ann")
    png = Path(out["mosaic_path"])
    assert png.is_file() and png.with_suffix(".pgw").is_file() and png.name == f"upload_2026-11-12_zoom{out['zoom']}.png"
    import re
    assert not re.match(r"^mosaic_(\d{4}-\d{2}-\d{2})_zoom(\d+)\.png$", png.name)         # the NAS sync's pattern: an upload is never adopted or re-padded by it
    assert png.parent == place.live / f"zoom_{out['zoom']}" / "Dingxin Air Base" / "mosaics"           # the same folder layout the scans use
    assert (png.parent.parent / "uploads" / "2026-11-12" / pic["name"]).is_file()                  # the original is kept
    assert out["cover_percent"] >= 50
    assert place.rows("SELECT provider, status, acquisition_date, mosaic_id, aoi_id FROM monitoring_imagery_runs") == [("upload", "completed", date(2026, 11, 12), -77, "aoi94")]
    assert place.rows("SELECT owner, filename, georef_source, location_id FROM monitoring_uploads") == [("user:ann", pic["name"], "geotiff", 94)]
    assert place.registered[0]["provider"] == "upload" and place.registered[0]["result"]["acquisition_date"] == "2026-11-12"
    # a scan looks imagery up by place, area and exact date: the upload is found
    from fortress.modules.medium_resolution.daily_scan.application import pipeline

    found = schema.with_ops_read(lambda c: pipeline._find_requested_imagery(c, 94, "aoi94", "2026-11-12", exact=True))
    assert found and found["provider"] == "upload" and found["mosaic_id"] == -77


def test_a_date_that_already_has_a_picture_is_not_overwritten(place, tmp_path):
    pic = _picture(tmp_path)
    georef = iu.inspect_image(pic["path"], pic["name"])
    iu.store_upload(location=place.location, acquisition=date(2026, 11, 12), picture=pic, georef=georef, owner="u")
    with pytest.raises(iu.UploadError) as err:
        iu.store_upload(location=place.location, acquisition=date(2026, 11, 12), picture=pic, georef=georef, owner="u")
    assert err.value.code == "date_taken"
    assert len(place.rows("SELECT * FROM monitoring_uploads")) == 1


def test_a_date_that_already_has_a_planet_picture_is_refused_even_at_another_zoom(place, tmp_path):
    schema.with_ops_write(lambda c: c.execute(
        "INSERT INTO monitoring_imagery_runs (imagery_run_id, location_id, aoi_id, provider, requested_date, acquisition_date, status, zoom_level, artifact_root, manifest_path, created_at) "
        "VALUES ('p1', 94, 'aoi94', 'planet', DATE '2026-11-12', DATE '2026-11-12', 'completed', 15, '/x', '', ?)", [datetime(2026, 11, 12)]))
    pic = _picture(tmp_path)
    with pytest.raises(iu.UploadError) as err:
        iu.store_upload(location=place.location, acquisition=date(2026, 11, 12), picture=pic, georef=iu.inspect_image(pic["path"], pic["name"]), owner="u")
    assert err.value.code == "date_taken" and "Planet" in err.value.message


def test_a_picture_that_is_not_over_the_place_or_has_no_position_or_breaks_the_quota_is_refused_and_leaves_nothing(place, tmp_path, monkeypatch):
    far = _geotiff(tmp_path / "far.tif", transform=Affine(DEG, 0, LON + 2.0, 0, -DEG, LAT + 2.0))
    pic = {"name": "far.tif", "path": far, "world": None, "prj": None}
    with pytest.raises(iu.UploadError) as err:
        iu.store_upload(location=place.location, acquisition=date(2026, 11, 12), picture=pic, georef=iu.inspect_image(far, "far.tif"), owner="u")
    assert err.value.code == "not_over_place"
    plain = _png(tmp_path / "plain.png")
    with pytest.raises(iu.UploadError) as err:
        iu.store_upload(location=place.location, acquisition=date(2026, 11, 12), picture={"name": "plain.png", "path": plain, "world": None, "prj": None},
                        georef=iu.inspect_image(plain, "plain.png"), owner="u")
    assert err.value.code == "not_located"
    monkeypatch.setenv("FORTRESS_UPLOAD_QUOTA_MB", "1")
    ok = _picture(tmp_path, "ok.tif")
    schema.with_ops_write(lambda c: c.execute(
        "INSERT INTO monitoring_uploads (upload_id, owner, location_id, imagery_run_id, acquisition_date, filename, size_bytes, mosaic_path, created_at) "
        "VALUES ('old', 'u', 94, 'x', DATE '2026-11-01', 'old.tif', ?, '/x', ?)", [iu.quota_bytes(), datetime(2026, 11, 1)]))     # the owner is already at the limit
    with pytest.raises(iu.UploadError) as err:
        iu.store_upload(location=place.location, acquisition=date(2026, 11, 12), picture=ok, georef=iu.inspect_image(ok["path"], ok["name"]), owner="u")
    assert err.value.code == "quota"
    schema.with_ops_write(lambda c: c.execute("DELETE FROM monitoring_uploads"))
    assert place.rows("SELECT count(*) FROM monitoring_uploads") == [(0,)] and place.rows("SELECT count(*) FROM monitoring_imagery_runs") == [(0,)]
    assert not list(place.live.rglob("*.png"))                                                    # nothing was left on the NAS


def test_the_nas_marker_guard_stops_an_upload_when_the_share_is_not_mounted(place, tmp_path):
    (place.live / ".geoint_nas_ok").unlink()
    pic = _picture(tmp_path)
    with pytest.raises(OSError):
        iu.store_upload(location=place.location, acquisition=date(2026, 11, 12), picture=pic, georef=iu.inspect_image(pic["path"], pic["name"]), owner="u")


def test_delete_removes_files_and_records_but_not_while_a_result_uses_it(place, tmp_path):
    pic = _picture(tmp_path)
    out = iu.store_upload(location=place.location, acquisition=date(2026, 11, 12), picture=pic, georef=iu.inspect_image(pic["path"], pic["name"]), owner="user:ann")
    schema.with_ops_write(lambda c: c.execute(
        "INSERT INTO monitoring_change_runs (change_run_id, location_id, aoi_id, after_imagery_run_id, after_date, status, model) VALUES ('c1', 94, 'aoi94', ?, DATE '2026-11-12', 'completed', 'm')", [out["imagery_run_id"]]))
    with pytest.raises(iu.UploadError) as err:
        iu.delete_upload(out["upload_id"])
    assert err.value.code == "in_use"
    schema.with_ops_write(lambda c: c.execute("DELETE FROM monitoring_change_runs"))
    seen = []
    result = iu.delete_upload(out["upload_id"], owner_check=lambda owner, loc: seen.append((owner, loc)))
    assert seen == [("user:ann", 94)] and result["files_removed"] == 3
    assert not Path(out["mosaic_path"]).exists()
    assert place.rows("SELECT count(*) FROM monitoring_uploads") == [(0,)] and place.rows("SELECT count(*) FROM monitoring_imagery_runs") == [(0,)]
