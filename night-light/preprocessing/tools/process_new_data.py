"""Raw downloads -> processed layers, for every night that has not been processed yet.

Steps (each prints a [step n/6] line):
  1 rescan the raw archive into data/manifest.csv (old manifest is backed up)
  2 pick the nights that have raw data but no nightly raster yet (or the dates you pass)
  3 preprocess + grid: nightly GeoTIFFs, intensity cache, DNB PNG        (viirs_india.process_full_asia)
  4 bright night-light PNG (both satellites) -> outputs/pngs_bright
  5 cloud / quality rejection masks + observed coverage                   (tools/build_filter_masks.py)
  6 half-resolution web copies so the browser loads them fast             (tools/make_web_pngs.py)

Usage:  python tools/process_new_data.py [YYYY-MM-DD ...] [--dry-run] [--allow-no-cloud] [--force] [--merged-rebuild]
  --dry-run         only rescan in memory and print the plan
  --allow-no-cloud  process nights whose cloud masks are not downloaded (cloud pixels will NOT be filtered)
  --force           re-process the given dates even if they already have outputs
  --merged-rebuild  recompute the merged composite from all nights (default: add only the new nights)
Concurrency is dynamic (jpss_live.adaptive): it follows the machine's idle capacity.
"""
import json, os, re, shutil, sys, time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "service")); sys.path.insert(0, str(ROOT / "tools"))
import pandas as pd
import yaml


def step(n, text):
    print(f"\n[step {n}/6] {time.strftime('%H:%M:%S')} {text}", flush=True)


def _load_ckpt(path: Path | None) -> dict:
    if not path or not path.is_file():
        return {}
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        return {}


def _save_ckpt(path: Path | None, ckpt: dict) -> None:
    if not path:
        return
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(ckpt, indent=2), encoding="utf-8")
    os.replace(tmp, path)


