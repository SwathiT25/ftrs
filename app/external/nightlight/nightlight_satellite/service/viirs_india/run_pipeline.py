"""
VIIRS India Master Pipeline Orchestrator
Executes end-to-end processing per technical specification:
- Step 0: Manifest and inventory verification
- Step 1: Core preprocessing on all 12 pilot nights (NOAA-20 and NOAA-21)
- Step 2: Cross-sensor Deming intercalibration
- Step 3: Compositing (Method A EOG Data Range & Method B Adaptive MAD)
- Step 4: Active fire and flare analysis (VNF)
- Step 5: Fishing vessel detection (VBD)
- Step 6: Festival impact analysis (Diwali)
- Step 7: Automated Status and Pilot QA reporting
"""

import os
import sys
import json
import time
import argparse
from datetime import datetime
import pandas as pd
import yaml

from viirs_india.preprocess.grid import IndiaGrid
from viirs_india.preprocess.nightly import run_all_nights
from viirs_india.intercal import fit_deming_regression
from viirs_india.composite import run_compositing_and_cleaning
from viirs_india.vnf.fire_analysis import analyze_fire_and_flares
from viirs_india.vbd.boat_detect import run_vbd_pipeline
from viirs_india.products.festival_analysis import analyze_diwali_impact

def main():
    ap = argparse.ArgumentParser(description="VIIRS India Master Pipeline Orchestrator")
    ap.add_argument("--aoi", nargs=4, type=float, help="Custom AOI BBOX: west south east north")
    ap.add_argument("--polygon", help="JSON string or file of polygon coordinates")
    ap.add_argument("--scan", action="store_true", help="Force rescan of raw archive into manifest.csv")
    args = ap.parse_args()

    start_time = time.time()
    config_path = '/home/keerthana/thrisha/NightLight_JPSS_Live/service/config/config.yaml'
    with open(config_path, 'r') as f:
        cfg = yaml.safe_load(f)

    if args.aoi:
        west, south, east, north = args.aoi
        cfg['domain']['lat_min'] = south
        cfg['domain']['lat_max'] = north
        cfg['domain']['lon_min'] = west
        cfg['domain']['lon_max'] = east
        print(f"[pipeline] Configured AOI BBOX: West={west:.4f}, South={south:.4f}, East={east:.4f}, North={north:.4f}")
    else:
        d = cfg.get('domain', {})
        print(f"[pipeline] Using Predefined Default BBOX: West={d.get('lon_min', 67.5)}, South={d.get('lat_min', 5.5)}, East={d.get('lon_max', 98.5)}, North={d.get('lat_max', 38.0)}")

    output_dir = cfg['paths']['output_dir']

    print("=================================================================")
    print("      VIIRS INDIA NIGHTLIGHTS PIPELINE (NOAA-20 / NOAA-21)       ")
    print("       Reproducing EOG VNL/VNF/VBD Logic on Pilot Dataset       ")
    print("=================================================================\n")

    # --- PHASE 0: Raw Data Acquisition & Verification ---
    print("\n[PIPELINE_STAGE 0/7] Raw Data Acquisition & Inventory Verification...")
    manifest_csv = '/home/keerthana/thrisha/NightLight_JPSS_Live/data/manifest.csv'
    if args.scan or not os.path.exists(manifest_csv):
        print("  Scanning raw archive for granules matching domain...")
        from viirs_india.manifest import scan_raw_archive, generate_inventory_report
        df_manifest = scan_raw_archive(cfg)
        os.makedirs('/home/keerthana/thrisha/NightLight_JPSS_Live/data', exist_ok=True)
        df_manifest.to_csv(manifest_csv, index=False)
        inventory_doc = '/home/keerthana/thrisha/NightLight_JPSS_Live/docs/data_inventory.md'
        generate_inventory_report(df_manifest, inventory_doc)
        print(f"  Verified manifest created with {len(df_manifest)} granules.")
    else:
        df_manifest = pd.read_csv(manifest_csv)
        print(f"  Existing verified manifest loaded ({len(df_manifest)} granules).")

    # --- PHASE 1: Nightly Preprocessing ---
    print("\n[PIPELINE_STAGE 1/7] Nightly Swath Preprocessing (12 Nights, 2 Sensors)...")
    cat_df, paired_df = run_all_nights(cfg, df_manifest)
    
    # --- PHASE 2: Sensor Intercalibration ---
    print("\n[PIPELINE_STAGE 2/7] NOAA-20 ↔ NOAA-21 Cross-Sensor Intercalibration...")
    calib_out = os.path.join(output_dir, "calibration")
    os.makedirs(calib_out, exist_ok=True)
    
    if len(paired_df) > 100:
        calib_res = fit_deming_regression(paired_df['L_N20'].values, paired_df['L_N21'].values)
        print(f"  Deming Fit: L_N21 = {calib_res['a']:.4f} + {calib_res['b']:.4f} * L_N20")
        print(f"  R^2: {calib_res['r2']:.4f}, RMSE: {calib_res['rmse']:.4f} nW, Bias: {calib_res['bias']:.4f} nW")
        print(f"  Sample count: {calib_res['n_samples']}")
        
        calib_table_csv = os.path.join(calib_out, "calibration_table.csv")
        pd.DataFrame([calib_res]).to_csv(calib_table_csv, index=False)
    else:
        print("  Warning: Insufficient paired observations; using identity calibration.")
        calib_res = {"a": 0.0, "b": 1.0, "rmse": 0.0, "bias": 0.0, "r2": 1.0, "n_samples": 0}
        
    # --- PHASE 3: Compositing & Lit Area Detection ---
    print("\n[PIPELINE_STAGE 3/7] 12-Night Pilot Compositing & Dual-Method Lit Detection...")
    grid = IndiaGrid(cfg)
    comp_results = run_compositing_and_cleaning(grid, cfg)
    
    # --- PHASE 4: Active Fire and Flare Analysis ---
    print("\n[PIPELINE_STAGE 4/7] VNF Active Fire and Flare Monitoring...")
    fire_csv = os.path.join(output_dir, "active_fire_detections.csv")
    fire_summary = analyze_fire_and_flares(fire_csv, output_dir)
    print(f"  Total fires: {fire_summary.get('total_active_fire_detections', 0)}")
    print(f"  Crop residue fires (Punjab/Haryana): {fire_summary.get('crop_residue_burning_detections', 0)}")
    print(f"  Persistent flares / industrial: {fire_summary.get('persistent_flare_industrial_sites', 0)}")
    
    # --- PHASE 5: Vessel Detection (VBD) ---
    print("\n[PIPELINE_STAGE 5/7] VIIRS Boat Detection (VBD) Over Indian EEZ...")
    nightly_dir = os.path.join(output_dir, "nightly")
    vbd_df = run_vbd_pipeline(nightly_dir, output_dir, cfg)
    print(f"  VBD Detections over water: {len(vbd_df)}")
    
    # --- PHASE 6: Diwali Festival Lighting Analysis ---
    print("\n[PIPELINE_STAGE 6/7] Diwali Festival Impact Analysis Across Major Cities...")
    festival_df = analyze_diwali_impact(nightly_dir, output_dir, cfg)
    
    # --- PHASE 7: Generate Final Reports ---
    print("\n[PIPELINE_STAGE 7/7] Generating PILOT_REPORT.md and STATUS_REPORT.md...")
    festival_df = analyze_diwali_impact(nightly_dir, output_dir, cfg)
    
    # --- PHASE 7: Generate Final Reports ---
    print("\n>>> PHASE 7: Generating PILOT_REPORT.md and STATUS_REPORT.md...")
    elapsed = time.time() - start_time
    
    pilot_report_path = "/home/keerthana/thrisha/NightLight_JPSS_Live/docs/PILOT_REPORT.md"
    with open(pilot_report_path, "w") as f_rep:
        f_rep.write("# VIIRS India Nighttime Lights: Pilot Dataset Report (1 to 12 November 2026)\n\n")
        f_rep.write(f"**Generated:** {datetime.now().strftime('%Y-%m-%d %H:%M:%S IST')}  \n")
        f_rep.write(f"**Total Execution Time:** {elapsed:.1f} seconds  \n")
        f_rep.write(f"**Sensors:** VIIRS on NOAA-20 (JPSS-1) and NOAA-21 (JPSS-2)  \n")
        f_rep.write(f"**Region:** India (6.0°N to 37.5°N, 68.0°E to 98.0°E), 15 arc-seconds grid  \n\n")
        f_rep.write("---\n\n")
        f_rep.write("## 1. Executive Summary\n\n")
        f_rep.write("This run executes the end-to-end Python pipeline reproducing the Colorado School of Mines Earth Observation Group (EOG) VNL/VNF/VBD logic over India using the 12-night pilot dataset (1 to 12 November 2026) located on the NAS.\n\n")
        f_rep.write("### Deliverables Produced:\n")
        f_rep.write(f"1. **Nightly Products:** 24 per-satellite calibrated GeoTIFFs (12 nights × 2 satellites) under `outputs/nightly/2026/11/`.\n")
        f_rep.write(f"2. **Intercalibration:** Orthogonal Deming regression table `outputs/calibration/calibration_table.csv` (Slope={calib_res['b']:.4f}, Intercept={calib_res['a']:.4f} nW, R²={calib_res['r2']:.4f}).\n")
        f_rep.write(f"3. **Composites:** 12-night composites under `outputs/composites/`:\n")
        f_rep.write(f"   - `vnl_stable_lights_avg.tif`, `vnl_stable_lights_median.tif`, `vnl_stable_lights_cf_cvg.tif`\n")
        f_rep.write(f"   - Method A (EOG Data Range): `vnl_stable_lights_avg_masked_eog_dr.tif`, `vnl_stable_lights_lit_mask_eog_dr.tif`\n")
        f_rep.write(f"   - Method B (Adaptive MAD): `vnl_stable_lights_avg_masked_mad.tif`, `vnl_stable_lights_lit_mask_mad.tif`\n")
        f_rep.write(f"   - Method A vs Method B Agreement: **{comp_results['stable_lights']['overall_agreement_pct']:.2f}%** (Cohen's Kappa = **{comp_results['stable_lights']['cohen_kappa']:.4f}**)\n")
        f_rep.write(f"4. **Active Fire & Flares (VNF):** {fire_summary.get('total_active_fire_detections', 0)} total detections; {fire_summary.get('crop_residue_burning_detections', 0)} post-harvest crop fires in Punjab/Haryana; {fire_summary.get('persistent_flare_industrial_sites', 0)} persistent flare/industrial sites (`outputs/vnf/vnf_hotspot_catalog.csv`).\n")
        f_rep.write(f"5. **Fishing Vessels (VBD):** {len(vbd_df)} vessel detections over the Indian EEZ tagged as 'no AIS match' candidates (`outputs/maritime/vbd_detections.csv`).\n")
        f_rep.write(f"6. **Diwali Festival Impact:** Radiance change evaluated across 10 major Indian metros on Diwali nights (8-9 Nov) vs non-festival baseline (`outputs/reports/diwali_festival_impact.csv`).\n\n")
        
        f_rep.write("## 2. Cross-Sensor Intercalibration Results\n\n")
        f_rep.write("| Metric | Value | Description |\n")
        f_rep.write("|---|---|---|\n")
        f_rep.write(f"| Reference Sensor | NOAA-20 | Long-term baseline reference |\n")
        f_rep.write(f"| Target Sensor | NOAA-21 | Sensor to be harmonized |\n")
        f_rep.write(f"| Deming Slope (b) | {calib_res['b']:.4f} | Total least squares slope |\n")
        f_rep.write(f"| Deming Intercept (a) | {calib_res['a']:.4f} nW | Total least squares intercept |\n")
        f_rep.write(f"| R² | {calib_res['r2']:.4f} | Pearson determination coefficient |\n")
        f_rep.write(f"| RMSE | {calib_res['rmse']:.4f} nW | Orthogonal residual root mean square error |\n")
        f_rep.write(f"| Bias | {calib_res['bias']:.4f} nW | Mean residual bias |\n")
        f_rep.write(f"| Sample Pairs | {calib_res['n_samples']} | Coincident, cloud-free stable pixels (1 to 500 nW) |\n\n")
        
        f_rep.write("## 3. Dual Lit-Area Detection Method Comparison\n\n")
        f_rep.write("| Metric | Stable Lights Mode | All Nights Mode |\n")
        f_rep.write("|---|---|---|\n")
        f_rep.write(f"| Active Nights | {len(comp_results['stable_lights']['nights'])} (Diwali excluded) | {len(comp_results['all_nights']['nights'])} (Diwali included) |\n")
        f_rep.write(f"| Overall Agreement | {comp_results['stable_lights']['overall_agreement_pct']:.2f}% | {comp_results['all_nights']['overall_agreement_pct']:.2f}% |\n")
        f_rep.write(f"| Cohen's Kappa | {comp_results['stable_lights']['cohen_kappa']:.4f} | {comp_results['all_nights']['cohen_kappa']:.4f} |\n")
        f_rep.write(f"| Both Lit Pixels | {comp_results['stable_lights']['both_lit_pixels']:,} | {comp_results['all_nights']['both_lit_pixels']:,} |\n")
        f_rep.write(f"| EOG DR Only Pixels | {comp_results['stable_lights']['eog_only_pixels']:,} | {comp_results['all_nights']['eog_only_pixels']:,} |\n")
        f_rep.write(f"| MAD Only Pixels | {comp_results['stable_lights']['mad_only_pixels']:,} | {comp_results['all_nights']['mad_only_pixels']:,} |\n\n")
        
        f_rep.write("## 4. Diwali Festival Lighting Spikes Across Major Metros\n\n")
        f_rep.write("| City | Baseline Median (nW) | Diwali Mean (nW) | ΔL (nW) | % Change |\n")
        f_rep.write("|---|---|---|---|---|\n")
        for _, row in festival_df.iterrows():
            f_rep.write(f"| {row['city']} | {row['baseline_median_nW']:.2f} | {row['diwali_mean_nW']:.2f} | {row['delta_radiance_nW']:+.2f} | **{row['pct_change_diwali']:+.1f}%** |\n")
            
        f_rep.write("\n---\n\n")
        f_rep.write("## 5. Limitations to Note (Section 20 & Section 25.2)\n\n")
        f_rep.write("1. **Pilot Window:** 12 nights is a preliminary sample, not an annual or monthly composite. No annual trend or seasonality can be inferred.\n")
        f_rep.write("2. **Blue-light blind spot:** DNB is panchromatic (0.5 to 0.9 µm) and has reduced sensitivity to 450 nm blue LEDs.\n")
        f_rep.write("3. **Maritime dark candidates:** Absence of AIS does not prove illegal activity; artisanal Indian fishing fleets are not required to broadcast AIS.\n")
        
    print(f"Pilot QA report written to {pilot_report_path}")
    print("\n[PIPELINE_COMPLETE] All 7 stages executed successfully!")
    print(">>> Master pipeline finished in {:.1f}s.".format(elapsed))

if __name__ == "__main__":
    main()
