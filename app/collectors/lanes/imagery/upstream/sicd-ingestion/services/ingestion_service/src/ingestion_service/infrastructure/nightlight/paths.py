"""Unified NAS folder & naming conventions for night-light products and pass granules.

Layout under one single root (e.g. ``/mnt/satellite_nets_2/.../Geoint_Night_Light``):
  nights/<YYYY>/<YYYY-MM-DD>/
    <sat>_<YYYY-MM-DD>_radiance.tif          # permanent merged night raster (NOAA-20 / NOAA-21)
    <sat>_<YYYY-MM-DD>_qa.json               # accepted cell count & rejection breakdown
    passes/                                  # 90-day retention scope (raw/screened NetCDF inputs)
      pass_<NN>_<YYYY-MM-DD>_<HHMM>IST_<sat>/
        <sat>_<YYYY-MM-DD>_<HHMM>IST_<kind>.nc
  composites/                                # monthly, yearly, stable_lights GeoTIFFs
  reference/                                 # static shapefiles / auxiliary tables
  catalogue.csv
  download_manifest.csv
  candidates_log.csv
"""
from __future__ import annotations

import re
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Iterable, Optional

IST = timezone(timedelta(hours=5, minutes=30))
UTC = timezone.utc

PASS_GAP_MINUTES = 25

UNIFIED_TIF_RE = re.compile(r"^(noaa20|noaa21|snpp)_(\d{4}-\d{2}-\d{2})_radiance\.tif$", re.I)
LEGACY_TIF_RE = re.compile(r"^vnl_(noaa20|noaa21|snpp)_(\d{4})(\d{2})(\d{2})_radiance\.tif$", re.I)
UNIFIED_GRANULE_RE = re.compile(r"^(noaa20|noaa21|snpp)_(\d{4}-\d{2}-\d{2})_(\d{4})IST_([a-z_]+)\.nc$", re.I)
PASS_DIR_RE = re.compile(r"^pass_\d+_(\d{4}-\d{2}-\d{2})_(\d{4})IST_(noaa20|noaa21|snpp)$", re.I)
DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")


def night_dir(root: Path, night: str) -> Path:
    return root / "nights" / night[:4] / night


def passes_dir(root: Path, night: str) -> Path:
    return night_dir(root, night) / "passes"


def radiance_tif_path(root: Path, night: str, sat: str) -> Path:
    return night_dir(root, night) / f"{sat.lower()}_{night}_radiance.tif"


def qa_json_path(root: Path, night: str, sat: str) -> Path:
    return night_dir(root, night) / f"{sat.lower()}_{night}_qa.json"


def pass_registry_path(root: Path, night: str) -> Path:
    """Per-night list of passes found on disk, with their completeness (written by the processor)."""
    return night_dir(root, night) / "pass_registry.json"


def pass_products_dir(root: Path, night: str) -> Path:
    return night_dir(root, night) / "pass_products"


def pass_product_path(root: Path, night: str, sat: str, pass_id: str, masks: bool = False) -> Path:
    """Per-pass radiance (2 bands) or mask (5 bands) GeoTIFF."""
    suffix = "_masks.tif" if masks else "_rad.tif"
    return pass_products_dir(root, night) / f"{pass_id}_{sat.lower()}{suffix}"


def night_composite_path(root: Path, night: str) -> Path:
    """Multiband night composite (rad_best, rad_max, rad_median, n_obs, sat)."""
    return night_dir(root, night) / f"night_{night}.tif"


def cloud_tif_path(root: Path, night: str, sat: str) -> Path:
    """Per-cell cloud classes of the night: cloud0 %, cloud1 %, unknown %, and a reason code (uint8, 4 bands)."""
    return night_dir(root, night) / f"{sat.lower()}_{night}_cloud.tif"


def catalogue_path(root: Path) -> Path:
    return root / "catalogue.csv"


def manifest_path(root: Path) -> Path:
    return root / "download_manifest.csv"


def candidates_log_path(root: Path) -> Path:
    return root / "candidates_log.csv"


def composites_dir(root: Path) -> Path:
    return root / "composites"


def pass_folder_name(pass_no: int, t_utc: datetime, sat: str) -> str:
    t_ist = t_utc.astimezone(IST)
    return f"pass_{pass_no:02d}_{t_ist:%Y-%m-%d}_{t_ist:%H%M}IST_{sat.lower()}"


def granule_filename(sat: str, t_utc: datetime, kind: str) -> str:
    t_ist = t_utc.astimezone(IST)
    return f"{sat.lower()}_{t_ist:%Y-%m-%d}_{t_ist:%H%M}IST_{kind.lower()}.nc"


def assign_pass_groups(times_utc: Iterable[datetime], gap_minutes: int = PASS_GAP_MINUTES) -> dict[datetime, tuple[int, datetime]]:
    """Group sorted UTC acquisition instants into orbit passes (1, 2, 3...) returning {t_utc: (pass_no, pass_start_utc)}."""
    ordered = sorted(set(times_utc))
    out: dict[datetime, tuple[int, datetime]] = {}
    pass_no = 0
    prev: Optional[datetime] = None
    start: Optional[datetime] = None
    gap = timedelta(minutes=gap_minutes)
    for t in ordered:
        if prev is None or (t - prev) > gap:
            pass_no += 1
            start = t
        assert start is not None
        out[t] = (pass_no, start)
        prev = t
    return out


def parse_tif_name(name: str) -> Optional[tuple[str, str]]:
    """Return (satellite, YYYY-MM-DD) for either unified or legacy GeoTIFF names."""
    m = UNIFIED_TIF_RE.match(name)
    if m:
        return m.group(1).lower(), m.group(2)
    m = LEGACY_TIF_RE.match(name)
    if m:
        return m.group(1).lower(), f"{m.group(2)}-{m.group(3)}-{m.group(4)}"
    return None
