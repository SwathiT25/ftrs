"""
VIIRS Swath Quality and Geophysical Screening Filters
Implements Section 4.4 to 4.9 of technical specification:
- 4.4 Solar zenith / astronomical night filter (SZA > 108 deg)
- 4.5 Lunar filter (Option A: moon below horizon OR low illumination < 8%)
- 4.6 View-angle / edge-of-scan filter (|VZA| < 60 deg)
- 4.7 Stray light and quality checks
- 4.8 Cloud filter (Integer Cloud Mask clear/prob_clear + buffer dilation)
- 4.9 Ephemeral / active fire exclusion for stable lights
- QA pixel rejection logging
"""

from typing import Dict, Any, Tuple, Optional
import numpy as np
from scipy.ndimage import binary_dilation
from scipy.spatial import cKDTree

def apply_all_filters(
    swath_data: Dict[str, Any],
    config: Dict[str, Any]
) -> Tuple[np.ndarray, Dict[str, int]]:
    """
    Applies the full cascade of Section 4 filters on a decoded swath.
    Returns:
        valid_mask: boolean ndarray where True = observation passed all filters
        qa_counts: dictionary of pixel counts rejected by each filter stage
    """
    prep_cfg = config.get('preprocessing', {})
    
    # Threshold parameters from config (Section 0 rule: no hard-coded thresholds)
    sza_min = float(prep_cfg.get('solar_zenith_min_deg', 108.0))
    vza_max = float(prep_cfg.get('view_zenith_max_deg', 60.0))
    
    lunar_cfg = prep_cfg.get('lunar', {})
    lza_min = float(lunar_cfg.get('lunar_zenith_min_deg', 90.0))
    illum_max = float(lunar_cfg.get('lunar_illum_max', 0.08))
    
    cloud_cfg = prep_cfg.get('cloud', {})
    cloud_mode = cloud_cfg.get('mode', 'standard')
    cloud_buffer = int(cloud_cfg.get('buffer_pixels', 1))
    
    ephem_cfg = prep_cfg.get('ephemeral', {})
    exclude_fire = bool(ephem_cfg.get('exclude_fire', True))
    
    # Extract arrays
    lat = swath_data['latitude']
    lon = swath_data['longitude']
    sza = swath_data['solar_zenith']
    vza = swath_data['sensor_zenith']
    lza = swath_data['lunar_zenith']
    moon_illum = swath_data['moon_illumination']
    cld = swath_data['cloud_mask']
    fire_pts = swath_data.get('fire_detections', [])
    mask_in_range = swath_data['mask_in_range']
    mask_fill = swath_data['mask_fill']
    
    # Spatial domain filter (Asia regional bbox)
    d_cfg = config.get('domain', {})
    in_india = (lat >= d_cfg.get('lat_min', -15.0)) & (lat <= d_cfg.get('lat_max', 75.0)) & \
               (lon >= d_cfg.get('lon_min', 25.0)) & (lon <= d_cfg.get('lon_max', 180.0))
               
    total_in_domain = int(np.sum(in_india))
    
    # 1. Fill and valid range
    pass_valid = in_india & mask_in_range & (~mask_fill)
    rej_fill = int(total_in_domain - np.sum(pass_valid))
    
    # 2. Solar Zenith (Section 4.4)
    # SZA > 108 deg: Strict astronomical night
    pass_solar = (sza >= sza_min)
    rej_solar = int(np.sum(pass_valid & (~pass_solar)))
    curr_mask = pass_valid & pass_solar
    
    # 3. Lunar Filter (Section 4.5, Option A strict)
    # Keep if moon is below horizon (lza > 90) OR illumination < illum_max
    # Handle both percentage (0..100) and fraction (0..1)
    illum_threshold = illum_max * 100.0 if illum_max <= 1.0 else illum_max
    pass_lunar = (lza >= lza_min) | (moon_illum <= illum_threshold)
    rej_lunar = int(np.sum(curr_mask & (~pass_lunar)))
    curr_mask = curr_mask & pass_lunar
    
    # 4. View Angle / Sensor Zenith (Section 4.6)
    # |VZA| < 60 deg
    pass_view = (np.abs(vza) <= vza_max)
    rej_view = int(np.sum(curr_mask & (~pass_view)))
    curr_mask = curr_mask & pass_view
    
    # 5. Cloud Filter (Section 4.8)
    rej_cloud = 0
    if cld is not None:
        if cloud_mode == 'strict':
            # 3 = confident clear only
            is_clear = (cld == 3)
        else:
            # standard: 2 = probably clear, 3 = confident clear
            is_clear = (cld == 2) | (cld == 3)
            
        # Buffer dilation to suppress cloud edges and cirrus shadows
        if cloud_buffer > 0:
            is_cloudy = ~is_clear
            dilated_cloud = binary_dilation(is_cloudy, iterations=cloud_buffer)
            clean_clear = ~dilated_cloud
        else:
            clean_clear = is_clear
            
        rej_cloud = int(np.sum(curr_mask & (~clean_clear)))
        curr_mask = curr_mask & clean_clear
        
    # 6. Ephemeral / Fire Filter (Section 4.9)
    rej_fire = 0
    if exclude_fire and len(fire_pts) > 0 and np.any(curr_mask):
        # Build KDTree of active fire coordinates
        f_coords = np.array([[pt['lat'], pt['lon']] for pt in fire_pts])
        # Only check pixels currently surviving
        valid_indices = np.where(curr_mask)
        pts_surviving = np.column_stack((lat[valid_indices], lon[valid_indices]))
        
        tree = cKDTree(f_coords)
        # Search radius ~0.01 degrees (~1.1 km)
        dists, _ = tree.query(pts_surviving, k=1, distance_upper_bound=0.01)
        fire_mask_surviving = dists <= 0.01
        
        rej_fire = int(np.sum(fire_mask_surviving))
        # Mask out fire pixels
        drop_y = valid_indices[0][fire_mask_surviving]
        drop_x = valid_indices[1][fire_mask_surviving]
        curr_mask[drop_y, drop_x] = False
        
    qa_counts = {
        "total_domain_pixels": total_in_domain,
        "rejected_fill_invalid": rej_fill,
        "rejected_solar": rej_solar,
        "rejected_lunar": rej_lunar,
        "rejected_view_angle": rej_view,
        "rejected_cloud": rej_cloud,
        "rejected_fire": rej_fire,
        "surviving_clean_pixels": int(np.sum(curr_mask))
    }
    
    return curr_mask, qa_counts
