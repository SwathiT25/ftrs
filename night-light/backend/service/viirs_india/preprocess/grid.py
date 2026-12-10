"""
VIIRS India 15 Arc-Second Gridding Engine
Implements Section 4.10 of technical specification:
- EPSG:4326 regular 15 arc-second grid (1/240 deg)
- Swath pixel center aggregation without bilinear smearing
- Cell contributing observation counting
- Export to Cloud-Optimized GeoTIFF with full metadata
"""

from typing import Dict, Any, Tuple
import numpy as np
import rasterio
from rasterio.transform import from_bounds

class IndiaGrid:
    def __init__(self, config: Dict[str, Any]):
        d_cfg = config.get('domain', {})
        self.lat_min = float(d_cfg.get('lat_min', 5.5))
        self.lat_max = float(d_cfg.get('lat_max', 38.0))
        self.lon_min = float(d_cfg.get('lon_min', 67.5))
        self.lon_max = float(d_cfg.get('lon_max', 98.5))
        
        g_cfg = config.get('preprocessing', {}).get('grid', {})
        self.res_deg = float(g_cfg.get('res_deg', 1.0 / 240.0))
        
        self.n_rows = int(round((self.lat_max - self.lat_min) / self.res_deg))
        self.n_cols = int(round((self.lon_max - self.lon_min) / self.res_deg))
        
        self.transform = from_bounds(
            self.lon_min, self.lat_min, self.lon_max, self.lat_max,
            self.n_cols, self.n_rows
        )
        self.crs = "EPSG:4326"
        
    def resample_swath(
        self,
        lat: np.ndarray,
        lon: np.ndarray,
        radiance: np.ndarray,
        vza: np.ndarray,
        valid_mask: np.ndarray
    ) -> Tuple[np.ndarray, np.ndarray, np.ndarray]:
        """
        Aggregates valid swath observations onto the 15 arc-second grid.
        Returns:
            grid_rad: float32 array (n_rows, n_cols) with mean radiance in nW·cm⁻²·sr⁻¹ (NaN if unobserved)
            grid_count: int16 array (n_rows, n_cols) contributing pixel count
            grid_vza: float32 array (n_rows, n_cols) mean sensor zenith angle
        """
        grid_rad = np.full((self.n_rows, self.n_cols), np.nan, dtype=np.float32)
        grid_count = np.zeros((self.n_rows, self.n_cols), dtype=np.int16)
        grid_vza = np.full((self.n_rows, self.n_cols), np.nan, dtype=np.float32)
        
        if not np.any(valid_mask):
            return grid_rad, grid_count, grid_vza
            
        lat_v = lat[valid_mask]
        lon_v = lon[valid_mask]
        rad_v = radiance[valid_mask]
        vza_v = vza[valid_mask]
        
        # Calculate grid indices
        row_idx = ((self.lat_max - lat_v) / self.res_deg).astype(np.int32)
        col_idx = ((lon_v - self.lon_min) / self.res_deg).astype(np.int32)
        
        # Filter within grid boundary
        in_bounds = (row_idx >= 0) & (row_idx < self.n_rows) & (col_idx >= 0) & (col_idx < self.n_cols)
        if not np.any(in_bounds):
            return grid_rad, grid_count, grid_vza
            
        row_idx = row_idx[in_bounds]
        col_idx = col_idx[in_bounds]
        rad_v = rad_v[in_bounds]
        vza_v = vza_v[in_bounds]
        
        flat_idx = row_idx * self.n_cols + col_idx
        n_pixels = self.n_rows * self.n_cols
        
        # Fast vectorized accumulation using bincount
        counts = np.bincount(flat_idx, minlength=n_pixels)
        sum_rad = np.bincount(flat_idx, weights=rad_v, minlength=n_pixels)
        sum_vza = np.bincount(flat_idx, weights=vza_v, minlength=n_pixels)
        
        valid = counts > 0
        grid_rad.flat[valid] = sum_rad[valid] / counts[valid]
        grid_count.flat[valid] = counts[valid]
        grid_vza.flat[valid] = sum_vza[valid] / counts[valid]
        
        return grid_rad, grid_count, grid_vza

    def accumulate_swath(
        self,
        total_sum_rad: np.ndarray,
        total_counts: np.ndarray,
        lat: np.ndarray,
        lon: np.ndarray,
        radiance: np.ndarray,
        valid_mask: np.ndarray
    ) -> int:
        """
        Directly accumulates valid swath observations into running total_sum_rad
        and total_counts grids without intermediate full-size allocations.
        """
        if not np.any(valid_mask):
            return 0
            
        lat_v = lat[valid_mask]
        lon_v = lon[valid_mask]
        rad_v = radiance[valid_mask]
        
        row_idx = ((self.lat_max - lat_v) / self.res_deg).astype(np.int32)
        col_idx = ((lon_v - self.lon_min) / self.res_deg).astype(np.int32)
        
        in_bounds = (row_idx >= 0) & (row_idx < self.n_rows) & (col_idx >= 0) & (col_idx < self.n_cols)
        if not np.any(in_bounds):
            return 0
            
        row_idx = row_idx[in_bounds]
        col_idx = col_idx[in_bounds]
        rad_v = rad_v[in_bounds]
        
        np.add.at(total_sum_rad, (row_idx, col_idx), rad_v)
        np.add.at(total_counts, (row_idx, col_idx), 1)
        return int(len(rad_v))

    def save_geotiff(
        self,
        array: np.ndarray,
        output_path: str,
        dtype: str = "float32",
        nodata: float = np.nan,
        metadata: Dict[str, Any] = None
    ):
        """Writes array to a Cloud-Optimized GeoTIFF."""
        profile = {
            'driver': 'GTiff',
            'dtype': dtype,
            'nodata': nodata,
            'width': self.n_cols,
            'height': self.n_rows,
            'count': 1,
            'crs': self.crs,
            'transform': self.transform,
            'compress': 'deflate',
            'tiled': True,
            'blockxsize': 512,
            'blockysize': 512
        }
        
        with rasterio.open(output_path, 'w', **profile) as dst:
            dst.write(array.astype(dtype, copy=False), 1)
            if metadata:
                # Add sidecar tags
                clean_meta = {k: str(v) for k, v in metadata.items()}
                dst.update_tags(**clean_meta)
