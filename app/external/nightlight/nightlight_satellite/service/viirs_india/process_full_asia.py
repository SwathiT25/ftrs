"""Full Asia NightLight Intensity & Radiance Pipeline Processor.

Processes NOAA-20 and NOAA-21 granules across the entire Asia domain
(25.0°E to 180.0°E, -15.0°S to 75.0°N) and generates:
1. Calibrated GeoTIFFs under outputs/nightly/
2. Stabilized composite under outputs/composites/
3. Intensity findings, clusters, and statistics in outputs/intensity_cache.json
4. Pre-rendered DNB satellite basemap PNGs under outputs/pngs/
"""
import os
import sys
import time
import json
import yaml
import shutil
from pathlib import Path
from typing import Dict, Any, List

import numpy as np
import pandas as pd
import rasterio
import rasterio.windows

from viirs_india.preprocess.grid import IndiaGrid
from viirs_india.io.read_viirs import read_dnb_swath
from viirs_india.preprocess.filters import apply_all_filters
from jpss_live.api import _extract_clusters_from_tif
from jpss_live.adaptive import adaptive_map, adaptive_imap


def worker_load_swath(args):
    row_dict, config = args
    dnb_path = row_dict['dnb_path']
    geo_path = row_dict['geo_path']
    cld_path = row_dict['cld_path'] if pd.notna(row_dict.get('cld_path')) and row_dict['cld_path'] else None
    fire_path = row_dict['fire_path'] if pd.notna(row_dict.get('fire_path')) and row_dict['fire_path'] else None
    try:
        swath = read_dnb_swath(dnb_path, geo_path, cld_path, fire_path, config)
        clean_mask, q_counts = apply_all_filters(swath, config)
        return (swath['latitude'], swath['longitude'], swath['radiance_nW'], clean_mask)
    except Exception as e:
        return None


def process_night_satellite(sat_rows: pd.DataFrame, grid: IndiaGrid, config: Dict[str, Any], max_workers: int = None):
    """Process all swaths for a single night and satellite across the Asia grid."""
    print(f"  Ingesting {len(sat_rows)} granules with adaptive concurrency...")
    t0 = time.time()
    args_list = [(r.to_dict(), config) for _, r in sat_rows.iterrows()]

    # Stream: accumulate each swath as soon as it is loaded, then free it (never hold all swaths at once).
    total_sum_rad = np.zeros((grid.n_rows, grid.n_cols), dtype=np.float32)
    total_counts = np.zeros((grid.n_rows, grid.n_cols), dtype=np.int16)
    n_loaded = 0
    for s in adaptive_imap(worker_load_swath, args_list, max_workers=max_workers):
        if s is None:
            continue
        n_loaded += 1
        grid.accumulate_swath(total_sum_rad, total_counts, s[0], s[1], s[2], s[3])
        del s
    print(f"  Loaded {n_loaded}/{len(sat_rows)} swaths in {time.time() - t0:.1f}s.")

    # In-place mean: reuse total_sum_rad as the composite (no extra full-size float32 / mask copies).
    t1 = time.time()
    valid_mask = total_counts > 0
    valid_cells = int(np.count_nonzero(valid_mask))
    composite_rad = total_sum_rad
    np.divide(composite_rad, total_counts, out=composite_rad, where=valid_mask)
    del total_counts
    np.logical_not(valid_mask, out=valid_mask)
    composite_rad[valid_mask] = np.nan
    del valid_mask
    print(f"  Accumulation complete in {time.time() - t1:.1f}s. Valid cells: {valid_cells:,}")
    return composite_rad, valid_cells


