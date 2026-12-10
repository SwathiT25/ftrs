"""
VIIRS India 12-Night Pilot Compositing and Cleaning Engine
Implements Section 4.13 to 4.17 and Section 25.4:
- Pilot 12-night compositing (mean, median, min, max, std, CV, cf_cvg)
- Excludes festival nights (Diwali 2026-11-08/09) for stable composite; maintains all-nights version
- Method A: EOG-style Data Range (DR 3x3) with coverage-dependent calibration from dark references
- Method B: Independent Adaptive MAD (15x15) local background method
- Rigorous side-by-side comparison (confusion matrix, agreement, Cohen's kappa)
"""

from typing import Dict, Any, Tuple, List
import os
import glob
import numpy as np
from scipy.ndimage import maximum_filter, minimum_filter, median_filter
import rasterio

from viirs_india.preprocess.grid import IndiaGrid

def compute_local_mad(image: np.ndarray, size: int = 15) -> Tuple[np.ndarray, np.ndarray]:
    """Computes local median and MAD over window of size x size."""
    med = median_filter(image, size=size, mode='reflect')
    abs_dev = np.abs(image - med)
    mad = 1.4826 * median_filter(abs_dev, size=size, mode='reflect')
    return med, mad

def run_compositing_and_cleaning(
    grid: IndiaGrid,
    config: Dict[str, Any]
) -> Dict[str, Any]:
    output_dir = config['paths']['output_dir']
    nightly_dir = os.path.join(output_dir, 'nightly')
    comp_out = os.path.join(output_dir, 'composites')
    os.makedirs(comp_out, exist_ok=True)
    
    # 1. Discover all nightly GeoTIFFs
    tif_paths = sorted(glob.glob(os.path.join(nightly_dir, '**', '*.tif'), recursive=True))
    if not tif_paths:
        raise FileNotFoundError(f"No nightly GeoTIFFs found under {nightly_dir}")
        
    print(f"Loading {len(tif_paths)} nightly GeoTIFFs for compositing...")
    
    # Organize by night
    nights_by_date = {}
    for p in tif_paths:
        fname = os.path.basename(p)
        # e.g. vnl_noaa20_20261101_radiance.tif
        parts = fname.split('_')
        if len(parts) >= 3:
            date_digits = parts[2]
            date_fmt = f"{date_digits[:4]}-{date_digits[4:6]}-{date_digits[6:8]}"
            if date_fmt not in nights_by_date:
                nights_by_date[date_fmt] = []
            nights_by_date[date_fmt].append(p)
            
    dates = sorted(nights_by_date.keys())
    print(f"Available nights: {dates}")
    
    festival_nights = config.get('compositing', {}).get('festival_nights', ['2026-11-08', '2026-11-09'])
    n_min_pilot = int(config.get('compositing', {}).get('n_min_pilot', 4))
    
    # Stack per night (merging NOAA-20 and NOAA-21 looks into joint nightly observation per Section 4.11)
    night_grids_all = []
    night_dates_all = []
    
    for d in dates:
        paths = nights_by_date[d]
        sub_rads = []
        for p in paths:
            with rasterio.open(p) as src:
                arr = src.read(1)
                sub_rads.append(arr)
                
        # Merge looks for that night by mean
        stacked_day = np.stack(sub_rads, axis=0)
        with np.errstate(all='ignore'):
            day_mean = np.nanmean(stacked_day, axis=0)
        night_grids_all.append(day_mean)
        night_dates_all.append(d)
        
    all_stack = np.stack(night_grids_all, axis=0) # shape (n_nights, n_rows, n_cols)
    n_nights = all_stack.shape[0]
    
    # Identify non-festival nights for stable lights composite
    stable_indices = [i for i, d in enumerate(night_dates_all) if d not in festival_nights]
    print(f"Stable lights nights ({len(stable_indices)} nights): {[night_dates_all[i] for i in stable_indices]}")
    print(f"Festival nights: {festival_nights}")
    
    results = {}
    
    for mode, stack_subset, active_dates in [
        ("stable_lights", all_stack[stable_indices], [night_dates_all[i] for i in stable_indices]),
        ("all_nights", all_stack, night_dates_all)
    ]:
        print(f"\n=== Computing Composite for mode: {mode} ({len(active_dates)} nights) ===")
        
        # 1. Cloud-free coverage count (Section 4.8)
        valid_obs = np.isfinite(stack_subset)
        cf_cvg = np.sum(valid_obs, axis=0).astype(np.int16)
        
        # 2. Aggregations
        with np.errstate(all='ignore'):
            avg_rad = np.nanmean(stack_subset, axis=0)
            med_rad = np.nanmedian(stack_subset, axis=0)
            min_rad = np.nanmin(stack_subset, axis=0)
            max_rad = np.nanmax(stack_subset, axis=0)
            std_rad = np.nanstd(stack_subset, axis=0)
            cv_rad = std_rad / (avg_rad + 1e-4)
            
        # Section 25.4 rule: Require cf_cvg >= n_min_pilot; else NaN (never zero-fill!)
        insufficient = cf_cvg < n_min_pilot
        avg_rad[insufficient] = np.nan
        med_rad[insufficient] = np.nan
        min_rad[insufficient] = np.nan
        max_rad[insufficient] = np.nan
        std_rad[insufficient] = np.nan
        cv_rad[insufficient] = np.nan
        
        # 3. Method A: EOG-style Data Range (Section 4.16 & Section 25.4)
        print("  Running Method A (EOG Data Range 3x3)...")
        med_filled = np.nan_to_num(med_rad, nan=0.0)
        max_3x3 = maximum_filter(med_filled, size=3, mode='reflect')
        min_3x3 = minimum_filter(med_filled, size=3, mode='reflect')
        dr = max_3x3 - min_3x3
        
        # Calibration of DR_thr(cf_cvg) using dark reference area (Thar desert)
        # Lat [26.5, 27.5], Lon [70.0, 71.5]
        row_min = max(0, min(grid.n_rows, int(round((grid.lat_max - 27.5) / grid.res_deg))))
        row_max = max(0, min(grid.n_rows, int(round((grid.lat_max - 26.5) / grid.res_deg))))
        col_min = max(0, min(grid.n_cols, int(round((70.0 - grid.lon_min) / grid.res_deg))))
        col_max = max(0, min(grid.n_cols, int(round((71.5 - grid.lon_min) / grid.res_deg))))
        
        dr_dark = dr[row_min:row_max, col_min:col_max]
        cvg_dark = cf_cvg[row_min:row_max, col_min:col_max]
        
        dr_thr_map = np.zeros_like(dr, dtype=np.float32)
        dr_calib_table = []
        
        for k in range(n_min_pilot, len(active_dates) + 1):
            sub_k = dr_dark[cvg_dark == k]
            if len(sub_k) > 10:
                p99 = float(np.percentile(sub_k, 99.5))
                thr_k = p99 + 0.15 # margin
            else:
                thr_k = 0.35 + 0.5 / np.sqrt(k)
            dr_thr_map[cf_cvg == k] = thr_k
            dr_calib_table.append({"cf_cvg": k, "dr_threshold_nW": float(thr_k)})
            
        m_min = 0.3 # nW/cm^2/sr
        lit_mask_eog_dr = (dr >= dr_thr_map) & (med_rad >= m_min) & (~insufficient)
        avg_masked_eog_dr = np.where(lit_mask_eog_dr, avg_rad, 0.0).astype(np.float32)
        med_masked_eog_dr = np.where(lit_mask_eog_dr, med_rad, 0.0).astype(np.float32)
        avg_masked_eog_dr[insufficient] = np.nan
        med_masked_eog_dr[insufficient] = np.nan
        
        # 4. Method B: Adaptive MAD (Section 4.17)
        print("  Running Method B (Adaptive MAD 15x15)...")
        b_bg, sig_bg = compute_local_mad(med_filled, size=15)
        tau_bg = b_bg + 3.0 * sig_bg
        
        # Persistence: fraction of clean nights where L > 0.5 nW
        lit_obs = (stack_subset >= 0.5)
        f_lit = np.where(cf_cvg > 0, np.sum(lit_obs, axis=0) / np.maximum(cf_cvg, 1), 0.0)
        
        lit_mask_mad = (med_rad >= tau_bg) & (f_lit >= 0.5) & (~insufficient)
        avg_masked_mad = np.where(lit_mask_mad, avg_rad, 0.0).astype(np.float32)
        med_masked_mad = np.where(lit_mask_mad, med_rad, 0.0).astype(np.float32)
        avg_masked_mad[insufficient] = np.nan
        med_masked_mad[insufficient] = np.nan
        
        # 5. Method A vs Method B Comparison
        valid_comp = ~insufficient
        both_lit = np.sum(lit_mask_eog_dr & lit_mask_mad & valid_comp)
        eog_only = np.sum(lit_mask_eog_dr & (~lit_mask_mad) & valid_comp)
        mad_only = np.sum((~lit_mask_eog_dr) & lit_mask_mad & valid_comp)
        both_unlit = np.sum((~lit_mask_eog_dr) & (~lit_mask_mad) & valid_comp)
        n_total_eval = np.sum(valid_comp)
        
        overall_agreement = (both_lit + both_unlit) / max(1, n_total_eval)
        # Cohen's Kappa
        p_o = overall_agreement
        p_e = ((both_lit + eog_only) * (both_lit + mad_only) + (mad_only + both_unlit) * (eog_only + both_unlit)) / (max(1, n_total_eval) ** 2)
        kappa = (p_o - p_e) / (1.0 - p_e) if (1.0 - p_e) > 0 else 1.0
        
        # Save GeoTIFFs
        meta = {
            "mode": mode,
            "nights_used": len(active_dates),
            "units": "nW·cm⁻²·sr⁻¹",
            "pilot_tag": "pilot_12night",
            "cohen_kappa": float(kappa),
            "agreement_pct": float(overall_agreement * 100.0)
        }
        
        grid.save_geotiff(avg_rad, os.path.join(comp_out, f"vnl_{mode}_avg.tif"), metadata=meta)
        grid.save_geotiff(med_rad, os.path.join(comp_out, f"vnl_{mode}_median.tif"), metadata=meta)
        grid.save_geotiff(cf_cvg.astype(np.float32), os.path.join(comp_out, f"vnl_{mode}_cf_cvg.tif"), metadata=meta)
        grid.save_geotiff(avg_masked_eog_dr, os.path.join(comp_out, f"vnl_{mode}_avg_masked_eog_dr.tif"), metadata=meta)
        grid.save_geotiff(lit_mask_eog_dr.astype(np.uint8), os.path.join(comp_out, f"vnl_{mode}_lit_mask_eog_dr.tif"), dtype="uint8", nodata=255, metadata=meta)
        grid.save_geotiff(avg_masked_mad, os.path.join(comp_out, f"vnl_{mode}_avg_masked_mad.tif"), metadata=meta)
        grid.save_geotiff(lit_mask_mad.astype(np.uint8), os.path.join(comp_out, f"vnl_{mode}_lit_mask_mad.tif"), dtype="uint8", nodata=255, metadata=meta)
        
        results[mode] = {
            "nights": active_dates,
            "cohen_kappa": float(kappa),
            "overall_agreement_pct": float(overall_agreement * 100.0),
            "both_lit_pixels": int(both_lit),
            "eog_only_pixels": int(eog_only),
            "mad_only_pixels": int(mad_only),
            "both_unlit_pixels": int(both_unlit),
            "dr_calibration": dr_calib_table
        }
        
    return results
