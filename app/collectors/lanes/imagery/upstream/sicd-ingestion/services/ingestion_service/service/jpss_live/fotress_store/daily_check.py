"""Is the daily ingestion of one night working, stage by stage?  PASS / WARN / FAIL for each, a one-line reason, exit code 1 when anything FAILS.

    python -m jpss_live.fotress_store.daily_check                 # last night (IST), with the NASA checks
    python -m jpss_live.fotress_store.daily_check --night 2026-11-28 [--json] [--no-network]

Stages, in the order the data travels:
  scheduler    the daily job is on, not stuck, and not waiting on a retry
  credentials  an Earthdata token is set and NASA accepts it
  nasa         what NASA has published for the night: the LAADS archive (the truth, hours after acquisition) and the CMR search index (lags about 3 days), per product
  raw          the granules on disk against what NASA has; leftover .part files, empty files, a DNB granule without its geolocation
  processed    the night's radiance GeoTIFF per satellite: there, readable, light seen, QA file
  nas_copy     the night is in the NAS convention folder (JPSS_NIGHTLIGHT_ROOT)
  database     both satellites are registered in nightlight.duckdb; watched places were judged
  continuity   no night missing in the last 7 days
  disk         free space where the raw data and the outputs go
Written to answer "did yesterday's data really come in?" without reading logs. It only reads (a few NASA listing requests); it never downloads, processes or changes anything.
"""
from __future__ import annotations

import argparse
import json
import os
import shutil
import sys
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Any, Callable, Optional

from . import downloader as dl

PASS, WARN, FAIL, SKIP = "PASS", "WARN", "FAIL", "SKIP"
SATS = ("NOAA20", "NOAA21")
ROLE_FOLDERS = ("dnb", "geo", "cloud", "fire", "img", "img_geo", "mod", "mod_geo")
MIN_DNB_GRANULES = 60            # both satellites together, the scheduler's own "partial" threshold (auto_pipeline.MIN_DNB_GRANULES)
MIN_FREE_GB = 50.0


def project_root() -> Path:
    return Path(os.environ.get("JPSS_PROJECT_ROOT", Path(__file__).resolve().parents[3]))


def last_night(now: Optional[datetime] = None) -> date:
    """The night a daily run at 06:00 IST should have: yesterday's evening (the window runs 19:00 -> 05:30 IST)."""
    n = now or datetime.now(dl.IST)
    return (n - timedelta(days=1)).date() if n.time() >= dl.NIGHT_END_IST else (n - timedelta(days=2)).date()


def _row(name: str, status: str, detail: str, **data: Any) -> dict[str, Any]:
    return {"stage": name, "status": status, "detail": detail, **({"data": data} if data else {})}


