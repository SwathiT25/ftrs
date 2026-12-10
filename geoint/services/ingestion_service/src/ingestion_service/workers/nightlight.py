"""nightlight: find the night-light products on the volume (and, once a source is configured, fetch new ones) and hand each night to the owner (geoint's nightlight engine).

This service is the ONLY writer of the night-light folder and the only one that talks to NASA; the owner reads it read-only. Stages of one run:
   1 fetch_known   ask the owner which (night, satellite, version) it already has                       (one small request; this service has no database)
   2 acquire       OPTIONAL, only with option acquire=true and a configured source: list -> download -> process new granules into the folder
   3 catalog       walk the folder, build one unit per night whose products the owner does not have       (cancel / time limit are checked between nights)
   4 deliver       one unit per night, idempotent by key `nl:<date>:<version>`                           (skipped on a dry run)

Folder layout (what the NightLight pipeline already writes, relative to INGEST_NIGHTLIGHT_ROOT):
   nightly/<yyyy>/<mm>/vnl_<noaa20|noaa21|snpp>_<yyyymmdd>_radiance.tif     the accepted radiance, EPSG:4326, float32, NaN = no data
   pngs_bright/<yyyy-mm-dd>.png     the picture the map shows (Web Mercator over the raster's extent)
   pngs_masks/{cloud,quality}/<yyyy-mm-dd>.png     rejected-pixel overlays (optional)
   qa/qa_<sat>_<yyyymmdd>.json      counts of what was rejected and why; `surviving_clean_pixels` = accepted cells (0 = a night with no accepted light)
   nightly_catalogue.csv            date,satellite,granules,valid_cells,mean_radiance_nW  (optional; fills the mean)
"""
from __future__ import annotations

import csv
import hashlib
import json
import os
import re
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Optional

from ..infrastructure.delivery.base import Deliverer, Sink
from ..infrastructure.nightlight import laads as jpss
from ..infrastructure.nightlight import paths as nl_paths
from ..infrastructure.nightlight import process as jpss_process
from ..platform.errors import NotConfigured
from ..runner.feed import RunContext, Stage
from ..runner.schedule import Schedule, parse_schedule

# Overnight hourly scrape window (21:00 -> 07:00 IST) + every 3 hours daytime catch-up (10:00, 13:00, 16:00, 19:00 IST) for late NASA L1B/CLDMSK publication
DEFAULT_SCRAPE_SCHEDULE = "times:21:00,22:00,23:00,00:00,01:00,02:00,03:00,04:00,05:00,06:00,07:00,10:00,13:00,16:00,19:00@330"

NAME = "nightlight"
OPTIONS = {"dates": {"type": "str_list", "help": "only these nights (YYYY-MM-DD); default: every night the owner does not have"},
           "limit": {"type": "int", "min": 1, "max": 5000, "help": "deliver at most this many nights, newest first"},
           "acquire": {"type": "bool", "help": "also download granules from NASA first (needs INGEST_NIGHTLIGHT_ACQUIRE=on and Earthdata credentials); default: only catalog what is already in the folder"},
           # the download itself (infrastructure/nightlight/laads.py); used only with acquire=true
           "mode": {"type": "str", "choices": ["all_data", "download"], "help": "all_data = every granule touching the area in the IST night window; download = screened and ranked (sun, moon, cloud, view angle), the best per night"},
           "start": {"type": "date", "help": "first night (YYYY-MM-DD) to download"},
           "end": {"type": "date", "help": "last night to download (default: the first night)"},
           "latest": {"type": "bool", "help": "download the latest finished night instead of start / end"},
           "products": {"type": "str_list", "help": "dnb, cld, img, mod, bm_monthly, bm_yearly (default dnb, cld, img, mod)"},
           "satellites": {"type": "str_list", "help": "NOAA20 and / or NOAA21 (default both; SNPP optional if specified)"},
           "aoi": {"type": "str", "help": "area to cover: west,south,east,north in degrees (default: the India box 67.5,5.5,98.5,38.0)"},
           "polygon": {"type": "str", "max_len": 60000, "help": "a drawn / country area as GeoJSON or [[lat, lon], ...] text; its bounding box is searched and its outline used for the overlap"},
           "process": {"type": "bool", "help": "process the downloaded granules into nights (sun, moon, view angle, cloud and fire filters, 15 arc-second grid) before cataloguing; the nights of start / end / latest, or every night on disk when none is given"},
           "pipeline": {"type": "str", "choices": ["primary", "secondary", "auto"], "help": "primary = NASA Bearer token CMR+NRT (default); secondary = Earthdata username/password via earthaccess"},
           "no_fire": {"type": "bool", "help": "screened mode: skip the 375 m active-fire granules"}}

