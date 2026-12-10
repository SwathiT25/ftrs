"""The download command the ui's Data Hub starts: the SAME flags as `download/download.py`, run by the Fotress downloader (`downloader.py`).

  python -m jpss_live.fotress_store.download_cli [--aoi W S E N] [--polygon JSON] [--all-data] [--latest | --start D [--end D]] [--dry-run]
         [--products dnb,cld,img,mod] [--satellites NOAA20,NOAA21] [--no-fire] [--pipeline primary|secondary|auto] [--dest FOLDER]

`--all-data` = every granule that touches the area in the 19:00-05:30 IST window; without it the screened, ranked download (sun, moon, cloud, view angle, the best per night).
Files land under `<dest>/raw/<product>/<SAT>/<night>/` (all data) and `<dest>/preprocessed/...` (screened), with `manifest.csv` and `candidates_log.csv` in the same columns as the original,
so the ui's candidates and manifest tables read them unchanged. `<dest>` is `$DATA_DIR` (relative to the working directory, which the ui sets to download/) or `./nightlight_data`.
Credentials: `NASA_TOKEN` / `EARTHDATA_TOKEN` / `LAADS_TOKEN` (primary), or `EARTHDATA_USERNAME` + `EARTHDATA_PASSWORD` (secondary), from the environment or a `.env` file of the project (real
environment variables win)."""
from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path

from . import downloader as laads


def _load_dotenv(*paths: Path) -> None:
    for p in paths:
        if not p.is_file():
            continue
        try:
            for line in p.read_text(encoding="utf-8").splitlines():
                line = line.strip()
                if line and not line.startswith("#") and "=" in line:
                    k, v = line.split("=", 1)
                    os.environ.setdefault(k.strip(), v.strip().strip("'\""))
            return
        except OSError:
            continue


def default_aoi(config_path: "Path | None" = None) -> "tuple[float, float, float, float]":
    """The area to cover when no --aoi is given: the `domain` of the project's service/config/config.yaml (what download/download.py uses: W, S, E, N), else the Fotress default (the India box)."""
    path = config_path or Path(__file__).resolve().parents[3] / "service" / "config" / "config.yaml"
    try:
        import yaml

        dom = (yaml.safe_load(path.read_text(encoding="utf-8")) or {}).get("domain", {})
        if all(k in dom for k in ("lon_min", "lat_min", "lon_max", "lat_max")):
            return (float(dom["lon_min"]), float(dom["lat_min"]), float(dom["lon_max"]), float(dom["lat_max"]))
    except Exception:  # noqa: BLE001 - no yaml or no config: the Fotress default
        pass
    return tuple(laads.DEFAULT_AOI)


def _csv(values: "list[str]") -> "list[str]":
    return [x.strip() for v in values for x in v.split(",") if x.strip()]


def main(argv: "list[str] | None" = None) -> int:
    here = Path(__file__).resolve()
    _load_dotenv(Path.cwd() / ".env", here.parents[3] / ".env")
    if not os.environ.get("NASA_TOKEN") and os.environ.get("LAADS_TOKEN"):
        os.environ["NASA_TOKEN"] = os.environ["LAADS_TOKEN"]                    # the ui's older name for the same token

    ap = argparse.ArgumentParser(description="Download night-light VIIRS granules with the Fotress downloader (same flags as download/download.py).")
    ap.add_argument("--pipeline", choices=laads.PIPELINE_MODES, default=os.getenv("INGEST_NIGHTLIGHT_PIPELINE") or laads.DEFAULT_PIPELINE)
    ap.add_argument("--start")
    ap.add_argument("--end")
    ap.add_argument("--latest", action="store_true", help="the latest finished night")
    ap.add_argument("--all-data", action="store_true", help="every granule that touches the area (otherwise the screened, ranked download)")
    ap.add_argument("--products", nargs="+", default=["dnb", "cld", "img", "mod"], help="comma or space separated")
    ap.add_argument("--satellites", nargs="+", default=["NOAA20", "NOAA21"], help="comma or space separated")
    ap.add_argument("--aoi", nargs=4, type=float, metavar=("W", "S", "E", "N"), default=list(default_aoi()))
    ap.add_argument("--polygon", default="", help="GeoJSON of the area to cover (its box is searched, its outline decides the overlap)")
    ap.add_argument("--dest", default=os.environ.get("DATA_DIR") or "./nightlight_data")
    ap.add_argument("--no-fire", action="store_true", help="screened mode: skip the 375 m active-fire granules")
    ap.add_argument("--dry-run", action="store_true", help="search and list; download and write nothing")
    args = ap.parse_args(argv)

    nights = laads.parse_nights(args.start, args.end, bool(args.latest or not args.start))
    poly = None
    aoi = tuple(float(v) for v in args.aoi)
    if args.polygon:
        try:
            poly = laads.parse_polygon(json.loads(args.polygon))
        except ValueError:
            poly = None
        if poly is not None:
            aoi = tuple(poly.bounds)
    req = laads.Request(nights=nights, mode="all_data" if args.all_data else "download", dry_run=bool(args.dry_run), with_fire=not args.no_fire,
                        products=[p.lower() for p in _csv(args.products)], satellites=[s.upper() for s in _csv(args.satellites)], aoi=aoi, polygon=poly)
    src = laads.make_source(args.pipeline, dict(os.environ))
    dest = None if args.dry_run else Path(args.dest)
    print(f"[{args.pipeline.upper()}] nights={[str(n) for n in nights]} mode={req.mode} products={req.products} sats={req.satellites} aoi={aoi} dest={args.dest}", flush=True)
    def say(msg, pct=None):
        print(f"  {msg}" + (f" ({pct:.0f}%)" if pct is not None else ""), flush=True)
        if pct is not None:                                              # the line the ui's progress bar reads (status / total / completed / pending / errors / current)
            done = max(0, min(100, int(pct)))
            print(f"[download-progress] status=running total=100 completed={done} pending={100 - done} errors=0 current={str(msg).replace(' ', '_')[:60]}", flush=True)

    out = laads.Downloader(src, dest, say=say).run(req)
    print(f"[all-data] Total Granules Matched: {out.found} | Total Files Ingested: {out.downloaded}", flush=True)                 # the line the ui's daily cycle reads: 0 = NASA has not published this night yet
    print(json.dumps({"pipeline": args.pipeline, "nights": [str(n) for n in nights], "found": out.found, "selected": out.selected, "downloaded": out.downloaded, "failed": out.failed}, indent=2), flush=True)
    return 1 if out.failed and out.downloaded == 0 and out.found > 0 else 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