def main():
    raw_argv = list(sys.argv[1:])
    ckpt_path: Path | None = None
    filtered_argv: list[str] = []
    i = 0
    while i < len(raw_argv):
        if raw_argv[i] == "--checkpoint" and i + 1 < len(raw_argv):
            ckpt_path = Path(raw_argv[i + 1])
            i += 2
            continue
        filtered_argv.append(raw_argv[i])
        i += 1

    args = [a for a in filtered_argv if not a.startswith("--")]
    flags = set(a for a in filtered_argv if a.startswith("--"))
    dry, no_cloud, force = "--dry-run" in flags, "--allow-no-cloud" in flags, "--force" in flags
    cfg = yaml.safe_load(open(ROOT / "service/config/config.yaml"))
    ckpt = _load_ckpt(ckpt_path) if not dry else {}
    if ckpt_path and not dry and ckpt.get("dates") and args and ckpt.get("dates") != sorted(args):
        ckpt = {}

    step(1, "rescanning raw archive")
    from viirs_india.manifest import scan_raw_archive
    manifest = scan_raw_archive(cfg)
    mpath = ROOT / "data/manifest.csv"
    if not dry:
        if mpath.exists():
            shutil.copy2(mpath, mpath.with_name(f"manifest.csv.bak_{time.strftime('%Y%m%d_%H%M%S')}"))
        manifest.to_csv(mpath, index=False)
    usable = manifest[manifest.overlaps_india & manifest.is_night]
    print(f"  {len(manifest)} granules, {usable.date.nunique()} nights with data: {sorted(usable.date.unique())[-5:]} ...")

    step(2, "choosing nights to process")
    def done(d):
        y, m, _ = d.split("-")
        # a 0-byte raster is a crashed/killed run, not a finished night
        return any(f.stat().st_size > 0 for f in (ROOT / "outputs/nightly" / y / m).glob(f"vnl_noaa2[01]_{d.replace('-', '')}_radiance.tif"))
    def complete(d):
        """Raster AND the later-step outputs exist (a run killed after step 3 leaves only the raster)."""
        return done(d) and (ROOT / "outputs/pngs_bright" / f"{d}.png").exists() and (ROOT / "outputs/pngs_masks" / f"stats_{d}.json").exists()
    dates = sorted(args or [d for d in usable.date.unique() if not done(d)])
    if not force:
        dates = [d for d in dates if not (complete(d) if args else done(d))]   # explicit dates must be fully finished to be skipped
    plan = []
    for d in dates:
        rows = usable[usable.date == d]
        if rows.empty:
            print(f"  {d}: no usable night granules in the manifest -> SKIPPED")
            plan.append(None)
            continue
        with_cloud = int(rows.cld_path.map(lambda p: isinstance(p, str) and Path(p).exists()).astype(int).sum())
        ok = with_cloud >= 0.5 * len(rows) or no_cloud
        plan.append(d if ok else None)
        print(f"  {d}: {len(rows)} granules, cloud masks for {with_cloud}/{len(rows)}  -> "
              + ("PROCESS" if ok else "SKIPPED (download the cloud masks first, or pass --allow-no-cloud)"))
    dates = [d for d in plan if d]
    if dry or not dates:
        if not dry and not dates and ckpt_path:
            ckpt.update({"dates": [], "completed": True})
            _save_ckpt(ckpt_path, ckpt)
        print("\nNothing to do." if not dates else "\nDry run finished.")
        return
    if ckpt_path and ckpt.get("dates") != dates:
        ckpt = {"dates": dates}
        _save_ckpt(ckpt_path, ckpt)
    # remove leftover 0-byte rasters so the gridder rewrites them cleanly
    for d in dates:
        y, m, _ = d.split("-")
        for f in (ROOT / "outputs/nightly" / y / m).glob(f"vnl_noaa2[01]_{d.replace('-', '')}_radiance.tif"):
            if f.stat().st_size == 0:
                f.unlink()

    if not ckpt.get("step3_done"):
        step(3, f"preprocessing + gridding {dates}")
        from viirs_india.process_full_asia import run_asia_pipeline
        run_asia_pipeline(dates, rebuild_merged="--merged-rebuild" in flags)
        ckpt["step3_done"] = True
        _save_ckpt(ckpt_path, ckpt)
    else:
        step(3, f"preprocessing + gridding {dates} (already completed, skipping)")

    if not ckpt.get("step4_done"):
        step(4, "bright night-light PNGs")
        from jpss_live.dnb_render import render_dnb_png
        for d in dates:
            y, m, _ = d.split("-")
            tifs = sorted((ROOT / "outputs/nightly" / y / m).glob(f"vnl_noaa2[01]_{d.replace('-', '')}_radiance.tif"))
            if tifs:
                render_dnb_png(tifs, ROOT / "outputs/pngs_bright" / f"{d}.png"); print(f"  {d} done", flush=True)
        ckpt["step4_done"] = True
        _save_ckpt(ckpt_path, ckpt)
    else:
        step(4, "bright night-light PNGs (already completed, skipping)")

    if not ckpt.get("step5_done"):
        step(5, "cloud / quality masks + observed coverage")
        import build_filter_masks as bfm
        man = pd.read_csv(mpath)
        for d in dates:
            bfm.build_date(d, man)
        ckpt["step5_done"] = True
        _save_ckpt(ckpt_path, ckpt)
    else:
        step(5, "cloud / quality masks + observed coverage (already completed, skipping)")

    if not ckpt.get("step6_done"):
        step(6, "half-resolution web images")
        import make_web_pngs as web
        web.run(web.ROOT / "pngs_bright")
        for kind in ("cloud", "quality"):
            web.run(web.ROOT / "pngs_masks" / kind)
        ckpt["step6_done"] = True
    ckpt["completed"] = True
    _save_ckpt(ckpt_path, ckpt)
    print(f"\nAll done. Hard-refresh the page; new nights appear as chips: {dates}", flush=True)


if __name__ == "__main__":
    main()