_TIF_RE = re.compile(r"vnl_(noaa20|noaa21|snpp)_(\d{4})(\d{2})(\d{2})_radiance\.tif$", re.I)
_DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")


class NoSource:
    """The default: no way to NASA is switched on, so the feed can only catalogue what is already in the folder (the sentence is shown in Administration)."""
    def login(self) -> None:
        raise NotConfigured("night-light has no download source configured (INGEST_NIGHTLIGHT_ACQUIRE is off or the Earthdata login is not set), so it can only catalog what is already in the folder")

    def search(self, short_name, t0, t1, bbox): self.login()

    def download(self, granules, folder): self.login()


def request_from_options(options: "dict[str, Any]") -> "jpss.Request":
    """What the download is asked to do, from a run's options (validated by the control API already; a wrong value is a plain sentence here too)."""
    def aoi_of(text: Optional[str]) -> "tuple[float, float, float, float]":
        if not text:
            return jpss.DEFAULT_AOI
        try:
            w, s, e, n = (float(x) for x in text.split(","))
        except ValueError as exc:
            raise ValueError("aoi must be four numbers: west,south,east,north") from exc
        if not (-180 <= w <= 360 and -180 <= e <= 360 and -90 <= s < n <= 90):
            raise ValueError("aoi is outside the world (west, east: -180..360; south < north: -90..90)")
        return (w, s, e, n)

    poly = jpss.parse_polygon(json.loads(options["polygon"])) if options.get("polygon") else None
    aoi = aoi_of(options.get("aoi"))
    if poly is not None:
        aoi = tuple(poly.bounds)                                          # the original searches the polygon's bounding box and uses its outline for the overlap
    nights = jpss.parse_nights(options.get("start"), options.get("end"), bool(options.get("latest")))
    return jpss.Request(nights=nights, mode=options.get("mode") or "all_data", dry_run=bool(options.get("dry_run")), with_fire=not options.get("no_fire"),
                        products=[p.strip().lower() for p in options.get("products") or ["dnb", "cld", "img", "mod"]],
                        satellites=[s.strip().upper() for s in options.get("satellites") or ["NOAA20", "NOAA21"]], aoi=aoi, polygon=poly)


def _rel(root: Path, p: Path) -> str:
    return p.relative_to(root).as_posix()


