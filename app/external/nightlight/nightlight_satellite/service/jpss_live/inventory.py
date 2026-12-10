"""Build a download-style manifest for granules already present on the NAS."""

from __future__ import annotations

import csv
import re
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from .storage import output_root


TIMESTAMP_RE = re.compile(r"\.A(?P<doy>\d{7})\.(?P<hhmm>\d{4})\.")
PRODUCT_PREFIXES = (
    ("VJ102DNB.", "VJ102DNB", "NOAA20"),
    ("VJ103DNB.", "VJ103DNB", "NOAA20"),
    ("CLDMSK_L2_VIIRS_NOAA20.", "CLDMSK_L2_VIIRS_NOAA20", "NOAA20"),
    ("VJ202DNB.", "VJ202DNB", "NOAA21"),
    ("VJ203DNB.", "VJ203DNB", "NOAA21"),
    ("CLDMSK_L2_VIIRS_NOAA21.", "CLDMSK_L2_VIIRS_NOAA21", "NOAA21"),
)
FIELDS = [
    "night_id", "satellite", "product", "granule_id", "start_time_utc", "size",
    "checksum", "local_path", "status", "error",
]


def _product(filename: str) -> str | None:
    for prefix, product, _satellite in PRODUCT_PREFIXES:
        if filename.startswith(prefix):
            return product
    return None


def _satellite(filename: str) -> str | None:
    for prefix, _product_name, satellite in PRODUCT_PREFIXES:
        if filename.startswith(prefix):
            return satellite
    return None


def _input_roots(config: dict[str, Any]) -> dict[str, Path]:
    """Resolve optional per-satellite roots, falling back to nas_input_root."""
    fallback = Path(str(config.get("nas_input_root", ""))).expanduser()
    configured = config.get("nas_input_roots") or {}
    roots: dict[str, Path] = {}
    for satellite in (config.get("satellites") or ("NOAA20", "NOAA21")):
        value = str(configured.get(satellite, "")).strip() if isinstance(configured, dict) else ""
        roots[str(satellite)] = Path(value).expanduser() if value else fallback
    return roots


def _start_time(filename: str) -> datetime:
    match = TIMESTAMP_RE.search(filename)
    if not match:
        raise ValueError(f"Missing JPSS timestamp in {filename}")
    return datetime.strptime(
        f"{match.group('doy')}{match.group('hhmm')}", "%Y%j%H%M"
    ).replace(tzinfo=timezone.utc)


def build_nas_manifest(config: dict[str, Any], manifest_path: Path | None = None) -> dict[str, Any]:
    input_roots = _input_roots(config)
    missing = [f"{satellite}: {root}" for satellite, root in input_roots.items() if not root.is_dir()]
    if missing:
        raise FileNotFoundError("NAS input root does not exist: " + "; ".join(missing))
    start = str(config.get("dates", {}).get("start", ""))
    end = str(config.get("dates", {}).get("end", ""))
    rows: list[dict[str, Any]] = []
    ignored = 0
    seen: set[Path] = set()
    for configured_satellite, input_root in input_roots.items():
        for path in sorted(input_root.rglob("*.nc")):
            if path in seen:
                continue
            seen.add(path)
            product = _product(path.name)
            satellite = _satellite(path.name)
            if product is None or satellite is None or satellite != configured_satellite:
                ignored += 1
                continue
            start_time = _start_time(path.name)
            night_id = start_time.date().isoformat()
            if (start and night_id < start) or (end and night_id > end):
                continue
            rows.append({
                "night_id": night_id,
                "satellite": satellite,
                "product": product,
                "granule_id": f"NAS-{path.name}",
                "start_time_utc": start_time.isoformat(),
                "size": path.stat().st_size,
                "checksum": "",
                "local_path": str(path),
                "status": "downloaded",
                "error": "",
            })
    if not rows:
        raise RuntimeError(f"No configured NOAA-20/NOAA-21 granules found under {', '.join(str(path) for path in input_roots.values())}")
    destination = manifest_path or (output_root(config) / "manifests/download_manifest.csv")
    destination.parent.mkdir(parents=True, exist_ok=True)
    with destination.open("w", newline="", encoding="utf-8") as handle:
        writer = csv.DictWriter(handle, fieldnames=FIELDS)
        writer.writeheader()
        writer.writerows(rows)
    return {
        "input_root": str(next(iter(input_roots.values()))),
        "input_roots": {satellite: str(root) for satellite, root in input_roots.items()},
        "manifest": str(destination),
        "granules": len(rows),
        "products": {product: sum(row["product"] == product for row in rows) for _, product, _ in PRODUCT_PREFIXES},
        "satellites": {satellite: sum(row["satellite"] == satellite for row in rows) for satellite in input_roots},
        "nights": sorted({row["night_id"] for row in rows}),
        "ignored_nc_files": ignored,
    }

