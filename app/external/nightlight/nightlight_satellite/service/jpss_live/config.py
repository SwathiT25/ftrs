"""Configuration loading and Phase 1 prerequisite validation."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import yaml


class ConfigurationError(RuntimeError):
    """Raised when required project configuration is absent or invalid."""


def load_config(path: str | Path) -> dict[str, Any]:
    config_path = Path(path)
    with config_path.open(encoding="utf-8") as handle:
        config = yaml.safe_load(handle) or {}
    if not isinstance(config, dict):
        raise ConfigurationError("config.yaml must contain a mapping")
    return normalise_config(config)


def normalise_config(config: dict[str, Any]) -> dict[str, Any]:
    """Add region_bbox from domain {lon_min, lat_min, lon_max, lat_max} when config.yaml has no region_bbox,
    and lift grid / solar_zenith_min_deg / view_zenith_max_deg out of preprocessing: when they are not top-level.

    The satellites entry is left untouched (it may be a mapping with per-satellite prefixes);
    use satellite_names() when a list of names is needed.
    """
    if not config.get("region_bbox"):
        domain = config.get("domain")
        if isinstance(domain, dict) and all(k in domain for k in ("lon_min", "lat_min", "lon_max", "lat_max")):
            config["region_bbox"] = [
                float(domain["lon_min"]), float(domain["lat_min"]),
                float(domain["lon_max"]), float(domain["lat_max"]),
            ]
    # Older code reads these at the top level; the current config.yaml keeps the same values under preprocessing:.
    pre = config.get("preprocessing")
    if isinstance(pre, dict):
        for key in ("grid", "solar_zenith_min_deg", "view_zenith_max_deg"):
            if key not in config and key in pre:
                config[key] = pre[key]
    return config


def validate_phase1(config: dict[str, Any]) -> list[str]:
    errors: list[str] = []
    project_value = str(config.get("project_root", "")).strip()
    if not project_value:
        errors.append("project_root is required")
    else:
        project_root = Path(project_value)
        if not project_root.exists():
            errors.append(f"project_root does not exist: {project_root}")
        elif not project_root.is_dir():
            errors.append(f"project_root is not a directory: {project_root}")
        elif not project_root.stat().st_mode & 0o200:
            errors.append(f"project_root is not writable: {project_root}")

    nas_value = str(config.get("nas_input_root", "")).strip()
    if not nas_value:
        errors.append("nas_input_root is required")
    elif not Path(nas_value).is_dir():
        errors.append(f"nas_input_root does not exist: {nas_value}")

    configured_roots = config.get("nas_input_roots") or {}
    if configured_roots and not isinstance(configured_roots, dict):
        errors.append("nas_input_roots must be a mapping of satellite name to directory")
    elif isinstance(configured_roots, dict):
        for satellite, value in configured_roots.items():
            if satellite not in {"NOAA20", "NOAA21"}:
                errors.append(f"nas_input_roots contains unsupported satellite: {satellite}")
                continue
            root = str(value).strip()
            if root and not Path(root).is_dir():
                errors.append(f"nas_input_roots[{satellite}] does not exist: {root}")

    output_value = str(config.get("nas_output_root", "")).strip()
    if not output_value:
        errors.append("nas_output_root is required")
    else:
        output_root = Path(output_value)
        parent = output_root.parent
        if not parent.is_dir():
            errors.append(f"nas_output_root parent does not exist: {parent}")
        elif output_root.exists() and not output_root.is_dir():
            errors.append(f"nas_output_root is not a directory: {output_root}")

    polygon_value = str(config.get("aoi_polygon_path", "")).strip()
    region_bbox = config.get("region_bbox")
    if polygon_value:
        if not Path(polygon_value).is_file():
            errors.append(f"aoi_polygon_path does not exist: {polygon_value}")
    elif not isinstance(region_bbox, (list, tuple)) or len(region_bbox) != 4:
        errors.append("either aoi_polygon_path or region_bbox [west, south, east, north] is required")
    else:
        try:
            west, south, east, north = (float(value) for value in region_bbox)
            if east > 180:
                east = ((east + 180) % 360) - 180
            if not (-180 <= west <= 180 and -180 <= east <= 180 and -90 <= south < north <= 90):
                errors.append("region_bbox must be [west, south, east, north] with valid geographic bounds")
        except (TypeError, ValueError):
            errors.append("region_bbox must contain four numeric coordinates")

    satellites = [str(value) for value in (config.get("satellites") or [])]
    if not satellites or any(value not in {"NOAA20", "NOAA21"} for value in satellites):
        errors.append("satellites must contain NOAA20 and/or NOAA21")
    if "NOAA20" in satellites and "NOAA21" in satellites:
        # Both sensors are required by the dual-satellite growth pipeline;
        # roots may still fall back to the shared nas_input_root.
        pass
    return errors


def satellite_names(config: dict[str, Any]) -> list[str]:
    """Upper-case names of the enabled satellites, from either a list or a {noaa20: {enabled: ...}} mapping."""
    satellites = config.get("satellites")
    if isinstance(satellites, dict):
        return [str(n).upper() for n, info in satellites.items() if not isinstance(info, dict) or info.get("enabled", True)]
    return [str(n).upper() for n in (satellites or [])]
