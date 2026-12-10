"""
Nightly Swath Preprocessing and Gridding Pipeline
Implements Section 4.1 to 4.11 and Section 25.4:
- Decodes radiance to nW·cm⁻²·sr⁻¹
- Filters: solar (SZA > 108°), lunar (Option A), view angle (|VZA| < 60°), cloud (Integer mask + buffer), fire
- Resamples to 15 arc-second EPSG:4326 grid
- Preserves NOAA-20 and NOAA-21 as separate products with distinct timestamps
- Collects paired-look stable pixel observations for intercalibration
- Logs QA filter rejections
"""

import os
import json
from typing import Dict, Any, List, Tuple
import numpy as np
import pandas as pd
import yaml

from viirs_india.io.read_viirs import read_dnb_swath
from viirs_india.preprocess.filters import apply_all_filters
from viirs_india.preprocess.grid import IndiaGrid

def process_single_night_satellite(
    manifest_rows: pd.DataFrame,
    grid: IndiaGrid,
    config: Dict[str, Any]
) -> Tuple[np.ndarray, np.ndarray, Dict[str, Any], List[Dict[str, Any]]]:
    """
    Processes all granules for one satellite on one night over India.
    Returns:
        composite_rad: (n_rows, n_cols) float32 array in nW·cm⁻²·sr⁻¹
        composite_count: (n_rows, n_cols) int16 array of contributing observations
        qa_summary: aggregated QA filter rejection counts
        all_fire_detections: list of active fire detection records
    """
    n_rows, n_cols = grid.n_rows, grid.n_cols
    total_sum_rad = np.zeros((n_rows, n_cols), dtype=np.float64)
    total_counts = np.zeros((n_rows, n_cols), dtype=np.int32)
    
    qa_summary = {
        "granules_processed": len(manifest_rows),
        "total_domain_pixels": 0,
        "rejected_fill_invalid": 0,
        "rejected_solar": 0,
        "rejected_lunar": 0,
        "rejected_view_angle": 0,
        "rejected_cloud": 0,
        "rejected_fire": 0,
        "surviving_clean_pixels": 0
    }
    
    all_fire_detections = []
    
    for _, row in manifest_rows.iterrows():
        dnb_path = row['dnb_path']
        geo_path = row['geo_path']
        cld_path = row['cld_path'] if pd.notna(row['cld_path']) and row['cld_path'] else None
        fire_path = row['fire_path'] if pd.notna(row['fire_path']) and row['fire_path'] else None
        
        try:
            swath = read_dnb_swath(dnb_path, geo_path, cld_path, fire_path, config)
            clean_mask, q_counts = apply_all_filters(swath, config)
            
            # Aggregate QA counts
            for k in q_counts:
                if k in qa_summary:
                    qa_summary[k] += q_counts[k]
                    
            if swath['fire_detections']:
                all_fire_detections.extend(swath['fire_detections'])
                
            # Direct in-place accumulation onto the regional grid
            grid.accumulate_swath(
                total_sum_rad, total_counts,
                swath['latitude'], swath['longitude'],
                swath['radiance_nW'], clean_mask
            )
            
        except Exception as e:
            print(f"Error processing granule {row['key']}: {e}")
            
    composite_rad = np.full((n_rows, n_cols), np.nan, dtype=np.float32)
    valid_cells = total_counts > 0
    composite_rad[valid_cells] = (total_sum_rad[valid_cells] / total_counts[valid_cells]).astype(np.float32)
    
    return composite_rad, total_counts.astype(np.int16), qa_summary, all_fire_detections

