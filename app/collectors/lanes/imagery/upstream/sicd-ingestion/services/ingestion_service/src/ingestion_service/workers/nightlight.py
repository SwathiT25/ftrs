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
from ..infrastructure.nightlight import auto_state
from ..infrastructure.nightlight import laads as jpss
from ..infrastructure.nightlight import paths as nl_paths
from ..infrastructure.nightlight import process as jpss_process
from ..platform.errors import NotConfigured
from ..runner.feed import RunContext, Stage
from ..runner.schedule import Schedule, parse_schedule

# NASA is checked every hour, on the hour (IST): a night is acted on once it is due (see night_due), so most checks only look
DEFAULT_SCRAPE_SCHEDULE = "times:" + ",".join(f"{h:02d}:00" for h in range(24)) + "@330"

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
           "aoi": {"type": "str", "help": "area to cover: west,south,east,north in degrees (default: the Asia domain 25,-15,180,75)"},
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


# ---- the night-light database of NightLight_Live (data/nightlight.duckdb, table `nightlight_nights`): the owner's registry, read and written directly instead of through the owner's HTTP endpoints ----
_NIGHT_COLS = "night_date, satellite, version, tif_path, granules, valid_cells, mean_radiance, west, south, east, north, display_png, cloud_png, quality_png, qa_path, registered_at"


def _duckdb_connect(path: str, read_only: bool = False, tries: int = 6):
    """One short connection (the file is shared with the NightLight UI; it is closed straight after use). A lock held by the other process is retried for a few seconds."""
    import time
    try:
        import duckdb
    except ImportError as exc:
        raise NotConfigured("the duckdb package is not installed, so nightlight.duckdb cannot be used") from exc
    last: "Optional[Exception]" = None
    for i in range(tries):
        try:
            return duckdb.connect(path, read_only=read_only)
        except Exception as exc:                                       # duckdb.IOException: the file is locked by another process
            last = exc
            time.sleep(1.5 * (i + 1))
    raise OSError(f"nightlight.duckdb is busy or unreadable: {last}")


class DuckDbKnownNights:
    """What the database already registers: {"nights": {date: {satellite: version}}} (Live's `known_versions`)."""
    def __init__(self, path: str):
        self.path = path

    def get(self) -> "dict[str, Any]":
        if not Path(self.path).is_file():
            return {"nights": {}}
        c = _duckdb_connect(self.path, read_only=True)
        try:
            rows = c.execute("SELECT night_date, satellite, version FROM nightlight_nights").fetchall()
        finally:
            c.close()
        out: "dict[str, dict[str, str]]" = {}
        for d, sat, ver in rows:
            out.setdefault(d.isoformat(), {})[sat] = ver
        return {"nights": out}


class DuckDbNightSink:
    """Registers a delivered night in `nightlight_nights` the way Live's `upsert_night` does: replace the row of the same night and satellite. Idempotent by (date, satellite)."""
    def __init__(self, path: str, root: str):
        self.path, self.root = path, root

    def _bounds(self, tif_rel: str) -> "tuple[Any, Any, Any, Any]":
        try:
            import rasterio
            with rasterio.open(Path(self.root) / tif_rel) as src:
                b = src.bounds
                return (b.left, b.bottom, b.right, b.top)
        except Exception:
            return (None, None, None, None)

    def send(self, units: "list[dict[str, Any]]") -> None:
        if not Path(self.path).is_file():
            raise NotConfigured(f"nightlight.duckdb not found at {self.path}")
        c = _duckdb_connect(self.path)
        try:
            for u in units:
                pl = u["payload"]
                day = datetime.strptime(pl["date"], "%Y-%m-%d").date()
                for p in pl["satellites"]:
                    c.execute("DELETE FROM nightlight_nights WHERE night_date = ? AND satellite = ?", [day, p["satellite"]])
                    ab = lambda rel: (Path(self.root) / rel).as_posix() if rel else None            # Live stores a file outside its outputs folder as a full path
                    c.execute(f"INSERT INTO nightlight_nights ({_NIGHT_COLS}) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                              [day, p["satellite"], p.get("version") or pl["version"], ab(p["tif"]), int(p.get("granules") or 0), int(p.get("valid_cells") or 0), float(p.get("mean_radiance_nw") or 0.0),
                               *self._bounds(p["tif"]), ab(pl.get("display_png")), ab(pl.get("cloud_png")), ab(pl.get("quality_png")), ab(p.get("qa")),
                               datetime.now(timezone.utc).replace(tzinfo=None, microsecond=0)])
        finally:
            c.close()


