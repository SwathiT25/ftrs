"""Dry-run Planet acquisition for several regions; every provider call is stubbed."""
from __future__ import annotations

import shutil
from datetime import date

import pytest
from PIL import Image
from shapely.geometry import Polygon, mapping

from geoint.modules.imagery.infrastructure import planet_adapter as planet


def test_cancelled_tile_request_closes_response_and_does_not_publish_a_partial_png(tmp_path):
    class FakeResponse:
        status_code = 200
        headers = {"Content-Type": "image/png"}
        closed = False

        def iter_content(self, chunk_size):
            yield b"first-chunk"
            yield b"second-chunk"

        def close(self):
            self.closed = True

    class FakeSession:
        def __init__(self):
            self.response = FakeResponse()

        def get(self, *_args, **_kwargs):
            return self.response

    session = FakeSession()
    checks = {"n": 0}

    def stop_after_first_chunk():
        checks["n"] += 1
        if checks["n"] >= 3:  # request start, first body chunk, then second body chunk
            raise RuntimeError("cancel requested")

    output = tmp_path / "tile.png"
    with pytest.raises(RuntimeError, match="cancel requested"):
        planet._request_scene_tile("test", {"scene_id": "s", "z": 1, "x": 1, "y": 1}, output, session, stop_after_first_chunk)
    assert session.response.closed
    assert not output.exists()


def test_three_regions_three_dates_download_pipeline_is_dry_and_cleans_up(tmp_path, monkeypatch):
    # This is only a ceiling on this test run, not a product or downloader limit.
    test_tile_budget = 500

    world = Polygon([(-180, -85), (180, -85), (180, 85), (-180, 85), (-180, -85)])
    regions = [
        ("Amo Chu", 27.4, 89.6),
        ("Paro Valley", 27.5, 89.3),
        ("Haa Valley", 27.2, 89.4),
    ]
    days = [date(2026, 10, day) for day in (16, 17, 18)]
    requested: list[tuple[str, date]] = []
    downloaded: list[tuple[str, date]] = []
    active_download: tuple[str, date] | None = None

    def search(_api_key, _aoi, requested_day):
        return [{"id": f"fixture-{requested_day}", "geometry": mapping(world), "properties": {
            "cloud_cover": 0.05, "acquired": f"{requested_day.isoformat()}T10:00:00Z",
        }}]

    def tile_request(_api_key, entry, output, _session):
        assert active_download is not None
        downloaded.append(active_download)
        Image.new("RGB", (planet.TILE_SIZE, planet.TILE_SIZE), (20, 80, 120)).save(output, format="PNG")
        return True, 200, ""

    def mosaic(_tile_files, _tiles, output_dir, _zoom, date_label):
        output = output_dir / f"mosaic_{date_label}.png"
        Image.new("RGB", (1, 1), (20, 80, 120)).save(output, format="PNG")
        world_file = output.with_suffix(".pgw")
        world_file.write_text("1\n0\n0\n-1\n0\n0\n")
        return output, world_file, None, (0.0, 0.0, 1.0, 1.0)

    monkeypatch.setattr(planet, "_search_day", search)
    monkeypatch.setattr(planet, "_request_scene_tile", tile_request)
    monkeypatch.setattr(planet, "_build_mosaic", mosaic)

    root = tmp_path / "dry-run-imagery"
    total_tiles = 0
    try:
        for name, latitude, longitude in regions:
            for requested_day in days:
                active_download = (name, requested_day)
                result = planet.download_scene(
                    api_key="test-only", requested_date=requested_day, latitude=latitude, longitude=longitude,
                    radius_m=500, zoom=15, output_root=root, location_key=name.lower().replace(" ", "-"),
                    location_name=name, imagery_run_id=f"{name}-{requested_day}", tile_workers=2,
                )
                requested.append((name, requested_day))
                total_tiles += result["tile_count"]
                assert result["status"] == "completed"
                assert result["completed_tile_count"] == result["tile_count"]
                assert result["failed_tile_count"] == 0
                assert result["preview_path"] and result["pgw_path"]
                assert total_tiles <= test_tile_budget

        assert len(requested) == 9
        assert len(downloaded) == total_tiles
        assert len(set(requested)) == 9
        assert (root / "zoom_15" / "Amo Chu" / days[0].isoformat()).is_dir()
        assert (root / "zoom_15" / "Paro Valley" / "mosaics" / f"mosaic_{days[-1].isoformat()}.png").is_file()
    finally:
        # Dry-run artifacts are disposable and must not survive this test.
        shutil.rmtree(root, ignore_errors=True)

    assert not root.exists()
