"""The satellite basemap's internet-facing half: the block helpers, the pipeline config, the feed's
stages with a fake STAC index, and the real STAC cache against a fake Planetary Computer.

No network and no NASA: the STAC client is replaced by a small fake that records what it was asked.
"""
from __future__ import annotations

import json
from pathlib import Path

import pytest

from ingestion_service.infrastructure.sentinel import helpers
from ingestion_service.runner.feed import run_feed
from ingestion_service.runner.ledger import Ledger
from ingestion_service.workers import sentinel_basemap as sb

CONFIG = {
    "year_windows": [["2026", "2026-01-01/2026-11-25"], ["2025", "2025-01-01/2025-12-31"]],
    "cloud_thresholds": [{"cloud_lt": 2, "max_per_orbit": 2}, {"cloud_lt": 5, "max_per_orbit": 3}],
    "cache": {"stac_ttl_hours": 168},
}
FEATURE = {
    "id": "S2A_TEST", "geometry": {"type": "Polygon", "coordinates": [[[77, 12], [78, 12], [78, 13], [77, 13], [77, 12]]]},
    "bbox": [77, 12, 78, 13], "collection": "sentinel-2-l2a",
    "properties": {"datetime": "2026-01-01T00:00:00Z", "eo:cloud_cover": 1.0, "s2:nodata_pixel_percentage": 0.0,
                   "s2:mgrs_tile": "44Q", "sat:relative_orbit": 1, "proj:epsg": 32644},
    "assets": {"SCL": {"href": "https://example.invalid/SCL.tif?st=token", "type": "image/tiff", "roles": ["data"]},
               "B04": {"href": "https://example.invalid/B04.tif?st=token", "type": "image/tiff", "roles": ["data"]}},
}


def read_config(tmp_path: Path) -> Path:
    p = tmp_path / "sentinel_config.json"
    p.write_text(json.dumps(CONFIG), encoding="utf-8")
    return p


def country(tmp_path: Path, slug="testland", blocks=((8, 1, 2), (8, 3, 4))) -> Path:
    cdir = tmp_path / "countries"
    cdir.mkdir(exist_ok=True)
    (cdir / f"{slug}_aoi.geojson").write_text(json.dumps({"type": "FeatureCollection", "features": []}), encoding="utf-8")
    (cdir / f"{slug}_blocks.json").write_text(json.dumps([{"z": z, "x": x, "y": y} for z, x, y in blocks]), encoding="utf-8")
    return cdir


def done_block(blocks_dir: Path, z, x, y) -> None:
    blocks_dir.mkdir(parents=True, exist_ok=True)
    (blocks_dir / f"block_{z}_{x}_{y}.mbtiles").write_bytes(b"x" * 5000)
    (blocks_dir / f"block_{z}_{x}_{y}.mbtiles.done_v2").write_text("done")


def feed(tmp_path: Path, index_factory=None, cdir=None, blocks_dir=None) -> sb.SentinelBasemapFeed:
    return sb.SentinelBasemapFeed(
        config_path=str(read_config(tmp_path)),
        countries_dir=cdir or country(tmp_path),
        cache_dir=tmp_path / "cache",
        blocks_dir=blocks_dir or tmp_path / "blocks",
        index_factory=index_factory,
    )


# ---------------------------------------------------------------- helpers
def test_a_block_is_done_only_with_its_mbtiles_and_marker(tmp_path):
    b = {"z": 8, "x": 1, "y": 2}
    assert helpers.block_id_of(b) == "8_1_2"
    assert helpers.block_is_done(tmp_path, b) is False
    (tmp_path / "block_8_1_2.mbtiles").write_bytes(b"x" * 5000)
    assert helpers.block_is_done(tmp_path, b) is False          # no marker yet
    (tmp_path / "block_8_1_2.mbtiles.done_v2").write_text("done")
    assert helpers.block_is_done(tmp_path, b) is True
    (tmp_path / "block_8_1_2.mbtiles").write_bytes(b"x")          # empty shell: not done
    assert helpers.block_is_done(tmp_path, b) is False


def test_a_zoom_zero_tile_is_the_whole_mercator_world():
    assert helpers.tile_bounds_3857(0, 0, 0) == (-helpers.ORIGIN_SHIFT, -helpers.ORIGIN_SHIFT, helpers.ORIGIN_SHIFT, helpers.ORIGIN_SHIFT)


def test_countries_come_from_an_aoi_plus_a_block_list(tmp_path):
    cdir = country(tmp_path)
    (cdir / "half_aoi.geojson").write_text("{}", encoding="utf-8")     # no block list: not a country
    assert helpers.discover_countries(cdir) == ["testland"]
    aoi, blocks = helpers.load_country_config(cdir, "testland")
    assert aoi["type"] == "FeatureCollection" and len(blocks) == 2


