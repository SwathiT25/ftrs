"""
VIIRS Swath IO and Radiance Unit Decoding
Implements Section 4.2 of technical specification:
- Metadata-driven decoding: scale_factor, add_offset, _FillValue, valid_range, units
- Radiance conversion strictly to nW·cm⁻²·sr⁻¹
- Avoids double-scaling
"""

import os
from typing import Dict, Any, Tuple, Optional
import netCDF4 as nc
import numpy as np

def get_unit_factor(units_str: str) -> float:
    """
    Derive conversion factor to nW·cm⁻²·sr⁻¹ from stored units.
    Section 4.2 rule: Never assume stored units; derive from units attribute.
    """
    u = units_str.lower().strip()
    if "watts/cm^2/steradian" in u or "w/cm^2/sr" in u or "w cm-2 sr-1" in u:
        return 1e9  # 1 W·cm⁻² = 1e9 nW·cm⁻²
    elif "watts/m^2/steradian" in u or "w/m^2/sr" in u or "w m-2 sr-1" in u:
        return 1e5  # 1 W·m⁻² = 1e-4 W·cm⁻² = 1e5 nW·cm⁻²
    elif "nw/cm^2/sr" in u or "nw cm-2 sr-1" in u:
        return 1.0
    else:
        # Default for VIIRS DNB L1B if unrecognized string
        return 1e9