@dataclass
class NightScanner:
    root: str
    errors: list[str] = field(default_factory=list)

    def _root(self) -> Path:
        r = Path(self.root)
        if not self.root or not r.is_dir():
            raise NotConfigured("INGEST_NIGHTLIGHT_ROOT is not set or not mounted: the night-light folder is not available to this container")
        return r

    def _catalogue(self, root: Path) -> "dict[tuple[str, str], dict[str, Any]]":
        out: dict[tuple[str, str], dict[str, Any]] = {}
        f = nl_paths.catalogue_path(root)
        if not f.is_file():
            f = root / "nightly_catalogue.csv"
        if not f.is_file():
            return out
        try:
            with open(f, newline="", encoding="utf-8") as fh:
                for row in csv.DictReader(fh):
                    out[(row["date"], row["satellite"].lower())] = {"granules": int(float(row.get("granules") or 0)), "valid_cells": int(float(row.get("valid_cells") or 0)),
                                                                    "mean": float(row.get("mean_radiance_nW") or 0.0)}
        except (OSError, ValueError, KeyError) as exc:
            self.errors.append(f"{f.name} unreadable: {exc}")
        return out

    def nights(self, only: "Optional[list[str]]" = None) -> "dict[str, list[tuple[str, Path]]]":
        """{date: [(satellite, tif path)]} for every GeoTIFF found (unified ``nights/`` first, plus legacy ``nightly/``), oldest first."""
        root = self._root()
        found: dict[str, dict[str, Path]] = {}
        for tif in sorted((root / "nights").glob("*/*/*_radiance.tif")):
            parsed = nl_paths.parse_tif_name(tif.name)
            if not parsed or not tif.is_file():
                continue
            sat, day = parsed
            if only and day not in only:
                continue
            found.setdefault(day, {})[sat] = tif
        for tif in sorted((root / "nightly").glob("*/*/*.tif")):
            m = _TIF_RE.match(tif.name)
            if not m or not tif.is_file():
                continue
            sat = m.group(1).lower()
            day = f"{m.group(2)}-{m.group(3)}-{m.group(4)}"
            if only and day not in only:
                continue
            found.setdefault(day, {}).setdefault(sat, tif)
        return {day: sorted(sats.items()) for day, sats in sorted(found.items())}

    def build(self, day: str, tifs: "list[tuple[str, Path]]", cat: "dict[tuple[str, str], dict[str, Any]]") -> "Optional[dict[str, Any]]":
        """One unit for one night, or None (reported) when the night cannot be described honestly."""
        root = self._root()
        sats, ident = [], []
        for sat, tif in tifs:
            qa_file = nl_paths.qa_json_path(root, day, sat)
            if not qa_file.is_file():
                qa_file = root / "qa" / f"qa_{sat}_{day.replace('-', '')}.json"
            qa: dict[str, Any] = {}
            if qa_file.is_file():
                try:
                    qa = json.loads(qa_file.read_text(encoding="utf-8"))
                except (OSError, ValueError):
                    self.errors.append(f"{qa_file.name}: unreadable")
            row = cat.get((day, sat), {})
            if "surviving_clean_pixels" in qa:
                valid = int(qa["surviving_clean_pixels"])
            elif "valid_cells" in row:
                valid = int(row["valid_cells"])
            else:
                self.errors.append(f"{day} {sat}: no QA file and no catalogue row, so the number of accepted cells is unknown (not delivered)")
                continue
            st = tif.stat()
            tif_rel = _rel(root, tif)
            ident.append(f"{sat}:{tif_rel}:{st.st_size}:{st.st_mtime_ns}")
            sats.append({"satellite": sat, "tif": tif_rel, "granules": int(qa.get("granules_processed", row.get("granules", 0)) or 0), "valid_cells": valid,
                         "mean_radiance_nw": float(row.get("mean", qa.get("mean_radiance_nw", 0.0))), **({"qa": _rel(root, qa_file)} if qa_file.is_file() else {})})
        if not sats:
            return None
        version = hashlib.sha1("|".join(sorted(ident)).encode()).hexdigest()[:12]
        payload: dict[str, Any] = {"date": day, "version": version, "satellites": sats}
        for key, rel in (("display_png", f"pngs_bright/{day}.png"), ("cloud_png", f"pngs_masks/cloud/{day}.png"), ("quality_png", f"pngs_masks/quality/{day}.png")):
            if (root / rel).is_file():
                payload[key] = rel
        return {"key": f"nl:{day}:{version}", "payload": payload}


