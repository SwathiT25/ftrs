#!/usr/bin/env python3
"""Builds the heat map of ONE user-drawn AOI (Change Detection > Custom Draw): the same four stages the 20 monitored sites go through, for this region only.
   1 grid    (01_grid.py)     every night's DNB pixels on the fixed 742 m grid around the AOI
   2 quality (02_quality.py)  night / twilight / quality flags (its rows are MERGED into quality_log.csv, the other regions' rows stay)
   3 masks   (03_masks.py)    cloud mask + thermal masks
   4 heat    (13_heat.py)     the heat map of every usable night inside the AOI outline; ALERTS ONLY when the AOI is a monitor (a draft gets none)
Progress is written to data/aoi_build/<id>.json for the page. The AOI is read from data/aoi_monitors.json.
Usage: python aoi_build.py --id aoi-1a2b3c4d [--stage heat] [--workers 6]"""
import argparse, csv, glob, importlib.util, json, multiprocessing as mp, os, sys, time, traceback
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
os.environ["CP_INCLUDE_DRAFTS"] = "1"                       # config.monitored_regions() must know a draft too
import config as C, common as K                              # noqa: E402
from jpss_live import raw_dnb                                # noqa: E402


def load(name, file):
    spec = importlib.util.spec_from_file_location(name, HERE / file)
    mod = importlib.util.module_from_spec(spec)
    sys.modules[name] = mod                                  # forked workers unpickle the stage functions by this module name
    spec.loader.exec_module(mod)
    return mod


PROG_DIR = C.PROJECT / "data" / "aoi_build"


def progress(aoi_id, **kw):
    PROG_DIR.mkdir(parents=True, exist_ok=True)
    p = PROG_DIR / f"{aoi_id}.json"
    try:
        cur = json.loads(p.read_text())
    except (OSError, ValueError):
        cur = {}
    cur.update(kw, updated=time.time())
    tmp = p.with_suffix(".tmp")
    tmp.write_text(json.dumps(cur))
    tmp.replace(p)


def merge_quality_log(region, rows):
    """quality_log.csv holds every region's rows: replace this region's rows, keep the others."""
    path = C.WORK_DIR / "quality" / "quality_log.csv"
    old = []
    if path.exists():
        with open(path, newline="") as f:
            old = [r for r in csv.DictReader(f) if K.tag(r.get("region", "")) != region]
    allrows = old + rows
    cols = list(rows[0]) if rows else (list(old[0]) if old else [])
    for r in allrows:
        for k in r:
            if k not in cols:
                cols.append(k)
    tmp = path.with_suffix(".tmp")
    with open(tmp, "w", newline="") as f:
        w = csv.DictWriter(f, fieldnames=cols)
        w.writeheader()
        w.writerows(sorted(allrows, key=lambda r: (str(r.get("region")), str(r.get("night")), str(r.get("which")))))
    tmp.replace(path)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--id", required=True)
    ap.add_argument("--stage", choices=["all", "heat"], default="all")
    ap.add_argument("--workers", type=int, default=6)
    a = ap.parse_args()
    aoi = C.aoi_info(a.id)
    if not aoi:
        print("unknown AOI", a.id)
        return 2
    rid, lat, lon = aoi["id"], float(aoi["center"][0]), float(aoi["center"][1])
    regs = [(rid, lat, lon)]
    progress(rid, state="running", step="start", pct=1, started=time.time(), error=None, monitor=bool(aoi.get("monitor")))
    try:
        ctx = mp.get_context("fork")
        if a.stage == "all":
            grid = load("cp_grid01", "01_grid.py")
            nights = sorted(raw_dnb._manifest())
            d = K.grid_dir(rid)
            d.mkdir(parents=True, exist_ok=True)
            (d / "grid.json").write_text(json.dumps(C.grid_def(lat, lon), indent=1))
            progress(rid, step="grid", detail=f"0 / {len(nights)} nights", pct=2)
            with ctx.Pool(a.workers) as p:
                for i, _ in enumerate(p.imap_unordered(grid.night_job, [(n, regs, False) for n in nights]), 1):
                    progress(rid, step="grid", detail=f"{i} / {len(nights)} nights", pct=2 + int(58 * i / len(nights)))
            quality = load("cp_quality02", "02_quality.py")
            files = sorted(glob.glob(str(K.grid_dir(rid) / "*.tif")))
            progress(rid, step="quality", detail=f"{len(files)} grids", pct=61)
            with ctx.Pool(a.workers) as p:
                rows = [r for r in p.imap_unordered(quality.job, files, chunksize=4) if r["valid_cells"] > 0]
            if rows:
                merge_quality_log(rid, rows)
            masks = load("cp_masks03", "03_masks.py")
            have = [n for n in nights if K.grid_path(rid, n, "MERGED").exists()]
            progress(rid, step="masks", detail=f"0 / {len(have)} nights", pct=68)
            with ctx.Pool(a.workers) as p:
                for i, _ in enumerate(p.imap_unordered(masks.night_job, [(n, regs, False) for n in have]), 1):
                    progress(rid, step="masks", detail=f"{i} / {len(have)} nights", pct=68 + int(22 * i / max(len(have), 1)))
        progress(rid, step="heat", detail="heat map of every usable night", pct=92)
        heat = load("cp_heat13", "13_heat.py")
        sys.argv = ["13_heat.py", "--regions", rid]
        heat.main()
        j = json.loads((C.WEB_DIR / "heat" / f"{rid}_aoi.json").read_text())
        usable = sum(1 for n in j["nights"] if n.get("usable"))
        progress(rid, state="done", step="done", pct=100, detail=f"{usable} usable of {len(j['nights'])} nights", finished=time.time(),
                 nights=len(j["nights"]), usable=usable, alerts=len(j["alerts"]))
        return 0
    except Exception as ex:                                  # noqa: BLE001
        traceback.print_exc()
        progress(rid, state="error", error=f"{type(ex).__name__}: {ex}"[:300], finished=time.time())
        return 1


if __name__ == "__main__":
    sys.exit(main())