def run_all_nights(config: Dict[str, Any], manifest_df: pd.DataFrame):
    grid = IndiaGrid(config)
    output_dir = config['paths']['output_dir']
    nightly_out = os.path.join(output_dir, 'nightly')
    qa_out = os.path.join(output_dir, 'qa')
    os.makedirs(nightly_out, exist_ok=True)
    os.makedirs(qa_out, exist_ok=True)
    
    india_night = manifest_df[manifest_df['overlaps_india'] & manifest_df['is_night']].copy()
    dates = sorted(india_night['date'].unique())
    
    nightly_catalogue = []
    paired_observations = []
    all_fires = []
    
    print(f"Processing {len(dates)} nights across NOAA-20 and NOAA-21...")
    
    for date_str in dates:
        print(f"\n--- Processing Night {date_str} ---")
        day_rows = india_night[india_night['date'] == date_str]
        
        rad_by_sat = {}
        
        for sat in ['noaa20', 'noaa21']:
            sat_rows = day_rows[day_rows['satellite'] == sat]
            if len(sat_rows) == 0:
                print(f"  {sat.upper()}: No granules")
                continue
                
            print(f"  {sat.upper()}: {len(sat_rows)} granules...")
            comp_rad, comp_cnt, qa_res, fires = process_single_night_satellite(sat_rows, grid, config)
            rad_by_sat[sat] = comp_rad
            
            all_fires.extend(fires)
            
            # Save GeoTIFF
            yyyy, mm = date_str.split('-')[:2]
            dest_dir = os.path.join(nightly_out, yyyy, mm)
            os.makedirs(dest_dir, exist_ok=True)
            
            clean_date = date_str.replace('-', '')
            out_tif = os.path.join(dest_dir, f"vnl_{sat}_{clean_date}_radiance.tif")
            
            meta = {
                "date": date_str,
                "satellite": sat,
                "units": "nW·cm⁻²·sr⁻¹",
                "granules_count": len(sat_rows),
                "clean_pixels": qa_res['surviving_clean_pixels']
            }
            grid.save_geotiff(comp_rad, out_tif, metadata=meta)
            
            # Save QA log
            qa_json = os.path.join(qa_out, f"qa_{sat}_{clean_date}.json")
            with open(qa_json, 'w') as f_qa:
                json.dump(qa_res, f_qa, indent=2)
                
            # Log catalogue row
            valid_px = int(np.sum(np.isfinite(comp_rad)))
            mean_rad = float(np.nanmean(comp_rad)) if valid_px > 0 else 0.0
            
            nightly_catalogue.append({
                "date": date_str,
                "satellite": sat,
                "granules": len(sat_rows),
                "valid_cells": valid_px,
                "mean_radiance_nW": mean_rad,
                "output_tif": out_tif,
                "qa_json": qa_json
            })
            
        # If both sensors have observations on this night, collect paired stable pixels for intercalibration
        if 'noaa20' in rad_by_sat and 'noaa21' in rad_by_sat:
            r20 = rad_by_sat['noaa20']
            r21 = rad_by_sat['noaa21']
            
            # Stable lit selection: lit pixels outside extreme flares (1 to 500 nW)
            both_valid = np.isfinite(r20) & np.isfinite(r21) & (r20 >= 1.0) & (r20 <= 500.0) & (r21 >= 1.0) & (r21 <= 500.0)
            if np.any(both_valid):
                idx = np.where(both_valid)
                # Sample up to 50,000 pixels per night to bound memory
                n_both = len(idx[0])
                sample_size = min(50000, n_both)
                sample_idx = np.random.choice(n_both, sample_size, replace=False)
                
                s_r20 = r20[idx[0][sample_idx], idx[1][sample_idx]]
                s_r21 = r21[idx[0][sample_idx], idx[1][sample_idx]]
                
                for x, y in zip(s_r20, s_r21):
                    paired_observations.append({
                        "date": date_str,
                        "L_N20": float(x),
                        "L_N21": float(y)
                    })
                    
    # Save catalogue and paired observations
    cat_df = pd.DataFrame(nightly_catalogue)
    cat_csv = os.path.join(output_dir, "nightly_catalogue.csv")
    cat_df.to_csv(cat_csv, index=False)
    print(f"\nNightly catalogue written to {cat_csv}")
    
    paired_df = pd.DataFrame(paired_observations)
    paired_csv = os.path.join(output_dir, "paired_observations.csv")
    paired_df.to_csv(paired_csv, index=False)
    print(f"Paired observations written to {paired_csv} ({len(paired_df)} sample pairs)")
    
    if all_fires:
        fire_df = pd.DataFrame(all_fires).drop_duplicates()
        fire_csv = os.path.join(output_dir, "active_fire_detections.csv")
        fire_df.to_csv(fire_csv, index=False)
        print(f"Active fire detections written to {fire_csv} ({len(fire_df)} detections)")
        
    return cat_df, paired_df
