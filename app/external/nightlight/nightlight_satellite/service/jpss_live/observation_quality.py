"""Quality decisions on observations, before radiance aggregation/classification."""
from __future__ import annotations

import numpy as np
from scipy.spatial import cKDTree

QUALITY_VERSION = "geo-cloud-moon-v2"
REJECTION_FLAGS = {
    "invalid_radiance": 1, "bad_dnb_quality": 2, "not_night": 4,
    "view_angle": 8, "cloud_or_uncertain": 16, "cloud_unknown_or_unmatched": 32,
    "bright_moon": 64, "moon_metadata_unknown": 128, "below_noise_floor": 256,
    "invalid_geolocation": 512, "outside_region": 1024,
}


def moon_fraction(values: np.ndarray, units: str) -> np.ndarray:
    """netCDF4 has already unpacked scale_factor; percent still needs /100."""
    result = np.array(values, dtype=np.float64, copy=True)
    unit = units.strip().lower()
    if unit in {"percent", "percentage", "%"}:
        result /= 100.0
    elif unit not in {"1", "fraction", "unitless", "dimensionless", ""}:
        raise ValueError(f"Unsupported moon illumination units: {units}")
    result[(result < 0) | (result > 1)] = np.nan
    return result


def base_rejection_flags(radiance, dnb_flags, latitude, longitude, solar, view, moon, lunar, attrs, config):
    flags = np.zeros(radiance.shape, dtype=np.uint16)
    def mark(name, rejected): flags[rejected] |= REJECTION_FLAGS[name]
    geo_valid = np.isfinite(latitude) & np.isfinite(longitude) & (np.abs(latitude) <= 90) & (np.abs(longitude) <= 180)
    mark("invalid_geolocation", ~geo_valid)
    west, south, east, north = config["region_bbox"]
    inside = geo_valid & (longitude >= west) & (longitude <= east) & (latitude >= south) & (latitude <= north)
    mark("outside_region", ~inside)
    mark("invalid_radiance", ~np.isfinite(radiance) | (radiance < float(attrs.get("valid_min", 0))) | (radiance > float(attrs.get("valid_max", np.inf))))
    mark("bad_dnb_quality", dnb_flags != 0)
    mark("not_night", ~np.isfinite(solar) | (solar < float(config["solar_zenith_min_deg"])))
    mark("view_angle", ~np.isfinite(view) | (view > float(config["view_zenith_max_deg"])))
    noise_min = float(config.get("noise_min_nW", config.get("intensity_classes", {}).get("noise_min_nW", 0.5)))
    mark("below_noise_floor", np.isfinite(radiance) & (radiance * 1e9 < noise_min))
    settings = config.get("moon_filter", {}) or {}
    if settings.get("enabled", True):
        mark("moon_metadata_unknown", ~np.isfinite(moon) | ~np.isfinite(lunar))
        mark("bright_moon", (moon > float(settings.get("max_illumination", 0.5))) & (lunar < float(settings.get("lunar_zenith_min_deg", 90))))
    return flags, inside


def _xyz(latitude, longitude):
    lat, lon = np.deg2rad(latitude), np.deg2rad(longitude)
    return np.column_stack((np.cos(lat) * np.cos(lon), np.cos(lat) * np.sin(lon), np.sin(lat)))


def cloud_at_locations(cloud, cloud_latitude, cloud_longitude, latitude, longitude, selected, max_distance_km=2.0):
    """Nearest geolocated cloud pixel, with a distance cap and no index stretching."""
    aligned = np.full(latitude.shape, -1, dtype=np.int16)
    if not np.any(selected):
        return aligned
    target_lat, target_lon = latitude[selected], longitude[selected]
    padding = max(0.1, max_distance_km / 50)
    source = np.isfinite(cloud_latitude) & np.isfinite(cloud_longitude)
    source &= (cloud_latitude >= target_lat.min() - padding) & (cloud_latitude <= target_lat.max() + padding)
    if np.ptp(target_lon) < 180:
        source &= (cloud_longitude >= target_lon.min() - padding) & (cloud_longitude <= target_lon.max() + padding)
    if not np.any(source):
        return aligned
    tree = cKDTree(_xyz(cloud_latitude[source], cloud_longitude[source]))
    limit = 2 * np.sin(max_distance_km / (2 * 6371.0088))
    distances, indices = tree.query(_xyz(target_lat, target_lon), distance_upper_bound=limit, workers=2)
    matched = np.isfinite(distances)
    result = np.full(target_lat.shape, -1, dtype=np.int16)
    source_values = cloud[source]
    result[matched] = source_values[indices[matched]]
    aligned[selected] = result
    return aligned


def apply_cloud_flags(flags, aligned_cloud, minimum=3):
    # Pixels already rejected by another check do not need cloud evaluation.
    selected = flags == 0
    known = (aligned_cloud >= 0) & (aligned_cloud <= 3)
    flags[selected & ~known] |= REJECTION_FLAGS["cloud_unknown_or_unmatched"]
    flags[selected & known & (aligned_cloud < minimum)] |= REJECTION_FLAGS["cloud_or_uncertain"]
    return flags