class OwnerAndDuckKnownNights:
    """What is known = what nightlight.duckdb has AND the GeoInt night-light owner (backend-nl) has, per night and satellite. A night the owner lacks is built and sent again.
    The owner being unreachable never stops a run (downloads and processing do not depend on it): its nights are then taken from the database alone and sent when it is back."""
    def __init__(self, duck: Any, owner: Any):
        self.duck, self.owner = duck, owner

    def get(self) -> "dict[str, Any]":
        nights = self.duck.get()["nights"]
        try:
            theirs = self.owner.get().get("nights", {})
        except Exception:                                              # noqa: BLE001 - the owner may be down or restarting
            return {"nights": nights}
        return {"nights": {day: {sat: v for sat, v in sats.items() if sat in (theirs.get(day) or {})} for day, sats in nights.items()}}


class DuckDbAndOwnerSink:
    """Registers a night in nightlight.duckdb, then hands the same unit to the GeoInt night-light owner. The database write is idempotent, so a failed hand-over is simply sent again."""
    def __init__(self, duck: Any, owner: Any, duck_known: Any = None):
        self.duck, self.owner, self.duck_known = duck, owner, duck_known

    def send(self, units: "list[dict[str, Any]]") -> None:
        mine = units
        if self.duck_known is not None:                                # a night the database already has exactly is not rewritten (its pictures and QA columns stay), only handed on
            have = self.duck_known.get()["nights"]
            mine = [u for u in units if not all(have.get(u["payload"]["date"], {}).get(p["satellite"]) == (p.get("version") or u["payload"]["version"]) for p in u["payload"]["satellites"])]
        if mine:
            self.duck.send(mine)
        self.owner.send(units)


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


# ---- the daily-cycle rules of NightLight_Live (service/jpss_live/auto_pipeline.py), same numbers and the same decisions, working on this service's folder layout ----
LOOKBACK_DAYS = 7           # the last N finished nights are re-checked for missing / late files
MIN_DNB_GRANULES = 60       # NOAA-20 + NOAA-21 DNB granules together; a full night has about 76
CLOUD_UPDATE_DAYS = 2       # cloud masks are fetched every hour; a night is re-processed once 90% are in, or at this age with what exists
PARTIAL_GIVE_UP_DAYS = 3    # a night still short of DNB / geolocation / IMG / MOD files after this long is processed with what exists
RETRY_HOURS = 1             # a night is not asked from NASA again sooner than this
NIGHT_STATE_FILE = "night_state.json"
_SATS = ("noaa20", "noaa21")
_KIND_RE = re.compile(r"_\d{4}IST_([a-z_]+)\.nc$", re.I)


def now_ist() -> datetime:
    return datetime.now(jpss.IST)


_RAW_KINDS = (("dnb", re.compile(r"^V[A-Z0-9]*02DNB\.")), ("geo", re.compile(r"^V[A-Z0-9]*03DNB\.")), ("cloud", re.compile(r"^CLDMSK_")), ("img", re.compile(r"^V[A-Z0-9]*02IMG\.")),
              ("mod", re.compile(r"^V[A-Z0-9]*02MOD\.")), ("fire", re.compile(r"^V[A-Z0-9]*14IMG\.")))


def _night_files(data_dir: Path, night: str) -> "dict[str, list[Path]]":
    """The granule files of one night by kind (dnb, geo, cloud, cloud_nrt, img, mod, fire ...), both satellites. Both folder layouts are read, a granule held in both is counted once:
    the crawler's `nights/<yyyy>/<night>/passes/pass_*/` and NightLight_Live's `raw/<kind>/<SAT>/<night>/` (the same NAS folder holds both)."""
    out: dict[str, list[Path]] = {}
    seen: set[tuple[str, str, str]] = set()
    pdir = nl_paths.passes_dir(data_dir, night)
    if pdir.is_dir():
        for f in pdir.glob("pass_*/*.nc"):
            m = _KIND_RE.search(f.name)
            sat = f.name.split("_", 1)[0].lower()
            if m and sat in _SATS:
                out.setdefault(m.group(1).lower(), []).append(f)
                um = nl_paths.UNIFIED_GRANULE_RE.match(f.name)
                if um:
                    seen.add((sat, m.group(1).lower().replace("cloud_nrt", "cloud"), f"{um.group(2)}_{um.group(3)}IST"))
    for sat in _SATS:
        for kind_dir in ("dnb", "geo", "cloud", "img", "mod", "fire"):
            d = data_dir / "raw" / kind_dir / sat.upper() / night
            if not d.is_dir():
                continue
            for f in sorted(d.glob("*.nc")):
                kind = next((k for k, rx in _RAW_KINDS if rx.match(f.name)), None)
                km = jpss_process._KEY.search(f.name)
                if kind is None or not km:
                    continue
                ukey = jpss_process._unified_key_of(f"{km.group(1)}.{km.group(2)}")
                if (sat, kind, ukey) in seen:
                    continue
                seen.add((sat, kind, ukey))
                out.setdefault("cloud_nrt" if kind == "cloud" and ".nrt." in f.name.lower() else kind, []).append(f)
    return out