# ---------------------------------------------------------------- config
def test_the_newest_year_window_and_the_cloud_limit(tmp_path):
    cfg = sb.read_pipeline_config(read_config(tmp_path))
    assert sb.first_year_window(cfg) == ("2026", "2026-01-01/2026-11-25")
    assert sb.max_cloud_cover(cfg) == 5.0


# ---------------------------------------------------------------- the feed
class FakeIndex:
    made: "list[FakeIndex]" = []

    def __init__(self, slug, cache_dir, ttl):
        self.slug, self.calls, self.stac_api_calls, self.stac_cache_hits = slug, [], 0, 0
        FakeIndex.made.append(self)

    def ensure_block_loaded(self, bid, year, date_range, bounds, max_cloud_cover=5.0):
        self.calls.append((bid, year, date_range, bounds, max_cloud_cover))
        self.stac_api_calls += 1


@pytest.fixture(autouse=True)
def fresh():
    FakeIndex.made.clear()
    yield
    FakeIndex.made.clear()


def test_only_pending_blocks_are_crawled_and_a_done_block_is_skipped(tmp_path):
    bdir = tmp_path / "blocks"
    done_block(bdir, 8, 1, 2)
    r = run_feed(feed(tmp_path, FakeIndex, blocks_dir=bdir), Ledger(":memory:"))
    assert r.status == "ok" and r.rows_in == 1 and r.rows_out == 1
    [idx] = FakeIndex.made
    [(bid, year, date_range, _bounds, cloud)] = idx.calls
    assert (bid, year, date_range, cloud) == ("8_3_4", "2026", "2026-01-01/2026-11-25", 5.0)


def test_a_dry_run_calls_nobody_but_still_reports_the_work(tmp_path):
    r = run_feed(feed(tmp_path, FakeIndex), Ledger(":memory:"), options={"dry_run": True})
    assert r.status == "ok" and r.rows_in == 2 and r.rows_out == 0
    assert FakeIndex.made == []


def test_an_unknown_country_is_a_clear_failure(tmp_path):
    r = run_feed(feed(tmp_path, FakeIndex), Ledger(":memory:"), options={"country": "nope"})
    assert r.status == "failed" and "unknown country" in json.dumps(r.stages)


def test_one_failing_block_leaves_the_run_partial_not_lost(tmp_path):
    class HalfBad(FakeIndex):
        def ensure_block_loaded(self, bid, *a, **kw):
            super().ensure_block_loaded(bid, *a, **kw)
            if bid == "8_3_4":
                raise RuntimeError("STAC 503")

    r = run_feed(feed(tmp_path, HalfBad), Ledger(":memory:"))
    assert r.status == "partial" and r.rows_out == 2
    assert "STAC 503" in json.dumps(r.stages)


# ---------------------------------------------------------------- the STAC cache
def test_a_block_is_queried_once_then_read_from_the_cache(tmp_path, monkeypatch):
    from ingestion_service.infrastructure.sentinel import stac_index as si

    calls = []

    class FakeSearch:
        def pages_as_dicts(self):
            yield {"features": [FEATURE]}

    class FakeCatalog:
        def search(self, **kw):
            calls.append(kw)
            return FakeSearch()

    monkeypatch.setattr(si.Client, "open", staticmethod(lambda url: FakeCatalog()))
    idx = si.CountrySTACIndex("testland", tmp_path, ttl_hours=168, stac_url="https://stac.invalid")
    bounds = (77.0, 12.0, 78.0, 13.0)

    idx.ensure_block_loaded("8_1_2", "2026", "2026-01-01/2026-11-25", bounds, max_cloud_cover=5.0)
    assert len(calls) == 1 and idx.stac_api_calls == 1
    assert calls[0]["bbox"] == list(bounds) and calls[0]["query"] == {"eo:cloud_cover": {"lt": 5.0}}

    idx.ensure_block_loaded("8_1_2", "2026", "2026-01-01/2026-11-25", bounds, max_cloud_cover=5.0)
    assert len(calls) == 1                                # the ttl is still fresh: no second search
    assert idx.stac_cache_hits == 1

    con = __import__("sqlite3").connect(idx.db_path)
    [(item_json,)] = con.execute("SELECT item_json FROM stac_block_items").fetchall()
    con.close()
    item = json.loads(item_json)
    assert item["id"] == "S2A_TEST" and item["assets"]["SCL"]["href"] == "https://example.invalid/SCL.tif"   # token stripped
