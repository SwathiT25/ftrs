"""
Diwali Festival Lighting Analysis Engine
Implements Section 25.2, 25.4, and 25.9 of technical specification:
- City-level zonal radiance profile across the 12 pilot nights (1 to 12 Nov 2026)
- Quantifies radiance spikes on and around Diwali (8 to 9 Nov 2026) vs non-festival baseline
- Computes percentage change (ΔL%) and absolute change (ΔL) per metro core
"""

from typing import Dict, Any, List
import os
import glob
import numpy as np
import pandas as pd
import rasterio

MAJOR_CITIES = {
    "Delhi_NCR": {"lat": 28.61, "lon": 77.20, "radius_deg": 0.15},
    "Mumbai": {"lat": 19.07, "lon": 72.87, "radius_deg": 0.12},
    "Bengaluru": {"lat": 12.97, "lon": 77.59, "radius_deg": 0.12},
    "Kolkata": {"lat": 22.57, "lon": 88.36, "radius_deg": 0.12},
    "Chennai": {"lat": 13.08, "lon": 80.27, "radius_deg": 0.10},
    "Hyderabad": {"lat": 17.38, "lon": 78.48, "radius_deg": 0.12},
    "Ahmedabad": {"lat": 23.02, "lon": 72.57, "radius_deg": 0.10},
    "Lucknow": {"lat": 26.84, "lon": 80.94, "radius_deg": 0.08},
    "Varanasi": {"lat": 25.31, "lon": 82.97, "radius_deg": 0.06},
    "Jaipur": {"lat": 26.91, "lon": 75.78, "radius_deg": 0.08}
}

def analyze_diwali_impact(
    nightly_grids_dir: str,
    output_dir: str,
    config: Dict[str, Any]
) -> pd.DataFrame:
    tifs = sorted(glob.glob(os.path.join(nightly_grids_dir, '**', '*.tif'), recursive=True))
    d_cfg = config.get('domain', {})
    lat_max = float(d_cfg.get('lat_max', 38.0))
    lon_min = float(d_cfg.get('lon_min', 67.5))
    res_deg = float(config.get('preprocessing', {}).get('grid', {}).get('res_deg', 1.0/240.0))
    
    festival_nights = config.get('compositing', {}).get('festival_nights', ['2026-11-08', '2026-11-09'])
    
    # Group TIFs by date
    tifs_by_date = {}
    for p in tifs:
        fname = os.path.basename(p)
        parts = fname.split('_')
        if len(parts) >= 3:
            d_raw = parts[2]
            d_fmt = f"{d_raw[:4]}-{d_raw[4:6]}-{d_raw[6:8]}"
            if d_fmt not in tifs_by_date:
                tifs_by_date[d_fmt] = []
            tifs_by_date[d_fmt].append(p)
            
    city_timeseries = []
    
    for d_fmt in sorted(tifs_by_date.keys()):
        paths = tifs_by_date[d_fmt]
        sub_rads = []
        for p in paths:
            with rasterio.open(p) as src:
                sub_rads.append(src.read(1))
        # Joint nightly radiance
        day_mean = np.nanmean(np.stack(sub_rads, axis=0), axis=0)
        
        is_diwali = d_fmt in festival_nights
        
        for city_name, c_info in MAJOR_CITIES.items():
            c_lat = c_info['lat']
            c_lon = c_info['lon']
            r_deg = c_info['radius_deg']
            
            # Grid slice
            r_start = int(round((lat_max - (c_lat + r_deg)) / res_deg))
            r_end = int(round((lat_max - (c_lat - r_deg)) / res_deg))
            c_start = int(round(((c_lon - r_deg) - lon_min) / res_deg))
            c_end = int(round(((c_lon + r_deg) - lon_min) / res_deg))
            
            sub_arr = day_mean[r_start:r_end, c_start:c_end]
            valid_arr = sub_arr[np.isfinite(sub_arr)]
            
            mean_val = float(np.mean(valid_arr)) if len(valid_arr) > 0 else np.nan
            max_val = float(np.max(valid_arr)) if len(valid_arr) > 0 else np.nan
            
            city_timeseries.append({
                "date": d_fmt,
                "city": city_name,
                "is_diwali_period": is_diwali,
                "mean_radiance_nW": mean_val,
                "max_radiance_nW": max_val,
                "valid_pixels": len(valid_arr)
            })
            
    df_ts = pd.DataFrame(city_timeseries)
    
    # Calculate baseline vs Diwali percentage change
    summary_records = []
    for city_name, grp in df_ts.groupby('city'):
        base_vals = grp[~grp['is_diwali_period']]['mean_radiance_nW'].dropna()
        diwali_vals = grp[grp['is_diwali_period']]['mean_radiance_nW'].dropna()
        
        l_base = float(base_vals.median()) if len(base_vals) > 0 else np.nan
        l_diwali = float(diwali_vals.mean()) if len(diwali_vals) > 0 else np.nan
        
        delta_l = l_diwali - l_base
        pct_change = (delta_l / (l_base + 1e-4)) * 100.0 if np.isfinite(l_base) else 0.0
        
        summary_records.append({
            "city": city_name,
            "baseline_median_nW": l_base,
            "diwali_mean_nW": l_diwali,
            "delta_radiance_nW": delta_l,
            "pct_change_diwali": pct_change
        })
        
    df_summary = pd.DataFrame(summary_records)
    out_csv = os.path.join(output_dir, "reports", "diwali_festival_impact.csv")
    os.makedirs(os.path.dirname(out_csv), exist_ok=True)
    df_summary.to_csv(out_csv, index=False)
    print(f"Diwali impact summary saved to {out_csv}")
    
    ts_csv = os.path.join(output_dir, "reports", "city_nightly_timeseries.csv")
    df_ts.to_csv(ts_csv, index=False)
    
    return df_summary