def _cloud_files(files: "dict[str, list[Path]]") -> "list[Path]":
    return files.get("cloud", []) + files.get("cloud_nrt", [])


def night_health(data_dir: Path, night: str) -> "dict[str, Any]":
    """How complete is the download of a night (counts of both satellites)? Same tests as NightLight_Live's `night_health`."""
    f = _night_files(data_dir, night)
    n_dnb, n_geo, n_cld, n_img, n_mod = (len(f.get("dnb", [])), len(f.get("geo", [])), len(_cloud_files(f)), len(f.get("img", [])), len(f.get("mod", [])))
    short_dnb = n_dnb < MIN_DNB_GRANULES or n_geo < 0.95 * n_dnb
    dnb_behind = n_dnb < 0.98 * n_geo                     # NASA publishes a granule's geolocation before its radiance: geo > DNB means DNB granules are still to come
    short_cld = n_cld < 0.9 * n_dnb
    short_aux = n_img < 0.9 * n_dnb or n_mod < 0.9 * n_dnb
    return {"n_dnb": n_dnb, "n_geo": n_geo, "n_cld": n_cld, "n_img": n_img, "n_mod": n_mod, "short_dnb": short_dnb, "short_cld": short_cld, "short_aux": short_aux,
            "dnb_behind": dnb_behind, "complete": not short_dnb and not short_cld and not short_aux and not dnb_behind}


def pipeline_health(data_dir: Path, root: Path, auto: "auto_state.AutoState", known: "dict[str, dict[str, str]]", nights: "Optional[list[str]]" = None, now: "Optional[datetime]" = None) -> "dict[str, Any]":
    """What NightLight_Live's pipeline-health panel shows, per night: downloaded counts, rasters, QA, database registration, and one state
    (processed / ready / waiting / pending / none) plus the scheduler line. `known` = {night: {satellite: version}} from the database."""
    now = now or now_ist()
    cfg = auto.load()
    nstate = cfg.get("night_state") or {}
    rows = []
    for n in nights or auto.candidate_nights(LOOKBACK_DAYS, now, True):
        h = night_health(data_dir, n)
        sats = {s.upper(): nl_paths.radiance_tif_path(root, n, s).is_file() or (data_dir / "raw" / "nightly" / n[:4] / n[5:7] / f"vnl_{s}_{n.replace('-', '')}_radiance.tif").is_file() for s in _SATS}
        st = nstate.get(n, {})
        registered = sorted(known.get(n, {}))
        if st.get("processed_at") or all(sats.values()):
            state = "processed"
        elif h["n_dnb"] and h["complete"]:
            state = "ready"
        elif h["n_dnb"]:
            state = "waiting"
        else:
            state = "pending"
        due, why = night_due(data_dir, root, n, st, now) if n not in auto.stopped() else (False, "stopped by an operator")
        rows.append({"night": n, "state": state, "dnb": h["n_dnb"], "geo": h["n_geo"], "cloud": h["n_cld"], "img": h["n_img"], "mod": h["n_mod"], "complete": h["complete"], "proc": sats,
                     "in_database": registered, "attempts": st.get("attempts"), "last_attempt": st.get("last_attempt"), "processed_at": st.get("processed_at"), "downloaded_at": (cfg.get("download_history") or {}).get(n),
                     "cloud_status": "full" if not h["short_cld"] else "partial", "due": due, "due_reason": why, "stopped": n in auto.stopped()})
    return {"generated_at": now.isoformat(timespec="seconds"), "scheduler": auto.status(), "nights": rows,
            "summary": {"nights_listed": len(rows), "processed": sum(r["state"] == "processed" for r in rows), "waiting": sum(r["state"] == "waiting" for r in rows),
                        "pending": sum(r["state"] in ("pending", "ready") for r in rows)}}


