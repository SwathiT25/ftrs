"""CLI downloader for night-light VIIRS granules (Primary: NASA Token CMR+NRT, Secondary: earthaccess)."""
from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path

from . import laads, paths as nl_paths, process

# The NAS data point, same as NightLight_Live's DATA_DIR: \\10.10.180.51\nets_2\Medium_Satellite_Image\Common_Team\Night_Light_data (mounted at this path)
NAS_NIGHT_LIGHT_DATA = "/mnt/satellite_nets_2/Medium_Satellite_Image/Common_Team/Night_Light_data"
DEFAULT_DEST = os.getenv("GEOINT_NIGHTLIGHT_RAW_HOST_PATH") or os.getenv("GEOINT_NIGHTLIGHT_HOST_PATH") or NAS_NIGHT_LIGHT_DATA


def main(argv: "list[str] | None" = None) -> int:
    ap = argparse.ArgumentParser(description="Download night-light VIIRS granules into Geoint_Night_Light.")
    ap.add_argument("--pipeline", choices=laads.PIPELINE_MODES, default=os.getenv("INGEST_NIGHTLIGHT_PIPELINE") or laads.DEFAULT_PIPELINE,
                    help="primary = NASA Bearer token (CMR + NRT fallback); secondary = earthaccess user/pass; auto = token then earthaccess")
    ap.add_argument("--start", help="First night (YYYY-MM-DD)")
    ap.add_argument("--end", help="Last night (YYYY-MM-DD, defaults to --start)")
    ap.add_argument("--latest", action="store_true", help="Download the latest finished night instead of --start/--end")
    ap.add_argument("--mode", choices=["all_data", "download"], default="all_data")
    ap.add_argument("--products", nargs="+", default=["dnb", "cld", "img", "mod"])
    ap.add_argument("--satellites", nargs="+", default=["NOAA20", "NOAA21"])
    ap.add_argument("--aoi", nargs=4, type=float, metavar=("W", "S", "E", "N"), default=list(laads.DEFAULT_AOI))
    ap.add_argument("--dest", default=os.getenv("INGEST_NIGHTLIGHT_DATA") or DEFAULT_DEST, help="Unified Geoint_Night_Light directory")
    ap.add_argument("--root", default=os.getenv("INGEST_NIGHTLIGHT_ROOT") or "", help="Processed product output directory (defaults to --dest when --process is used)")
    ap.add_argument("--token", default="", help="NASA Earthdata Bearer token (defaults to NASA_TOKEN / EARTHDATA_TOKEN env)")
    ap.add_argument("--no-fire", action="store_true", help="Screened mode only: skip 375 m active-fire granules")
    ap.add_argument("--process", action="store_true", help="Run Stage 2 processing (GeoTIFF + QA + catalogue) after download")
    ap.add_argument("--dry-run", action="store_true", help="Search and list granules without downloading or writing files")
    args = ap.parse_args(argv)

    env = dict(os.environ)
    if args.token.strip():
        env["NASA_TOKEN"] = args.token.strip()

    nights = laads.parse_nights(args.start, args.end, bool(args.latest or not args.start))
    src = laads.make_source(args.pipeline, env)
    dest_path = None if args.dry_run else Path(args.dest)
    req = laads.Request(
        nights=nights,
        mode=args.mode,
        dry_run=bool(args.dry_run),
        with_fire=not args.no_fire,
        products=[p.lower() for p in args.products],
        satellites=[s.upper() for s in args.satellites],
        aoi=tuple(float(v) for v in args.aoi),
    )
    print(f"[{args.pipeline.upper()}] nights={[str(n) for n in nights]} mode={req.mode} products={req.products} sats={req.satellites} dest={args.dest}", flush=True)
    out = laads.Downloader(src, dest_path, say=lambda msg, pct=None: print(f"  {msg}" + (f" ({pct:.0f}%)" if pct is not None else ""), flush=True)).run(req)
    result: dict = {
        "pipeline": args.pipeline,
        "nights": [str(n) for n in nights],
        "found": out.found,
        "selected": out.selected,
        "downloaded": out.downloaded,
        "failed": out.failed,
    }
    if args.process and not args.dry_run and dest_path is not None:
        out_root = Path(args.root or args.dest)
        proc = process.run(dest_path, out_root, [str(n) for n in nights], say=lambda msg: print(f"  [process] {msg}", flush=True))
        result["processed"] = proc
    print(json.dumps(result, indent=2), flush=True)
    return 1 if out.failed and out.downloaded == 0 and out.found > 0 else 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
