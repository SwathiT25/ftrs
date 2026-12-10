"""sentinel: the internet-facing half of the Sentinel-2 satellite basemap.

The basemap is a country-wide mosaic of Sentinel-2 scenes. Building it runs one machine in the
source project; in Fortress the work splits in two:

  * here (the collector, the only part allowed on the internet): ask Planetary Computer's STAC
    API which scenes cover each pending block, and cache that answer in the shared folder;
  * on the app side (no internet needed): read the cached scenes, composite, tone-map and write
    the MBTiles.

Stages of one run:
   1 load_config   read the pipeline config, the countries to crawl and the cloud/ttl limits
   2 crawl         one STAC search per pending block (a block whose .mbtiles.done_v2 exists is skipped)
   3 report        close the run; a country that failed is reported (the run ends `partial`)

A dry run (option `dry_run`) lists what would be crawled and calls nobody. The STAC cache is a
SQLite file under the cache folder (shared with the processor), so a re-run is cheap: a year/block
already inside its ttl is read from disk, not from the network.
"""
from __future__ import annotations

import json
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Optional

from ..infrastructure.sentinel import helpers
from ..runner.feed import RunContext, Stage
from ..runner.schedule import Manual, Schedule

NAME = "sentinel"
STAGE_START = {"load_config": 0, "crawl": 2, "report": 98}

OPTIONS = {
    "country": {"type": "str", "help": "crawl only this country slug (default: every country that has an AOI and a block list)"},
}

# The feed's own default; the deployment overrides it through INGEST_SENTINEL_STAC_URL.
STAC_URL = "https://planetarycomputer.microsoft.com/api/stac/v1"


def read_pipeline_config(path: str | Path) -> "dict[str, Any]":
    p = Path(path)
    text = p.read_text(encoding="utf-8")
    if p.suffix.lower() in (".yaml", ".yml"):
        import yaml                                  # only deployments using YAML need it
        return yaml.safe_load(text) or {}
    return json.loads(text)


def first_year_window(cfg: "dict[str, Any]") -> "tuple[str, str]":
    """The newest (year label, STAC datetime range) - the source pipeline searches one window per block."""
    windows = cfg.get("year_windows") or []
    if not windows:
        raise ValueError("the sentinel config has no year_windows")
    label, date_range = windows[0]
    return str(label), str(date_range)


def max_cloud_cover(cfg: "dict[str, Any]") -> float:
    return max((float(t.get("cloud_lt", 5.0)) for t in cfg.get("cloud_thresholds") or []), default=5.0)


@dataclass
class SentinelBasemapFeed:
    config_path: str
    countries_dir: Path
    cache_dir: Path
    blocks_dir: Path
    stac_url: str = STAC_URL
    max_cloud: Optional[float] = None                  # override for the config's own limit
    index_factory: Optional[Callable[..., Any]] = None  # tests pass a fake; None builds the real STAC index
    name: str = NAME
    stage_start: "dict[str, float]" = field(default_factory=lambda: dict(STAGE_START))
    schedule: Schedule = field(default_factory=Manual)  # only when triggered
    time_limit_s: int = 6 * 3600

    def _index(self, slug: str, ttl_hours: float):
        if self.index_factory is not None:
            return self.index_factory(slug, self.cache_dir, ttl_hours)
        from ..infrastructure.sentinel.stac_index import CountrySTACIndex
        return CountrySTACIndex(slug, self.cache_dir, ttl_hours=ttl_hours, stac_url=self.stac_url)

    def stages(self) -> "list[Stage]":
        def load_config(ctx: RunContext) -> None:
            cfg = read_pipeline_config(self.config_path)
            year_label, date_range = first_year_window(cfg)
            cloud = self.max_cloud if self.max_cloud is not None else max_cloud_cover(cfg)
            ttl = float((cfg.get("cache") or {}).get("stac_ttl_hours", 168))
            countries = helpers.discover_countries(self.countries_dir)
            only = (ctx.options.get("country") or "").strip()
            if only:
                if only not in countries:
                    raise ValueError(f"unknown country {only!r}: no {only}_aoi.geojson + {only}_blocks.json in {self.countries_dir}")
                countries = [only]
            ctx.state.update(cfg=cfg, year_label=year_label, date_range=date_range,
                             cloud=cloud, ttl=ttl, countries=countries, failures=[])
            if not countries:
                ctx.idle = True                      # no country configured: not a successful crawl
                ctx.progress("no countries to crawl")

        def crawl(ctx: RunContext) -> None:
            st = ctx.state
            total = 0
            for slug in st["countries"]:
                _, blocks = helpers.load_country_config(self.countries_dir, slug)
                pending = [b for b in blocks if not helpers.block_is_done(self.blocks_dir, b)]
                total += len(pending)
            ctx.rows_in = total
            if not total:
                ctx.progress("every block is already done")
                return
            if ctx.dry_run:
                ctx.progress(f"dry run: {total:,} pending blocks would be crawled")
                return
            done = 0
            idx = None
            for slug in st["countries"]:
                _, blocks = helpers.load_country_config(self.countries_dir, slug)
                pending = [b for b in blocks if not helpers.block_is_done(self.blocks_dir, b)]
                if not pending:
                    continue
                idx = self._index(slug, st["ttl"])
                for blk in pending:
                    ctx.check()                      # cancelled / out of time between blocks
                    bid = helpers.block_id_of(blk)
                    min_x, min_y, max_x, max_y = helpers.tile_bounds_3857(blk["z"], blk["x"], blk["y"])
                    try:
                        idx.ensure_block_loaded(bid, st["year_label"], st["date_range"],
                                               (min_x, min_y, max_x, max_y), max_cloud_cover=st["cloud"])
                    except Exception as exc:  # noqa: BLE001 - one block never loses the others
                        st["failures"].append(f"{slug}/{bid}: {type(exc).__name__}: {exc}")
                    done += 1
                    ctx.rows_out = done
                    ctx.progress(f"{slug}: block {bid} ({done:,} of {total:,})", 2 + 96 * done / total)
            if idx is not None:
                st["stac_api_calls"] = getattr(idx, "stac_api_calls", 0)
                st["stac_cache_hits"] = getattr(idx, "stac_cache_hits", 0)

        def report(ctx: RunContext) -> None:
            st = ctx.state
            ctx.progress(f"crawled {ctx.rows_out:,} of {ctx.rows_in:,} pending blocks"
                         f" ({st.get('stac_api_calls', 0)} STAC calls, {st.get('stac_cache_hits', 0)} cache hits)")
            self.stage_health(st["failures"])     # optional stage: failures make the run `partial`, never hide it

        return [Stage("load_config", load_config), Stage("crawl", crawl), Stage("report", report, required=False)]

    def stage_health(self, failures: "list[str]") -> None:
        if failures:
            raise RuntimeError("; ".join(failures)[:500])