def _age_days(night: str, now: "Optional[datetime]" = None) -> int:
    return ((now or now_ist()).date() - datetime.strptime(night, "%Y-%m-%d").date()).days


def night_needs_processing(data_dir: Path, out_root: Path, night: str, state: "Optional[dict[str, Any]]" = None, now: "Optional[datetime]" = None) -> "tuple[bool, str]":
    """No raster yet, or raw files (cloud masks NASA published later, late DNB) are newer than it. A cloud-only arrival waits until 90% are in (see NightLight_Live)."""
    state = state or {}
    f = _night_files(data_dir, night)
    cloud = _cloud_files(f)
    raw = f.get("dnb", []) + f.get("geo", []) + cloud
    if not raw:
        return False, "no raw files"
    newest_raw = max(x.stat().st_mtime for x in raw)
    cands = [c for sat in _SATS for c in (nl_paths.radiance_tif_path(out_root, night, sat),                                                 # the crawler's own raster, or NightLight_Live's in raw/nightly (same NAS folder)
                                          data_dir / "raw" / "nightly" / night[:4] / night[5:7] / f"vnl_{sat}_{night.replace('-', '')}_radiance.tif")]
    best: dict[str, Path] = {}
    for c in cands:
        if c.is_file() and c.stat().st_size > 0 and (c.name.split("_")[0] if c.name.startswith("vnl_") is False else c.name.split("_")[1]) not in best:
            best[c.name.split("_")[1] if c.name.startswith("vnl_") else c.name.split("_")[0]] = c
    tifs = list(best.values())
    if not tifs:
        pa = state.get("processed_at")
        if pa and newest_raw <= datetime.fromisoformat(pa).timestamp():
            return False, "processed already, the processor produced no raster (nothing usable)"
        return True, "no nightly raster yet"
    oldest_tif = min(t.stat().st_mtime for t in tifs)
    h = night_health(data_dir, night)
    age = _age_days(night, now)
    nrt_left = len(f.get("cloud_nrt", []))
    if newest_raw > oldest_tif + 60:
        late_non_cloud = any(x.stat().st_mtime > oldest_tif + 60 for x in f.get("dnb", []) + f.get("geo", []))
        if not late_non_cloud:                                # only cloud masks arrived: re-process ONCE, when (nearly) all are in, not at every arrival
            if h["short_cld"] and age < CLOUD_UPDATE_DAYS:
                return False, f"cloud masks still arriving ({h['n_cld']} of {h['n_dnb']}): the night is updated when 90% are in"
            if nrt_left and age < CLOUD_UPDATE_DAYS:
                return False, f"{nrt_left} near-real-time cloud masks are still to be replaced by the standard ones"
        return True, "raw files newer than the nightly raster (late NASA files)"
    if state.get("processed_n_cld") is not None:
        if h["n_cld"] > int(state["processed_n_cld"]) and (not h["short_cld"] or age >= CLOUD_UPDATE_DAYS) and not (nrt_left and age < CLOUD_UPDATE_DAYS):
            return True, "new cloud masks arrived since last completed processing"
    return False, "up to date"


def night_due(data_dir: Path, out_root: Path, night: str, state: "dict[str, Any]", now: "Optional[datetime]" = None) -> "tuple[bool, str]":
    """Does this night need a run: nothing downloaded yet, files still missing, or late files newer than the outputs? (NightLight_Live's `_night_due`.)"""
    now = now or now_ist()
    last = state.get("last_attempt")
    if last and now - datetime.fromisoformat(last) < timedelta(hours=RETRY_HOURS, minutes=-10):         # (10 min of slack so an hourly schedule is not skipped by a few seconds)
        return False, "tried recently"
    age = _age_days(night, now)
    if last and age >= PARTIAL_GIVE_UP_DAYS and now - datetime.fromisoformat(last) < timedelta(hours=24):
        return False, "old night: checked once a day (NASA does not publish more after a few days)"
    f = _night_files(data_dir, night)
    if not (f.get("dnb") or f.get("geo") or _cloud_files(f)):
        return True, "no raw files yet"
    need, why = night_needs_processing(data_dir, out_root, night, state, now)
    if need:
        return True, why
    h = night_health(data_dir, night)
    if not h["complete"]:
        return True, f"raw files missing ({h['n_dnb']} DNB / {h['n_geo']} geolocation / {h['n_cld']} cloud)"
    if f.get("cloud_nrt") and age <= CLOUD_UPDATE_DAYS + 1:
        return True, "near-real-time cloud masks are still to be replaced by the standard ones"
    return False, "complete"