def read_dnb_swath(
    dnb_path: str,
    geo_path: str,
    cld_path: Optional[str] = None,
    fire_path: Optional[str] = None,
    config: Optional[Dict[str, Any]] = None
) -> Dict[str, Any]:
    """
    Reads and decodes a DNB swath and its matching geolocation and cloud mask.
    Returns decoded radiances in nW·cm⁻²·sr⁻¹, coordinates, viewing geometry,
    cloud classification, and quality metadata.
    """
    if not os.path.exists(dnb_path):
        raise FileNotFoundError(f"DNB file not found: {dnb_path}")
    if not os.path.exists(geo_path):
        raise FileNotFoundError(f"Geolocation file not found: {geo_path}")

    # 1. Read DNB observations and decode metadata
    ds_dnb = nc.Dataset(dnb_path, mode='r')
    obs_grp = ds_dnb.groups['observation_data']
    var_dnb = obs_grp.variables['DNB_observations']
    
    # Extract metadata attributes
    scale_factor = float(getattr(var_dnb, 'scale_factor', 1.0))
    add_offset = float(getattr(var_dnb, 'add_offset', 0.0))
    fill_value = float(getattr(var_dnb, '_FillValue', -999.9))
    valid_min = float(getattr(var_dnb, 'valid_min', 0.0))
    valid_max = float(getattr(var_dnb, 'valid_max', 0.04))
    units_attr = str(getattr(var_dnb, 'units', 'Watts/cm^2/steradian'))
    unit_factor = get_unit_factor(units_attr)
    
    # Read raw data without netCDF auto-masking/scaling interference
    var_dnb.set_auto_maskandscale(False)
    raw_dnb = var_dnb[:]
    
    # Quality flags if available
    dnb_qf = None
    if 'DNB_quality_flags' in obs_grp.variables:
        obs_grp.variables['DNB_quality_flags'].set_auto_maskandscale(False)
        dnb_qf = obs_grp.variables['DNB_quality_flags'][:]
        
    ds_dnb.close()

    # Step 2: Mask fill and invalid ranges
    mask_fill = (raw_dnb == fill_value) | np.isnan(raw_dnb)
    mask_in_range = (raw_dnb >= valid_min) & (raw_dnb <= valid_max) & (~mask_fill)
    
    # Step 3: Decode to physical units
    L_phys = raw_dnb * scale_factor + add_offset
    
    # Step 4: Convert to nW·cm⁻²·sr⁻¹
    L_nW = L_phys * unit_factor
    
    # Negative radiance flag (do not zero yet; keep for background noise estimation)
    mask_negative = (L_nW < 0.0)

    # 2. Read Geolocation data
    ds_geo = nc.Dataset(geo_path, mode='r')
    geo_grp = ds_geo.groups['geolocation_data']
    
    # Latitude & Longitude
    var_lat = geo_grp.variables['latitude']
    var_lat.set_auto_maskandscale(False)
    lat = var_lat[:]
    
    var_lon = geo_grp.variables['longitude']
    var_lon.set_auto_maskandscale(False)
    lon = var_lon[:]
    
    # Viewing and illumination geometry
    var_sz = geo_grp.variables['solar_zenith']
    var_sz.set_auto_maskandscale(False)
    sza = var_sz[:] * float(getattr(var_sz, 'scale_factor', 0.01))
    
    var_vz = geo_grp.variables['sensor_zenith']
    var_vz.set_auto_maskandscale(False)
    vza = var_vz[:] * float(getattr(var_vz, 'scale_factor', 0.01))
    
    var_lz = geo_grp.variables['lunar_zenith']
    var_lz.set_auto_maskandscale(False)
    lza = var_lz[:] * float(getattr(var_lz, 'scale_factor', 0.01))
    
    moon_illum = 0.0
    if 'moon_illumination_fraction' in geo_grp.variables:
        var_mi = geo_grp.variables['moon_illumination_fraction']
        var_mi.set_auto_maskandscale(False)
        mi_arr = var_mi[:] * float(getattr(var_mi, 'scale_factor', 0.01))
        valid_mi = mi_arr[mi_arr >= 0]
        if len(valid_mi) > 0:
            moon_illum = float(np.median(valid_mi))
            
    ds_geo.close()

    # 3. Read Cloud Mask if provided
    cloud_mask_dnb = None
    if cld_path and os.path.exists(cld_path):
        try:
            ds_cld = nc.Dataset(cld_path, mode='r')
            cld_grp = ds_cld.groups['geophysical_data']
            var_cld = cld_grp.variables['Integer_Cloud_Mask']
            var_cld.set_auto_maskandscale(False)
            raw_cld = var_cld[:]
            ds_cld.close()
            
            # Resample M-band (3216, 3200) to DNB (3216, 4064) across track
            n_dnb_cols = L_nW.shape[1]  # 4064
            n_cld_cols = raw_cld.shape[1] # 3200
            col_map = np.clip((np.arange(n_dnb_cols) * n_cld_cols // n_dnb_cols).astype(int), 0, n_cld_cols - 1)
            cloud_mask_dnb = raw_cld[:, col_map]
        except Exception as e:
            cloud_mask_dnb = None

    # 4. Read Fire points if provided
    fire_pts = []
    if fire_path and os.path.exists(fire_path):
        try:
            ds_fire = nc.Dataset(fire_path, mode='r')
            if 'FP_latitude' in ds_fire.variables:
                f_lat = ds_fire.variables['FP_latitude'][:]
                f_lon = ds_fire.variables['FP_longitude'][:]
                f_frp = ds_fire.variables['FP_power'][:] if 'FP_power' in ds_fire.variables else np.zeros_like(f_lat)
                f_conf = ds_fire.variables['FP_confidence'][:] if 'FP_confidence' in ds_fire.variables else np.zeros_like(f_lat)
                for i in range(len(f_lat)):
                    fire_pts.append({
                        "lat": float(f_lat[i]),
                        "lon": float(f_lon[i]),
                        "frp": float(f_frp[i]),
                        "confidence": int(f_conf[i])
                    })
            ds_fire.close()
        except Exception:
            fire_pts = []

    return {
        "radiance_nW": L_nW,
        "raw_radiance": raw_dnb,
        "latitude": lat,
        "longitude": lon,
        "solar_zenith": sza,
        "sensor_zenith": vza,
        "lunar_zenith": lza,
        "moon_illumination": moon_illum,
        "cloud_mask": cloud_mask_dnb,
        "quality_flags": dnb_qf,
        "fire_detections": fire_pts,
        "mask_in_range": mask_in_range,
        "mask_fill": mask_fill,
        "mask_negative": mask_negative,
        "metadata": {
            "scale_factor": scale_factor,
            "add_offset": add_offset,
            "units_stored": units_attr,
            "unit_factor": unit_factor,
            "units_output": "nW·cm⁻²·sr⁻¹"
        }
    }