def _cfg(root: Path) -> dict[str, Any]:
    try:
        return json.loads((root / "data" / "auto_pipeline_config.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def check_scheduler(root: Path, night: date, now: datetime) -> dict[str, Any]:
    c = _cfg(root)
    if not c:
        return _row("scheduler", WARN, "no data/auto_pipeline_config.json (the daily job has never run here)")
    if not c.get("enabled", False):
        return _row("scheduler", FAIL, "the daily job is switched off (enabled: false)")
    status = str(c.get("last_status") or "")
    pending = c.get("pending_target_date")
    last = c.get("last_run_at")
    age_h = None
    if last:
        try:
            age_h = (now - datetime.fromisoformat(last)).total_seconds() / 3600
        except ValueError:
            pass
    if pending == night.isoformat() and (status.startswith("PARTIAL") or status.startswith("WAITING")):
        return _row("scheduler", WARN, f"night {night} is still waiting for data: {status}", retry_at=c.get("retry_at_ist"), tries=c.get("partial_tries", {}).get(night.isoformat()))
    if status.startswith(("ERROR", "FAILED")):
        return _row("scheduler", FAIL, f"last run failed: {status}")
    if age_h is not None and age_h > 36:
        return _row("scheduler", FAIL, f"no run for {age_h:.0f} hours (last {last}); the daily job is not firing")
    return _row("scheduler", PASS, f"enabled, last run {last or 'never'}: {status or 'no status'}", next=c.get("next_run_at"))


def check_credentials(net: bool) -> dict[str, Any]:
    tok = dl.resolve_token("")
    if not tok:
        return _row("credentials", FAIL, "no Earthdata token (NASA_TOKEN / EARTHDATA_TOKEN / LAADS_TOKEN)")
    if not net:
        return _row("credentials", SKIP, "token is set (not tested: --no-network)")
    try:
        ok, msg = dl.PrimaryTokenSource(token=tok, tries=1).test_connection()
    except Exception as exc:  # noqa: BLE001
        return _row("credentials", FAIL, f"could not reach NASA: {type(exc).__name__}: {str(exc)[:100]}")
    return _row("credentials", PASS if ok else FAIL, msg)


def _wanted(granule: Any, night: date, poly: Any) -> bool:
    """The downloader's own rule for keeping a granule: inside the 19:00 -> 05:30 IST window of this night, with a footprint that really overlaps the area (so the counts here match what it fetches)."""
    try:
        t = dl.acq_time(dl.gname(granule))
        fp = dl.footprint(granule)
        return dl.in_ist_night(t) and dl.night_id_of(t) == night and fp is not None and dl._overlap(fp, poly) is not None
    except Exception:  # noqa: BLE001
        return False


def nasa_counts(night: date, aoi: tuple[float, float, float, float], src: Optional[Any] = None) -> dict[str, dict[str, Any]]:
    """{SAT: {role: {"archive": n, "cmr": n}}} for the night: what the LAADS archive lists (touching the area) and what the CMR search index lists."""
    src = src or dl.PrimaryTokenSource(tries=2)
    t0, t1 = dl.night_window_utc(night)
    out: dict[str, dict[str, Any]] = {}
    poly = dl.aoi_polygon(aoi, None)
    with src._session() as sess:
        headers = {"Authorization": f"Bearer {dl.resolve_token(src.token)}", "Client-Id": "nighttime-swath-downloader"}
        for sat in SATS:
            out[sat] = {}
            for role, short in (("dnb", dl.SATS[sat]["dnb"]), ("geo", dl.SATS[sat]["geo"]), ("cloud", dl.SATS[sat]["cld"]), ("fire", dl.SATS[sat]["fire"])):
                try:
                    arch = sum(1 for g in src._laads_archive(sess, short, t0, t1, aoi, headers) if _wanted(g, night, poly))
                except Exception as exc:  # noqa: BLE001
                    arch = f"error: {type(exc).__name__}"
                try:
                    r = sess.get(dl.CMR_SEARCH_URL, params={"short_name": short, "temporal": f"{t0:%Y-%m-%dT%H:%M:%SZ},{t1:%Y-%m-%dT%H:%M:%SZ}", "bounding_box": ",".join(map(str, aoi)), "page_size": 1},
                                 headers=headers, timeout=60)
                    cmr = int(r.headers.get("CMR-Hits", "0"))
                except Exception as exc:  # noqa: BLE001
                    cmr = f"error: {type(exc).__name__}"
                out[sat][role] = {"archive": arch, "cmr": cmr}
    return out


def check_nasa(night: date, aoi: tuple[float, float, float, float], net: bool, counts: Optional[dict] = None) -> tuple[dict[str, Any], Optional[dict]]:
    if not net:
        return _row("nasa", SKIP, "not asked (--no-network)"), None
    try:
        counts = counts or nasa_counts(night, aoi)
    except Exception as exc:  # noqa: BLE001
        return _row("nasa", FAIL, f"could not list NASA: {type(exc).__name__}: {str(exc)[:100]}"), None
    arch_dnb = sum(c["dnb"]["archive"] for c in counts.values() if isinstance(c["dnb"]["archive"], int))
    errs = [f"{s}/{r}" for s, rr in counts.items() for r, v in rr.items() if not isinstance(v["archive"], int)]
    lag = all(isinstance(c["dnb"]["cmr"], int) and c["dnb"]["cmr"] == 0 for c in counts.values()) and arch_dnb > 0
    note = " (the CMR search index has none yet, it lags about 3 days; the LAADS archive has them, which is where the downloader looks)" if lag else ""
    summ = "; ".join(f"{s}: DNB {c['dnb']['archive']}, cloud {c['cloud']['archive']}" for s, c in counts.items())
    if errs:
        return _row("nasa", FAIL, f"the LAADS archive could not be listed for {', '.join(errs)}", counts=counts), counts
    if arch_dnb == 0:
        return _row("nasa", WARN, "NASA has not published any DNB granule of this night yet (try again later)", counts=counts), counts
    if arch_dnb < MIN_DNB_GRANULES:
        return _row("nasa", WARN, f"only {arch_dnb} DNB granules are published so far ({summ}){note}", counts=counts), counts
    return _row("nasa", PASS, f"published on NASA: {summ}{note}", counts=counts), counts


def raw_counts(raw: Path, night: date) -> dict[str, dict[str, int]]:
    return {role: {sat: len(list((raw / role / sat / night.isoformat()).glob("*.nc"))) for sat in SATS} for role in ROLE_FOLDERS}


def check_raw(raw: Optional[Path], night: date, counts: Optional[dict]) -> dict[str, Any]:
    if not raw or not raw.is_dir():
        return _row("raw", FAIL, f"the raw folder is not there: {raw}")
    have = raw_counts(raw, night)
    problems: list[str] = []
    n_dnb = sum(have["dnb"].values())
    n_cld = sum(have["cloud"].values())
    for sat in SATS:
        d = raw / "dnb" / sat / night.isoformat()
        if d.is_dir():
            parts = list(d.glob(".*.part")) + list(d.glob("*.part"))
            empty = [p.name for p in d.glob("*.nc") if p.stat().st_size == 0]
            if parts:
                problems.append(f"{sat}: {len(parts)} unfinished .part file(s)")
            if empty:
                problems.append(f"{sat}: {len(empty)} empty file(s)")
        if have["dnb"][sat] != have["geo"][sat]:
            problems.append(f"{sat}: {have['dnb'][sat]} DNB but {have['geo'][sat]} geolocation granules (every DNB needs its geolocation)")
    if counts:
        for sat in SATS:
            exp = counts.get(sat, {}).get("dnb", {}).get("archive")
            if isinstance(exp, int) and exp and have["dnb"][sat] < exp:
                problems.append(f"{sat}: {have['dnb'][sat]} of {exp} DNB granules downloaded")
    summ = f"DNB {n_dnb}, cloud {n_cld}, fire {sum(have['fire'].values())}, img {sum(have['img'].values())}, mod {sum(have['mod'].values())}"
    if n_dnb == 0:
        return _row("raw", FAIL, "nothing downloaded for this night", have=have)
    if n_dnb < MIN_DNB_GRANULES or problems:
        return _row("raw", FAIL if n_dnb < MIN_DNB_GRANULES else WARN, f"{summ}; " + ("; ".join(problems) or f"fewer than {MIN_DNB_GRANULES} DNB granules (the scheduler calls that partial)"), have=have)
    if n_cld == 0:
        return _row("raw", WARN, f"{summ}; no cloud masks (processing continues without them)", have=have)
    return _row("raw", PASS, summ, have=have)


def moon_illumination(night: date) -> float:
    """Approximate share of the moon's disc lit at the start of the night, 0..1 (a synodic-month formula from the new moon of 2000-01-06 18:14 UTC; good to a few percent, which is
    enough to explain a night: the pipeline's own moon rule rejects light above MOON_HARD = 0.60)."""
    import math
    t = datetime(night.year, night.month, night.day, 13, 30)                         # 19:00 IST in UTC
    age = ((t - datetime(2000, 1, 6, 18, 14)).total_seconds() / 86400.0) % 29.530588
    return round(0.5 * (1.0 - math.cos(2.0 * math.pi * age / 29.530588)), 2)


def _tif_for(outputs: Path, sat: str, night: date) -> Path:
    return outputs / "nightly" / f"{night:%Y}" / f"{night:%m}" / f"vnl_{sat.lower()}_{night:%Y%m%d}_radiance.tif"


def check_processed(outputs: Path, night: date, reader: Optional[Callable[[Path], tuple[int, int]]] = None) -> dict[str, Any]:
    reader = reader or _read_tif
    found, bad, expected = {}, [], []
    for sat in SATS:
        f = _tif_for(outputs, sat, night)
        if not f.is_file():
            continue
        try:
            valid, total = reader(f)
        except Exception as exc:  # noqa: BLE001
            bad.append(f"{sat}: unreadable ({type(exc).__name__})")
            continue
        qa = outputs / "qa" / f"qa_{sat.lower()}_{night:%Y%m%d}.json"
        found[sat] = {"valid_cells": valid, "qa": qa.is_file()}
        if valid == 0:
            moon = moon_illumination(night)
            if moon > dl.MOON_HARD:
                expected.append(sat)
            else:
                bad.append(f"{sat}: no accepted light although the moon is only ~{moon:.0%} lit: heavy cloud, or a processing fault (check the processing log)")
    if not found:
        return _row("processed", FAIL, f"no radiance GeoTIFF for {night} in {outputs / 'nightly'} (processing did not run, or failed)")
    missing = [s for s in SATS if s not in found]
    detail = ", ".join(f"{s} {v['valid_cells']:,} cells" for s, v in found.items())
    if expected and len(expected) == len(found) and not bad and not [s for s in SATS if s not in found]:
        return _row("processed", PASS, f"{detail}: expected, the moon is ~{moon_illumination(night):.0%} lit and the pipeline rejects nights above {dl.MOON_HARD:.0%} (a gap, not darkness)", found=found, moonlit=True)
    if expected:
        bad.append(f"{', '.join(expected)}: no accepted light, expected (moon ~{moon_illumination(night):.0%} lit)")
    if bad or missing:
        return _row("processed", WARN, detail + ("; missing " + ", ".join(missing) if missing else "") + ("; " + "; ".join(bad) if bad else ""), found=found)
    return _row("processed", PASS, detail, found=found)


def _read_tif(path: Path) -> tuple[int, int]:
    """(cells with accepted light, all cells) of a nightly radiance file, read in strips."""
    import numpy as np
    import rasterio
    valid = total = 0
    with rasterio.open(path) as src:
        step = 2048
        for r0 in range(0, src.height, step):
            a = src.read(1, window=rasterio.windows.Window(0, r0, src.width, min(step, src.height - r0)), masked=False)
            valid += int(np.isfinite(a).sum())
            total += a.size
    return valid, total


def check_nas_copy(night: date) -> dict[str, Any]:
    root = os.environ.get("JPSS_NIGHTLIGHT_ROOT", "").strip()
    if not root or not Path(root).is_dir():
        return _row("nas_copy", SKIP, "JPSS_NIGHTLIGHT_ROOT is not set or not mounted")
    from . import naming
    have = [s for s in SATS if naming.radiance_tif_path(Path(root), night.isoformat(), s.lower()).is_file()]
    if not have:
        return _row("nas_copy", FAIL, f"the night is not in the convention folder {root}")
    return _row("nas_copy", PASS if len(have) == len(SATS) else WARN, "present for " + ", ".join(have))


def check_database(night: date) -> dict[str, Any]:
    try:
        from . import repository, watch_store
        rows = repository.get_night(night)
    except ImportError as exc:
        return _row("database", FAIL, str(exc))
    except Exception as exc:  # noqa: BLE001
        return _row("database", FAIL, f"{type(exc).__name__}: {str(exc)[:120]}")
    sats = sorted(r["satellite"] for r in rows)
    if not rows:
        return _row("database", FAIL, f"the night {night} is not registered in nightlight.duckdb")
    watched = len(watch_store.list_places(True))
    judged = any(r["date"] == night.isoformat() and r["status"] == "completed" for r in watch_store.recent_runs(60))
    if watched and not judged:
        return _row("database", WARN, f"registered ({', '.join(sats)}) but {watched} watched place(s) were not judged for it (POST /api/v1/watch/run)")
    return _row("database", PASS if len(rows) >= 2 else WARN, f"registered: {', '.join(sats)}; {watched} watched place(s)" + (", judged" if judged else ""))


def check_continuity(outputs: Path, night: date, days: int = 7) -> dict[str, Any]:
    missing = [(night - timedelta(days=i)).isoformat() for i in range(days) if not any(_tif_for(outputs, s, night - timedelta(days=i)).is_file() for s in SATS)]
    if not missing:
        return _row("continuity", PASS, f"every one of the last {days} nights has a radiance file")
    return _row("continuity", WARN, f"no radiance file for {len(missing)} of the last {days} nights: {', '.join(missing)} (a gap is a night NASA / the pipeline did not deliver, not darkness)", missing=missing)


def _real_outputs(outputs: Path) -> Path:
    """The folder whose free space matters: `outputs` itself, or, when it is a plain folder of links to the NAS (the crawler's layout), the NAS folder its `nightly` entry points to."""
    try:
        nightly = outputs / "nightly"
        return nightly.resolve() if nightly.exists() and not outputs.is_mount() and nightly.is_symlink() else outputs
    except OSError:
        return outputs


def check_disk(paths: dict[str, Optional[Path]]) -> dict[str, Any]:
    out, low = {}, []
    for name, p in paths.items():
        if p and p.exists():
            free = shutil.disk_usage(p).free / 1e9
            out[name] = round(free, 1)
            if free < MIN_FREE_GB:
                low.append(f"{name} {free:.0f} GB")
    if not out:
        return _row("disk", WARN, "no folder to measure")
    return _row("disk", FAIL if low else PASS, ("low free space: " + ", ".join(low)) if low else "free GB: " + ", ".join(f"{k} {v}" for k, v in out.items()), free_gb=out)


def run_all(night: date, net: bool = True, now: Optional[datetime] = None, root: Optional[Path] = None) -> dict[str, Any]:
    root = root or project_root()
    now = now or datetime.now(dl.IST)
    cfg = _cfg(root)
    raw = Path(cfg["target_nas_raw"]) if cfg.get("target_nas_raw") else None
    outputs = root / "outputs"
    aoi = (25.0, -15.0, 180.0, 75.0)
    try:                                                         # the same area the downloader uses
        from .download_cli import default_aoi
        aoi = tuple(default_aoi())
    except Exception:  # noqa: BLE001
        pass
    nasa_row, counts = check_nasa(night, aoi, net)
    rows = [check_scheduler(root, night, now), check_credentials(net), nasa_row, check_raw(raw, night, counts), check_processed(outputs, night),
            check_nas_copy(night), check_database(night), check_continuity(outputs, night), check_disk({"raw": raw, "outputs": _real_outputs(outputs)})]
    worst = FAIL if any(r["status"] == FAIL for r in rows) else WARN if any(r["status"] == WARN for r in rows) else PASS
    return {"night": night.isoformat(), "checked_at": now.isoformat(timespec="seconds"), "overall": worst, "stages": rows}


def render(report: dict[str, Any]) -> str:
    icon = {PASS: "PASS", WARN: "WARN", FAIL: "FAIL", SKIP: "skip"}
    lines = [f"Daily ingestion check, night {report['night']} (checked {report['checked_at']})", ""]
    lines += [f"  {icon[r['status']]}  {r['stage']:<12} {r['detail']}" for r in report["stages"]]
    lines += ["", f"OVERALL: {report['overall']}"]
    return "\n".join(lines)


def main(argv: Optional[list[str]] = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--night", help="YYYY-MM-DD (default: last night, IST)")
    ap.add_argument("--json", action="store_true")
    ap.add_argument("--no-network", action="store_true", help="skip the NASA checks")
    a = ap.parse_args(argv)
    root = project_root()
    for p in (root / ".env", root / "download" / ".env"):
        from .download_cli import _load_dotenv
        _load_dotenv(p)
    night = date.fromisoformat(a.night) if a.night else last_night()
    rep = run_all(night, net=not a.no_network)
    print(json.dumps(rep, indent=2, default=str) if a.json else render(rep))
    return 1 if rep["overall"] == FAIL else 0


if __name__ == "__main__":
    sys.exit(main())