def ready_to_process(data_dir: Path, night: str, now: "Optional[datetime]" = None) -> "tuple[bool, str]":
    """Live waits for DNB / geolocation / IMG / MOD (not for cloud masks) and gives up waiting after PARTIAL_GIVE_UP_DAYS."""
    h = night_health(data_dir, night)
    if (h["short_dnb"] or h["short_aux"]) and _age_days(night, now) < PARTIAL_GIVE_UP_DAYS:
        return False, f"night {night} still incomplete ({h['n_dnb']} DNB, {h['n_geo']} geolocation, {h['n_img']} IMG, {h['n_mod']} MOD): waiting for NASA"
    return True, "ready"


def _load_night_state(folder: "Optional[str]") -> "dict[str, Any]":
    return auto_state.AutoState(folder).night_state() if folder else {}


def _save_night_state(folder: "Optional[str]", state: "dict[str, Any]") -> None:
    if folder:
        auto_state.AutoState(folder).set_night_state(state)


def _rel(root: Path, p: Path) -> str:
    return p.relative_to(root).as_posix()


def _raster_stats(path: Path) -> "Optional[tuple[int, float]]":
    """Cached by (file, size, mtime): the folder is scanned every hour and a raster that did not change is read only once."""
    try:
        st = path.stat()
    except OSError:
        return None
    key = (str(path), st.st_size, st.st_mtime_ns)
    if key not in _STATS_CACHE:
        _STATS_CACHE[key] = _raster_stats_read(path)
    return _STATS_CACHE[key]


_STATS_CACHE: "dict[tuple[str, int, int], Optional[tuple[int, float]]]" = {}


