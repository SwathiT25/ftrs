"""
VIIRS Nightfire (VNF) and Active Fire Monitoring Engine
Implements Section 13 and Section 25.5 of technical specification:
- Active fire detections from VJ114IMG/VJ214IMG 375m product
- Segregation: Crop-residue burning (Punjab/Haryana/UP) vs persistent industrial/gas flares
- Persistence and radiative power tracking across the 12-night pilot window
- Hotspots catalogue and spatial summary
"""

from typing import Dict, Any, List
import os
import numpy as np
import pandas as pd

def analyze_fire_and_flares(
    fire_records_csv: str,
    output_dir: str
) -> Dict[str, Any]:
    if not os.path.exists(fire_records_csv):
        return {"error": "Fire detections file not found"}
        
    df = pd.read_csv(fire_records_csv)
    if len(df) == 0:
        return {"total_detections": 0, "status": "No fires detected"}
        
    # Crop residue burning zone: Punjab, Haryana, Western UP
    # Lat: [28.0, 32.5], Lon: [74.0, 78.5]
    is_crop_burning = (
        (df['lat'] >= 28.0) & (df['lat'] <= 32.5) &
        (df['lon'] >= 74.0) & (df['lon'] <= 78.5)
    )
    df['category'] = np.where(is_crop_burning, 'crop_residue_burning', 'general_combustion')
    
    # Cluster close detections (~0.01 deg / 1 km grid) to evaluate persistence across the 12 nights
    df['grid_lat'] = np.round(df['lat'], 2)
    df['grid_lon'] = np.round(df['lon'], 2)
    
    clusters = df.groupby(['grid_lat', 'grid_lon']).agg(
        detections_count=('frp', 'count'),
        mean_frp=('frp', 'mean'),
        max_frp=('frp', 'max'),
        category=('category', 'first')
    ).reset_index()
    
    # Persistent hot sources (detected on >= 3 separate nights) -> Gas flares / Industrial
    clusters['is_persistent_flare'] = clusters['detections_count'] >= 3
    clusters['site_type'] = np.where(
        clusters['is_persistent_flare'], 'industrial_or_gas_flare',
        clusters['category']
    )
    
    # Save hotspot catalog
    vnf_out = os.path.join(output_dir, "vnf")
    os.makedirs(vnf_out, exist_ok=True)
    
    cat_csv = os.path.join(vnf_out, "vnf_hotspot_catalog.csv")
    clusters.to_csv(cat_csv, index=False)
    
    summary = {
        "total_active_fire_detections": len(df),
        "crop_residue_burning_detections": int(np.sum(is_crop_burning)),
        "persistent_flare_industrial_sites": int(np.sum(clusters['is_persistent_flare'])),
        "unique_hotspot_locations": len(clusters),
        "catalog_path": cat_csv
    }
    
    return summary