@dataclass
class NightLightFeed:
    scanner: NightScanner
    known_source: Any                                  # HttpJson: GET the owner's known nights
    sink: Sink                                         # owner: geoint's nightlight engine, through Fortress
    source: Any = field(default_factory=NoSource)         # PrimaryTokenSource (default) or EarthaccessSource; NoSource until INGEST_NIGHTLIGHT_ACQUIRE is on
    data_dir: Optional[str] = None                         # where the download writes (INGEST_NIGHTLIGHT_DATA); None = only a dry run is possible
    pipeline: str = jpss.DEFAULT_PIPELINE
    attempts: int = 5
    base: float = 2.0
    cap: float = 900.0
    name: str = NAME
    schedule: Schedule = field(default_factory=lambda: parse_schedule(DEFAULT_SCRAPE_SCHEDULE))

    def sinks(self) -> "dict[str, Sink]":
        return {self.name: self.sink}

    def stages(self) -> list[Stage]:
        def fetch_known(ctx: RunContext) -> None:
            ctx.state["known"] = self.known_source.get().get("nights", {})

        def acquire(ctx: RunContext) -> None:
            explicit = bool(ctx.options.get("acquire"))
            scheduled_auto = (not ctx.options) and (not isinstance(self.source, NoSource)) and bool(self.data_dir)
            if not explicit and not scheduled_auto:
                return
            if isinstance(self.source, NoSource):
                self.source.login()                                      # says plainly that NASA is not switched on
            chosen_pipeline = jpss.normalize_pipeline(str(ctx.options.get("pipeline") or self.pipeline or jpss.DEFAULT_PIPELINE))
            active_source = self.source
            if isinstance(self.source, (jpss.PrimaryTokenSource, jpss.EarthaccessSource)) and chosen_pipeline != self.pipeline:
                active_source = jpss.make_source(chosen_pipeline, dict(os.environ))
            if explicit:
                req = request_from_options(ctx.options)                     # a bad option is a plain sentence and ends the run
            else:
                # Hourly overnight / 3h late-NASA catch-up: cover yesterday (finished / late L1B) + tonight (in progress)
                cur = jpss.night_id_of(datetime.now(timezone.utc))
                req = jpss.Request(nights=[cur - timedelta(days=1), cur], mode="all_data", products=["dnb", "cld", "img", "mod"], satellites=["NOAA20", "NOAA21"])
                ctx.state["auto_nights"] = [str(n) for n in req.nights]
            out = jpss.Downloader(active_source, Path(self.data_dir) if self.data_dir else None, say=ctx.progress, check=ctx.check).run(req)
            ctx.state["acquire"] = {"pipeline": chosen_pipeline, "mode": req.mode, "dry_run": req.dry_run, "nights": [str(n) for n in req.nights], "found": out.found, "selected": out.selected,
                                    "downloaded": out.downloaded, "failed": out.failed, "summary": out.summary[-40:]}
            ctx.rows_in = out.found
            ctx.progress(f"download done: {out.found} granules found, {out.downloaded} downloaded, {out.failed} failed", None)
            if out.failed:
                # Never block valid granules or processing because 1 file failed: report partial so process -> deliver still proceed
                ctx.state.setdefault("errors", []).append(f"{out.failed} granule(s) could not be downloaded; next hourly cycle will retry")
                if explicit and out.downloaded == 0 and out.found > 0:
                    raise RuntimeError(f"{out.failed} granule(s) could not be downloaded; the next run fetches them again")

        def process(ctx: RunContext) -> None:
            auto_nights = ctx.state.get("auto_nights")
            if not ctx.options.get("process") and not auto_nights:
                return
            if not self.data_dir:
                raise NotConfigured("no download folder is set up (INGEST_NIGHTLIGHT_DATA), so there is nothing to process")
            wanted = list(auto_nights) if auto_nights else None
            if ctx.options.get("start") or ctx.options.get("latest"):
                wanted = [str(n) for n in jpss.parse_nights(ctx.options.get("start"), ctx.options.get("end"), bool(ctx.options.get("latest")))]
            if ctx.dry_run:
                have = [n for n in jpss_process.nights_available(Path(self.data_dir)) if wanted is None or n[0] in wanted]
                ctx.progress(f"dry run: would process {len(have)} night(s) of granules: {', '.join(f'{s} {n}' for n, s in have[:6])}", None)
                ctx.state["process"] = {"dry_run": True, "pairs": len(have)}
                return
            if self.scanner._root() is None:                                           # (raises NotConfigured with the sentence when the folder is not mounted)
                return
            out = jpss_process.run(Path(self.data_dir), Path(self.scanner.root), wanted, check=ctx.check, say=lambda t: ctx.progress(t, None))
            ctx.state["process"] = out
            ctx.progress(f"processed {out['files']} night file(s): {', '.join(out['nights'][-6:])}", None)
            if out["problems"]:
                ctx.state.setdefault("errors", []).append(f"{len(out['problems'])} granule(s) could not be processed: " + "; ".join(out["problems"][:3]))

        def catalog(ctx: RunContext) -> None:
            prior_errors = list(ctx.state.get("errors") or [])
            self.scanner.errors = []
            only = [d for d in (ctx.options.get("dates") or []) if _DATE_RE.match(str(d))]
            cat = self.scanner._catalogue(self.scanner._root())
            units: list[dict[str, Any]] = []
            for day, tifs in reversed(list(self.scanner.nights(only or None).items())):          # newest first, so `limit` keeps the latest nights
                ctx.check()
                u = self.scanner.build(day, tifs, cat)
                if u is None:
                    continue
                have = ctx.state["known"].get(day, {})
                if all(have.get(p["satellite"]) == u["payload"]["version"] for p in u["payload"]["satellites"]):
                    continue                                                                    # the owner already has exactly this
                units.append(u)
                if ctx.options.get("limit") and len(units) >= int(ctx.options["limit"]):
                    break
            ctx.state.update(units=list(reversed(units)), errors=[*prior_errors, *self.scanner.errors])                # delivered oldest first: history before today
            ctx.rows_in = len(units)

        def deliver(ctx: RunContext) -> None:
            if ctx.dry_run:
                return
            delivered, _skipped, dead = Deliverer(self.name, ctx.ledger, self.sink, ctx.run_id, self.attempts, self.base, self.cap).deliver(ctx.state["units"], batch_size=10)
            ctx.rows_out = delivered
            if dead:
                raise RuntimeError(f"{dead} night(s) could not be delivered (dead letters)")

        def report(ctx: RunContext) -> None:
            errs = ctx.state.get("errors") or []
            if errs:
                raise RuntimeError(f"{len(errs)} problem(s) reading the night-light folder: " + "; ".join(errs[:5]))
        return [Stage("fetch_known", fetch_known), Stage("acquire", acquire), Stage("process", process, required=False), Stage("catalog", catalog), Stage("deliver", deliver), Stage("report", report, required=False)]