def _raster_stats_read(path: Path) -> "Optional[tuple[int, float]]":
    """Accepted cells and their mean, read from the raster itself when the QA file and the catalogue row are both
    missing. The pipeline's convention is NaN = no data, so a finite pixel is an accepted one. None when unreadable."""
    try:
        import numpy as np
        import rasterio

        counted, total = 0, 0.0
        with rasterio.open(path) as ds:
            for _, win in ds.block_windows(1):
                band = ds.read(1, window=win)
                ok = np.isfinite(band)
                counted += int(ok.sum())
                total += float(band[ok].sum())
        return counted, (total / counted if counted else 0.0)
    except Exception:
        return None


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
        for tif in sorted((root / "raw" / "nightly").glob("*/*/*.tif")):          # NightLight_Live's own layout (its outputs/nightly): the history the crawler takes over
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
            if "valid_cells" in row:          # the catalogue row first (cells of the nightly raster), as NightLight_Live's indexer does; the QA count (pixels kept) is the fallback
                valid = int(row["valid_cells"])
            elif "surviving_clean_pixels" in qa:
                valid = int(qa["surviving_clean_pixels"])
            elif "valid_cells" in row:
                valid = int(row["valid_cells"])
            else:
                # no QA and no catalogue row: measure the raster instead of dropping a night that is clearly there
                derived = _raster_stats(tif)
                if derived is None:
                    self.errors.append(f"{day} {sat}: no QA file and no catalogue row, and the raster is unreadable, so the number of accepted cells is unknown (not delivered)")
                    continue
                valid, mean_from_raster = derived
                row = {**row, "mean": row.get("mean", mean_from_raster)}
            st = tif.stat()
            tif_rel = _rel(root, tif)
            ident.append(f"{sat}:{tif_rel}:{st.st_size}:{st.st_mtime_ns}")
            cloud_file = nl_paths.cloud_tif_path(root, day, sat)
            if cloud_file.is_file():
                ident.append(f"cloud:{cloud_file.stat().st_size}:{cloud_file.stat().st_mtime_ns}")
            sats.append({"satellite": sat, "tif": tif_rel, "version": f"{st.st_mtime_ns}-{st.st_size}",           # NightLight_Live's version of a raster, so its own indexer sees the row as unchanged
                          "granules": int(qa.get("granules_processed", row.get("granules", 0)) or 0), "valid_cells": valid,
                         "mean_radiance_nw": float(row.get("mean", qa.get("mean_radiance_nw", 0.0))), **({"qa": _rel(root, qa_file)} if qa_file.is_file() else {}),
                         **({"cloud_tif": _rel(root, cloud_file)} if cloud_file.is_file() else {})})
        if not sats:
            return None
        version = hashlib.sha1("|".join(sorted(ident)).encode()).hexdigest()[:12]
        payload: dict[str, Any] = {"date": day, "version": version, "satellites": sats}
        for key, rel in (("display_png", f"pngs_bright/{day}.png"), ("cloud_png", f"pngs_masks/cloud/{day}.png"), ("quality_png", f"pngs_masks/quality/{day}.png")):
            if (root / rel).is_file():
                payload[key] = rel
            elif (root / "outputs" / rel).is_file():                                  # NightLight_Live keeps its pictures under outputs/
                payload[key] = f"outputs/{rel}"
        ppdir = nl_paths.pass_products_dir(root, day)
        if ppdir.is_dir():
            products = []
            for rf in sorted(ppdir.glob("*_rad.tif")):
                stem = rf.name.replace("_rad.tif", "")
                pass_id, _, sat = stem.rpartition("_")
                masks = rf.with_name(f"{stem}_masks.tif")
                qa = rf.with_suffix(".qa.json")
                products.append({"pass_id": pass_id, "satellite": sat, "rad_tif": _rel(root, rf),
                                 **({"masks_tif": _rel(root, masks)} if masks.is_file() else {}),
                                 **({"qa_json": _rel(root, qa)} if qa.is_file() else {})})
            if products:
                payload["pass_products"] = products
        composite = nl_paths.night_composite_path(root, day)
        if composite.is_file():
            payload["composite"] = _rel(root, composite)
        registry = nl_paths.pass_registry_path(root, day)
        if registry.is_file():
            try:
                reg = json.loads(registry.read_text(encoding="utf-8"))
                payload["passes"] = reg.get("satellites", {})
                payload["night_status"] = reg.get("status", "complete")
            except (OSError, ValueError):
                self.errors.append(f"{day}: pass registry unreadable")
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
    state_dir: Optional[str] = None                        # the crawler's own scheduler state (auto_pipeline_config.json); None = beside the download folder
    gated: bool = False                                    # True: a scheduled run happens only while the scheduler is switched on (OFF by default); a run started by someone always runs
    include_tonight: bool = False                          # also ask NASA for the night still in progress (NightLight_Live waits until the night is finished)
    schedule: Schedule = field(default_factory=lambda: parse_schedule(DEFAULT_SCRAPE_SCHEDULE))       # the scheduler is OFF until someone turns it on (Settings tab); HOURLY_SCRAPE_SCHEDULE is the overnight spec to choose

    def _say(self, ctx: RunContext, text: str, pct: "Optional[float]" = None) -> None:
        """Progress shown in the run ledger, and the same line in the crawler's auto_pipeline.log (what the UI's log panel shows)."""
        ctx.progress(text, pct)
        self.auto().log(text)

    def auto(self) -> "auto_state.AutoState":
        return auto_state.AutoState(self.state_dir or self.data_dir)

    def _off(self, ctx: RunContext) -> bool:
        """A scheduled run while the scheduler is switched off does nothing (a run someone started, with options, always runs)."""
        return bool(ctx.state.get("off"))

    def verify_night(self, night: str) -> "list[str]":
        """After processing: the raster and QA of each satellite are on the NAS and the night is in the database. Returns the problems found."""
        root = Path(self.scanner.root or self.data_dir or ".")
        problems: list[str] = []
        sats = [s for s in _SATS if nl_paths.radiance_tif_path(root, night, s).is_file()]
        if not sats:
            return ["no nightly raster"]
        for sat in sats:
            if not nl_paths.qa_json_path(root, night, sat).is_file():
                problems.append(f"{sat} QA file missing")
        try:
            have = self.known_source.get().get("nights", {}).get(night, {})
        except Exception as exc:                                           # noqa: BLE001 - the database being unreachable is itself a finding
            return problems + [f"database not readable: {str(exc)[:80]}"]
        problems += [f"{s} not registered in the database yet" for s in sats if s not in have]
        return problems

    def sinks(self) -> "dict[str, Sink]":
        return {self.name: self.sink}

    def stages(self) -> list[Stage]:
        def fetch_known(ctx: RunContext) -> None:
            if self.gated and not ctx.options and not self.auto().enabled():
                ctx.state["off"] = True
                ctx.idle = True
                self._say(ctx, "the scheduler is off (turn it on from the front end): nothing to do", None)
                return
            ctx.state["known"] = self.known_source.get().get("nights", {})
            if not ctx.options:
                self.auto().log("[CHECK] scheduled check started: looking at the last finished nights")

        def acquire(ctx: RunContext) -> None:
            if self._off(ctx):
                return
            explicit = bool(ctx.options.get("acquire"))
            scheduled_auto = (not ctx.options) and (not isinstance(self.source, NoSource)) and bool(self.data_dir)
            if not explicit and not scheduled_auto:
                return
            if isinstance(self.source, NoSource):
                self.source.login()                                      # says plainly that NASA is not switched on
            if auto_state.reload_env_from_file() and not isinstance(self.source, NoSource):
                self.source = jpss.make_source(jpss.normalize_pipeline(self.pipeline), dict(os.environ))          # a renewed token is picked up without a restart
            chosen_pipeline = jpss.normalize_pipeline(str(ctx.options.get("pipeline") or self.pipeline or jpss.DEFAULT_PIPELINE))
            active_source = self.source
            if isinstance(self.source, (jpss.PrimaryTokenSource, jpss.EarthaccessSource)) and chosen_pipeline != self.pipeline:
                active_source = jpss.make_source(chosen_pipeline, dict(os.environ))
            if explicit:
                req = request_from_options(ctx.options)                     # a bad option is a plain sentence and ends the run
            else:
                # Hourly overnight / 3h late-NASA catch-up: cover yesterday (finished / late L1B) + tonight (in progress)
                # Same self-healing as NightLight_Live: the last LOOKBACK_DAYS finished nights are re-checked, and only the nights that are due are asked from NASA again.
                candidates = self.auto().candidate_nights(LOOKBACK_DAYS, now_ist(), self.include_tonight)          # oldest first: the last finished nights, as NightLight_Live picks them
                stopped = self.auto().stopped()
                ctx.state["auto_nights"] = candidates
                nstate = _load_night_state(self.state_dir or self.data_dir)
                now = now_ist()
                due: list[str] = []
                for n in candidates:
                    if n in stopped:
                        self._say(ctx, f"night {n}: skip (stopped by an operator)", None)
                        continue
                    if self.include_tonight and n == candidates[-1]:
                        due.append(n)                                                   # tonight: always (the hourly overnight scrape of the night in progress)
                        continue
                    ok, why = night_due(Path(self.data_dir), Path(self.scanner.root or self.data_dir), n, nstate.get(n, {}), now)
                    self._say(ctx, f"night {n}: {'download' if ok else 'skip'} ({why})", None)
                    if ok:
                        due.append(n)
                self.auto().mark_attempts(due, now)
                req = jpss.Request(nights=[datetime.strptime(n, "%Y-%m-%d").date() for n in due], mode="all_data", products=["dnb", "cld", "img", "mod"], satellites=["NOAA20", "NOAA21"])
                if not req.nights:                                       # every night is complete: nothing to ask NASA for (the downloader refuses an empty list)
                    ctx.state["acquire"] = {"pipeline": chosen_pipeline, "mode": req.mode, "dry_run": False, "nights": [], "found": 0, "selected": 0, "downloaded": 0, "failed": 0, "summary": []}
                    self._say(ctx, "nothing due: every night is complete", None)
                    return
            out = jpss.Downloader(active_source, Path(self.data_dir) if self.data_dir else None, say=ctx.progress, check=ctx.check).run(req)
            ctx.state["acquire"] = {"pipeline": chosen_pipeline, "mode": req.mode, "dry_run": req.dry_run, "nights": [str(n) for n in req.nights], "found": out.found, "selected": out.selected,
                                    "downloaded": out.downloaded, "failed": out.failed, "summary": out.summary[-40:]}
            ctx.state["found"] = out.found
            ctx.rows_in = out.found
            if out.downloaded and not req.dry_run:
                self.auto().record_downloads([str(n) for n in req.nights])          # shown as 'Last download' (a run someone started counts too)
            self._say(ctx, f"download done: {out.found} granules found, {out.downloaded} downloaded, {out.failed} failed", None)
            if out.failed:
                # Never block valid granules or processing because 1 file failed: report partial so process -> deliver still proceed
                ctx.state.setdefault("errors", []).append(f"{out.failed} granule(s) could not be downloaded; next hourly cycle will retry")
                if explicit and out.downloaded == 0 and out.found > 0:
                    raise RuntimeError(f"{out.failed} granule(s) could not be downloaded; the next run fetches them again")

        def process(ctx: RunContext) -> None:
            if self._off(ctx):
                return
            auto_nights = ctx.state.get("auto_nights")
            if not ctx.options.get("process") and not auto_nights:
                return
            if not self.data_dir:
                raise NotConfigured("no download folder is set up (INGEST_NIGHTLIGHT_DATA), so there is nothing to process")
            wanted = list(auto_nights) if auto_nights else None
            nstate: dict[str, Any] = {}
            if auto_nights and not ctx.options.get("process"):
                # the scheduled cycle processes a night only when NightLight_Live would: nothing processed yet or newer raw files, and the night complete enough (or old enough)
                nstate = _load_night_state(self.state_dir or self.data_dir)
                root = Path(self.scanner.root or self.data_dir)
                stopped = self.auto().stopped()
                wanted = []
                for n in auto_nights:
                    if n in stopped:
                        continue
                    need, why = night_needs_processing(Path(self.data_dir), root, n, nstate.get(n, {}))
                    if not need:
                        continue
                    ready, why2 = ready_to_process(Path(self.data_dir), n)
                    self._say(ctx, f"night {n}: {'process (' + why + ')' if ready else why2}", None)
                    if ready:
                        wanted.append(n)
                if not wanted:
                    ctx.state["process"] = {"nights": [], "files": 0, "problems": [], "skipped": "no night is due"}
                    return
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
            if True:                                                       # every processed night is recorded (a run someone started too), so the health panel shows when it was processed
                stamp = now_ist().isoformat(timespec="seconds")
                for n in out["nights"] or []:
                    self.auto().mark_done(n, night_health(Path(self.data_dir), n), len(_night_files(Path(self.data_dir), n).get("cloud_nrt", [])), True)
                late = {n: {"processed_at": stamp} for n in wanted or [] if "processed_at" not in (self.auto().night_state().get(n) or {})}
                if late:                                                       # a night that produced no raster is remembered, so it is not retried until raw files change
                    self.auto().set_night_state({n: {**(self.auto().night_state().get(n) or {}), **v} for n, v in late.items()})
            self._say(ctx, f"processed {out['files']} night file(s): {', '.join(out['nights'][-6:])}", None)
            if out["problems"]:
                ctx.state.setdefault("errors", []).append(f"{len(out['problems'])} granule(s) could not be processed: " + "; ".join(out["problems"][:3]))

        def catalog(ctx: RunContext) -> None:
            if self._off(ctx):
                return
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
                if all(have.get(p["satellite"]) == (p.get("version") or u["payload"]["version"]) for p in u["payload"]["satellites"]):
                    continue                                                                    # the owner already has exactly this
                units.append(u)
                if ctx.options.get("limit") and len(units) >= int(ctx.options["limit"]):
                    break
            ctx.state.update(units=list(reversed(units)), errors=[*prior_errors, *self.scanner.errors])                # delivered oldest first: history before today
            ctx.rows_in = max(len(units), int(ctx.state.get("found") or 0))      # nights to deliver, or the granules the download found when that is more

        def deliver(ctx: RunContext) -> None:
            if ctx.dry_run or self._off(ctx):
                return
            delivered, _skipped, dead = Deliverer(self.name, ctx.ledger, self.sink, ctx.run_id, self.attempts, self.base, self.cap).deliver(ctx.state["units"], batch_size=10)
            ctx.rows_out = delivered
            if dead:
                raise RuntimeError(f"{dead} night(s) could not be delivered (dead letters)")

        def report(ctx: RunContext) -> None:
            if self._off(ctx):
                return
            errs = list(ctx.state.get("errors") or [])
            nights = (ctx.state.get("process") or {}).get("nights") or []
            if not ctx.dry_run and (ctx.state.get("acquire") or nights):
                if ctx.state.get("auto_nights") is None:
                    self.auto().record_run("ERROR" if errs else "SUCCESS", nights)
                self.auto().log(f"[RUN] cycle finished: {'ERROR - ' + '; '.join(errs[:2]) if errs else 'SUCCESS'}" + (f"; processed {', '.join(nights)}" if nights else ""))
            if ctx.state.get("auto_nights") is not None:
                for n in nights:                                           # every night just processed must be complete on the NAS and listed in the database (NightLight_Live's `_verify_night`)
                    errs += [f"{n}: {x}" for x in self.verify_night(n)]
                self.auto().record_run("ERROR" if errs else "SUCCESS", nights)
            if errs:
                raise RuntimeError(f"{len(errs)} problem(s) reading the night-light folder: " + "; ".join(errs[:5]))
        return [Stage("fetch_known", fetch_known), Stage("acquire", acquire), Stage("process", process, required=False), Stage("catalog", catalog), Stage("deliver", deliver), Stage("report", report, required=False)]