def render_png_overlay(tif_path: Path, png_path: Path, max_dim: int = 3072):
    """Render high-contrast, beautiful transparent DNB satellite raster PNG for Leaflet."""
    from PIL import Image
    from scipy.ndimage import gaussian_filter
    
    print(f"  Rendering map PNG overlay to {png_path.name}...")
    with rasterio.open(tif_path) as src:
        scale = max(1, max(src.height, src.width) // max_dim)
        out_h, out_w = src.height // scale, src.width // scale
        data = src.read(1, out_shape=(out_h, out_w), resampling=rasterio.enums.Resampling.nearest)
    
    finite = np.isfinite(data) & (data >= 0.3)
    rad = np.where(finite, data, 0.0)
    
    # Radiance color ramp (gold-amber night light aesthetic)
    norm = np.clip(np.log1p(rad) / np.log1p(100.0), 0.0, 1.0)
    
    rgba = np.zeros((out_h, out_w, 4), dtype=np.uint8)
    mask = norm > 0.01
    
    # Warm night-light amber color map
    rgba[..., 0] = np.clip(norm * 255 * 1.2, 0, 255).astype(np.uint8)
    rgba[..., 1] = np.clip(norm ** 1.3 * 220, 0, 220).astype(np.uint8)
    rgba[..., 2] = np.clip(norm ** 2.2 * 150, 0, 150).astype(np.uint8)
    rgba[..., 3] = np.clip(np.where(mask, 40 + norm * 215, 0), 0, 255).astype(np.uint8)
    
    img = Image.fromarray(rgba, mode='RGBA')
    png_path.parent.mkdir(parents=True, exist_ok=True)
    img.save(png_path, "PNG", optimize=True)
    print(f"  Saved PNG overlay ({out_w}x{out_h}): {png_path}")


def _replace_with_retry(tmp, dst, attempts: int = 6, delay_s: float = 10.0) -> bool:
    """os.replace that survives a briefly locked target (CIFS/NAS: a reader holding the old file open makes
    the rename fail). Returns False, and leaves `tmp` in place, if the target stays locked."""
    import time
    for attempt in range(1, attempts + 1):
        try:
            os.replace(tmp, dst)
            return True
        except OSError as exc:
            if not Path(tmp).exists():
                raise                      # the temp file itself is gone: a real error, not a lock
            print(f"  [WARN] could not replace {Path(dst).name} (attempt {attempt}/{attempts}): {exc}")
            if attempt < attempts:
                time.sleep(delay_s)
    return False


def update_merged_composite(grid, nightly_out: Path, comp_tif: Path, target_dates=None, rebuild: bool = False) -> Path:
    """Per-cell mean over all nightly rasters, updated incrementally (see comments below)."""
    import os
    # Generate or update the Merged Composite (per-cell mean over all nights).
    # Incremental: band 1 = mean, band 2 = number of nights per cell, tag merged_nights = nights included.
    # A normal daily run only reads the NEW night(s) plus the composite; a full rebuild happens only when the
    # composite has no count band yet, a night already included was reprocessed, or --merged-rebuild is given.
    all_nightly_tifs = sorted(p for p in nightly_out.glob("**/*_noaa21_*_radiance.tif") if p.stat().st_size > 0)
    if not all_nightly_tifs:
        all_nightly_tifs = sorted(p for p in nightly_out.glob("**/*_radiance.tif") if p.stat().st_size > 0)

    if all_nightly_tifs:
        comp_tif.parent.mkdir(parents=True, exist_ok=True)
        import contextlib
        BLOCK = 512

        def _night_of(path):
            return path.name.split("_")[2]          # vnl_noaa21_YYYYMMDD_radiance.tif

        included = None
        if comp_tif.is_file() and not rebuild:
            try:
                with rasterio.open(comp_tif) as c0:
                    if (c0.count == 2 and c0.height == grid.n_rows and c0.width == grid.n_cols
                            and c0.tags().get("merged_nights")):
                        included = set(c0.tags()["merged_nights"].split(","))
            except Exception:
                included = None
        reprocessed = {d.replace("-", "") for d in (target_dates or [])}
        if included is not None and included & reprocessed:
            print("  Merged composite: an included night was reprocessed -> full rebuild")
            included = None
        todo = [p for p in all_nightly_tifs if included is None or _night_of(p) not in included]
        mode = "full rebuild" if included is None else "incremental"
        if included is not None and not todo:
            print("\n>>> Merged Asia Composite is already up to date <<<")
        else:
            print(f"\n>>> Merged Asia Composite ({mode}): reading {len(todo)} of {len(all_nightly_tifs)} nightly rasters <<<")
            profile = {'driver': 'GTiff', 'dtype': 'float32', 'nodata': np.nan, 'width': grid.n_cols,
                       'height': grid.n_rows, 'count': 2, 'crs': grid.crs, 'transform': grid.transform,
                       'compress': 'deflate', 'tiled': True, 'blockxsize': 512, 'blockysize': 512}
            tmp_tif = comp_tif.with_name(comp_tif.name + ".tmp")
            with contextlib.ExitStack() as stack:
                srcs = []
                for p in todo:
                    src = stack.enter_context(rasterio.open(p))
                    if src.height != grid.n_rows or src.width != grid.n_cols:
                        print(f"  Skipping {p.name}: older grid size ({src.height}x{src.width}) != current Asia grid ({grid.n_rows}x{grid.n_cols})")
                        continue
                    srcs.append((p, src))
                old = stack.enter_context(rasterio.open(comp_tif)) if included is not None else None
                done_nights = sorted((included or set()) | {_night_of(p) for p, _ in srcs})
                with rasterio.open(tmp_tif, 'w', **profile) as dst:
                    for r0 in range(0, grid.n_rows, BLOCK):
                        h = min(BLOCK, grid.n_rows - r0)
                        win = rasterio.windows.Window(0, r0, grid.n_cols, h)
                        if old is not None:
                            cnt = np.nan_to_num(old.read(2, window=win), nan=0.0).astype(np.int16)
                            mean0 = old.read(1, window=win).astype(np.float64)
                            sum_blk = np.where(cnt > 0, np.nan_to_num(mean0) * cnt, 0.0)
                            del mean0
                        else:
                            cnt = np.zeros((h, grid.n_cols), dtype=np.int16)
                            sum_blk = np.zeros((h, grid.n_cols), dtype=np.float64)
                        for _, src in srcs:
                            arr = src.read(1, window=win)
                            valid = np.isfinite(arr) & (arr >= 0.0)
                            sum_blk[valid] += arr[valid]
                            cnt[valid] += 1
                        out_blk = np.full((h, grid.n_cols), np.nan, dtype=np.float32)
                        vc = cnt > 0
                        out_blk[vc] = (sum_blk[vc] / cnt[vc]).astype(np.float32)
                        dst.write(out_blk, 1, window=win)
                        dst.write(cnt.astype(np.float32), 2, window=win)
                    dst.update_tags(description="Asia Multi-Night DNB Stabilized Composite (band1=mean nW, band2=nights)",
                                    merged_nights=",".join(done_nights))
            if _replace_with_retry(tmp_tif, comp_tif):
                print(f"  Saved Asia Merged Composite: {comp_tif}  ({len(done_nights)} nights included)")
            else:
                # The nightly rasters are already saved; a composite that cannot be swapped in right now
                # (typically because another process holds the old file open on the NAS) must not fail
                # the whole night. The next run sees the old 'merged_nights' tag and rebuilds it.
                print(f"  [WARNING] Merged composite NOT updated: {comp_tif} is locked by another process. "
                      f"The finished file is kept as {tmp_tif.name}; the next run will retry.")
                return tmp_tif
    return comp_tif


def run_asia_pipeline(target_dates: List[str] = None, rebuild_merged: bool = False):
    project_root = Path("/home/keerthana/thrisha/NightLight_JPSS_Live")
    config_path = project_root / "service/config/config.yaml"
    with open(config_path, "r") as f:
        cfg = yaml.safe_load(f)
    
    grid = IndiaGrid(cfg)
    print("=================================================================")
    print("      VIIRS ASIA NIGHTLIGHT INTENSITY & RADIANCE PIPELINE        ")
    print(f"  Domain: West={grid.lon_min}°, South={grid.lat_min}°, East={grid.lon_max}°, North={grid.lat_max}°")
    print(f"  Grid Shape: {grid.n_rows} rows x {grid.n_cols} cols (15 arc-seconds)")
    print("=================================================================\n")
    
    manifest_csv = project_root / "data/manifest.csv"
    df_manifest = pd.read_csv(manifest_csv)
    
    outputs_dir = project_root / "outputs"
    nightly_out = outputs_dir / "nightly"
    png_dir = outputs_dir / "pngs"
    cache_path = outputs_dir / "intensity_cache.json"
    
    # Load or init cache
    cache = {}
    if cache_path.is_file():
        try:
            cache = json.loads(cache_path.read_text(encoding="utf-8"))
        except Exception:
            cache = {}
    
    if not target_dates:
        # Default: all dates in descending order (latest first)
        avail = sorted(df_manifest[df_manifest['overlaps_india'] & df_manifest['is_night']]['date'].unique(), reverse=True)
        target_dates = avail
    
    print(f"Target processing dates ({len(target_dates)}): {target_dates}")
    
    processed_tifs = []
    
    for date_str in target_dates:
        print(f"\n>>> Processing Asia Nightlight: {date_str} <<<")
        day_rows = df_manifest[(df_manifest['date'] == date_str) & df_manifest['overlaps_india'] & df_manifest['is_night']]
        
        yyyy, mm = date_str.split('-')[:2]
        dest_dir = nightly_out / yyyy / mm
        dest_dir.mkdir(parents=True, exist_ok=True)
        clean_date = date_str.replace('-', '')
        
        chosen_tif = None
        for sat in ['noaa21', 'noaa20']:
            sat_rows = day_rows[day_rows['satellite'] == sat]
            if len(sat_rows) == 0:
                continue
            
            out_tif = dest_dir / f"vnl_{sat}_{clean_date}_radiance.tif"
            print(f"\n--- {sat.upper()}: {len(sat_rows)} granules for {date_str} ---")
            
            comp_rad, valid_cells = process_night_satellite(sat_rows, grid, cfg)
            
            meta = {
                "date": date_str,
                "satellite": sat,
                "region": "Asia",
                "units": "nW·cm⁻²·sr⁻¹",
                "granules_count": len(sat_rows),
                "valid_cells": valid_cells
            }
            grid.save_geotiff(comp_rad, str(out_tif), metadata=meta)
            print(f"  Saved Asia GeoTIFF: {out_tif}")
            
            if sat == 'noaa21' or chosen_tif is None:
                chosen_tif = out_tif
        
        if chosen_tif and chosen_tif.is_file():
            processed_tifs.append(chosen_tif)
            # Render PNG overlay
            png_file = png_dir / f"{date_str}.png"
            render_png_overlay(chosen_tif, png_file)
            
            # Extract intensity findings and clusters across Asia
            print(f"  Extracting intensity categories and clusters across Asia...")
            cats, tot, mean_v, med_v, max_v, r_bounds = _extract_clusters_from_tif(chosen_tif)
            cache[date_str] = {
                "date": date_str,
                "satellite": "NOAA-21",
                "is_merged": False,
                "total_cells": tot,
                "mean_rad_nW": round(mean_v, 2),
                "median_rad_nW": round(med_v, 2),
                "max_rad_nW": round(max_v, 2),
                "bounds": r_bounds,
                "categories": cats
            }
            cache_path.write_text(json.dumps(cache, indent=2))
            print(f"  Intensity findings for {date_str} cached successfully!")
            print(f"  Stats: Total lit cells={tot:,}, Median={med_v:.2f} nW, Max={max_v:.1f} nW")
            print(f"  Categories: Low={cats['low']['count']:,}, Avg={cats['average']['count']:,}, High={cats['high']['count']:,}")

    comp_tif = outputs_dir / "composites" / "vnl_stable_lights_avg.tif"
    merged_src = update_merged_composite(grid, nightly_out, comp_tif, target_dates, rebuild_merged)

    def _openable(path: Path) -> bool:
        # On the NAS a file that is delete-pending (still held open by another process) passes is_file()
        # but cannot be opened, so test with a real open.
        try:
            with rasterio.open(path):
                return True
        except Exception:
            return False

    if merged_src.is_file() and _openable(merged_src):
        comp_tif = merged_src                 # the new composite even when it could not be swapped in yet
        # Render Merged PNG
        render_png_overlay(comp_tif, png_dir / "merged.png")
        
        # Extract Merged Intensity Findings
        print(f"  Extracting Merged Intensity findings across Asia...")
        cats, tot, mean_v, med_v, max_v, r_bounds = _extract_clusters_from_tif(comp_tif)
        cache["merged"] = {
            "date": "merged",
            "satellite": "NOAA-20+NOAA-21 Multi-Night Composite",
            "is_merged": True,
            "total_cells": tot,
            "mean_rad_nW": round(mean_v, 2),
            "median_rad_nW": round(med_v, 2),
            "max_rad_nW": round(max_v, 2),
            "bounds": r_bounds,
            "categories": cats
        }
        cache_path.write_text(json.dumps(cache, indent=2))
        print("  Merged Asia intensity findings cached successfully!")

    print("\n=================================================================")
    print("  ASIA INTENSITY & RADIANCE PIPELINE RUN COMPLETE!               ")
    print("=================================================================")


if __name__ == "__main__":
    dates = [a for a in sys.argv[1:] if not a.startswith("--")] or None
    run_asia_pipeline(dates, rebuild_merged="--merged-rebuild" in sys.argv)
