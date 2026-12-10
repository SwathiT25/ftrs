"""Pair downloaded JPSS granules and compute Phase 4 quality metrics."""

from __future__ import annotations

import csv
import re
from collections import Counter, defaultdict
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterable

import numpy as np
from netCDF4 import Dataset


TIMESTAMP_RE = re.compile(r"\.A(?P<doy>\d{7})\.(?P<hhmm>\d{4})\.(?P<version>\d{3})\.")
MAX_TIME_MISMATCH_SECONDS = 600


class Phase4Error(RuntimeError):
    """Raised when Phase 4 prerequisites or file metadata are incomplete."""


@dataclass(frozen=True)
class Granule:
    satellite: str
    role: str
    product: str
    filename: str
    source_path: str
    path: Path
    granule_id: str
    night_id: str
    start_utc: datetime
    match_key: str
    processing_version: int


def _role(product: str, filename: str) -> str:
    name = product or filename
    if name in {"VJ102DNB", "VJ202DNB"} or filename.startswith(("VJ102DNB.", "VJ202DNB.")):
        return "DNB"
    if name in {"VJ103DNB", "VJ203DNB"} or filename.startswith(("VJ103DNB.", "VJ203DNB.")):
        return "GEO"
    if name.startswith("CLDMSK_L2_VIIRS_") or filename.startswith("CLDMSK_L2_VIIRS_"):
        return "CLOUD"
    raise Phase4Error(f"Cannot classify downloaded granule product: {product or filename}")


def _filename(raw_path: str) -> str:
    return raw_path.replace("\\", "/").rsplit("/", 1)[-1]


def _resolve_path(raw_path: str, config: dict[str, Any]) -> Path:
    direct = Path(raw_path)
    if direct.is_file():
        return direct
    normalized = raw_path.replace("\\", "/")
    if "/years/" in normalized:
        suffix = normalized.split("/years/", 1)[1]
        input_root = Path(str(config["nas_input_root"])).resolve()
        download_root = input_root.parents[1]
        candidate = download_root / suffix
        if candidate.is_file():
            return candidate
    raise Phase4Error(f"Downloaded granule is not readable: {raw_path}")


def _parse_granule_time(filename: str) -> tuple[datetime, str, int]:
    match = TIMESTAMP_RE.search(filename)
    if not match:
        raise Phase4Error(f"Granule filename has no JPSS timestamp: {filename}")
    try:
        start = datetime.strptime(
            f"{match.group('doy')}{match.group('hhmm')}", "%Y%j%H%M"
        ).replace(tzinfo=timezone.utc)
    except ValueError as exc:
        raise Phase4Error(f"Invalid timestamp in granule filename: {filename}") from exc
    key = start.strftime("%Y-%j-%H%M")
    return start, key, int(match.group("version"))


def load_downloaded_granules(manifest_path: Path, config: dict[str, Any]) -> list[Granule]:
    if not manifest_path.is_file():
        raise Phase4Error(f"Download manifest is missing: {manifest_path}")
    with manifest_path.open(newline="", encoding="utf-8") as handle:
        rows = list(csv.DictReader(handle))
    if not rows:
        raise Phase4Error("Download manifest is empty")

    granules: list[Granule] = []
    incomplete: list[str] = []
    for row in rows:
        if row.get("status") != "downloaded":
            incomplete.append(f"{row.get('satellite')}:{row.get('product')}:{row.get('granule_id')}")
            continue
        source_path = str(row.get("local_path", ""))
        name = _filename(source_path)
        start_utc, match_key, version = _parse_granule_time(name)
        granules.append(
            Granule(
                satellite=str(row.get("satellite", "")),
                role=_role(str(row.get("product", "")), name),
                product=str(row.get("product", "")),
                filename=name,
                source_path=source_path,
                path=_resolve_path(source_path, config),
                granule_id=str(row.get("granule_id", "")),
                night_id=str(row.get("night_id", "")),
                start_utc=start_utc,
                match_key=match_key,
                processing_version=version,
            )
        )
    if incomplete:
        raise Phase4Error(f"Download manifest contains non-downloaded rows: {len(incomplete)}")
    return granules


def _group(granules: Iterable[Granule]) -> dict[str, dict[str, dict[str, list[Granule]]]]:
    grouped: dict[str, dict[str, dict[str, list[Granule]]]] = defaultdict(
        lambda: defaultdict(lambda: defaultdict(list))
    )
    for granule in granules:
        grouped[granule.satellite][granule.role][granule.match_key].append(granule)
    return grouped


def _select_version(candidates: list[Granule]) -> Granule | None:
    if not candidates:
        return None
    return sorted(candidates, key=lambda item: (item.processing_version, item.filename), reverse=True)[0]


def _nearest(candidates: Iterable[Granule], target: datetime) -> tuple[Granule | None, float | None]:
    ranked = sorted(
        ((abs((candidate.start_utc - target).total_seconds()), candidate) for candidate in candidates),
        key=lambda value: (value[0], -value[1].processing_version, value[1].filename),
    )
    if not ranked:
        return None, None
    delta, candidate = ranked[0]
    return candidate, float(delta)


def _match_status(exact: Granule | None, nearest: Granule | None, delta_seconds: float | None) -> str:
    if exact is not None:
        return "matched_exact"
    if nearest is not None and delta_seconds is not None and delta_seconds <= MAX_TIME_MISMATCH_SECONDS:
        return "time_mismatch"
    return "unmatched"


def build_pairings(granules: list[Granule]) -> list[dict[str, Any]]:
    grouped = _group(granules)
    output: list[dict[str, Any]] = []
    for satellite in sorted(grouped):
        dnb_by_key = grouped[satellite].get("DNB", {})
        geo_by_key = grouped[satellite].get("GEO", {})
        cloud_by_key = grouped[satellite].get("CLOUD", {})
        all_geo = [item for values in geo_by_key.values() for item in values]
        all_cloud = [item for values in cloud_by_key.values() for item in values]
        dnb_keys = set(dnb_by_key)

        for match_key in sorted(dnb_by_key):
            dnb = sorted(dnb_by_key[match_key], key=lambda item: item.filename)[0]
            exact_geo = sorted(geo_by_key.get(match_key, []), key=lambda item: item.filename)
            exact_cloud = cloud_by_key.get(match_key, [])
            geo = exact_geo[0] if exact_geo else None
            cloud = _select_version(exact_cloud)
            nearest_geo, nearest_geo_delta = _nearest(all_geo, dnb.start_utc) if geo is None else (None, 0.0)
            nearest_cloud, nearest_cloud_delta = _nearest(all_cloud, dnb.start_utc) if cloud is None else (None, 0.0)
            geo_for_row = geo or nearest_geo
            cloud_for_row = cloud or nearest_cloud

            geo_status = _match_status(geo, nearest_geo, nearest_geo_delta)
            cloud_status = _match_status(cloud, nearest_cloud, nearest_cloud_delta)
            causes: list[str] = []
            if geo_status == "unmatched":
                causes.append("no geolocation granule")
            elif geo_status == "time_mismatch":
                causes.append("geolocation time mismatch")
            if cloud_status == "unmatched":
                causes.append("no cloud-mask granule")
            elif cloud_status == "time_mismatch":
                causes.append("time mismatch")
            row = {
                "night_id": dnb.night_id,
                "satellite": satellite,
                "match_key": match_key,
                "dnb_granule_id": dnb.granule_id,
                "dnb_product": dnb.product,
                "dnb_path": dnb.source_path,
                "dnb_resolved_path": str(dnb.path),
                "dnb_start_utc": dnb.start_utc.isoformat(),
                "geo_granule_id": geo_for_row.granule_id if geo_for_row else "",
                "geo_product": geo_for_row.product if geo_for_row else "",
                "geo_path": geo_for_row.source_path if geo_for_row else "",
                "geo_resolved_path": str(geo_for_row.path) if geo_for_row else "",
                "geo_start_utc": geo_for_row.start_utc.isoformat() if geo_for_row else "",
                "geo_time_difference_s": f"{(0.0 if geo is not None else nearest_geo_delta) or 0.0:.3f}" if geo_for_row else "",
                "geo_match_status": geo_status,
                "cloud_mask_granule_id": cloud_for_row.granule_id if cloud_for_row else "",
                "cloud_mask_product": cloud_for_row.product if cloud_for_row else "",
                "cloud_mask_path": cloud_for_row.source_path if cloud_for_row else "",
                "cloud_mask_resolved_path": str(cloud_for_row.path) if cloud_for_row else "",
                "cloud_mask_start_utc": cloud_for_row.start_utc.isoformat() if cloud_for_row else "",
                "cloud_mask_time_difference_s": f"{(0.0 if cloud is not None else nearest_cloud_delta) or 0.0:.3f}" if cloud_for_row else "",
                "cloud_mask_match_status": cloud_status,
                "cloud_mask_candidates": len(exact_cloud),
                "cloud_mask_selected_processing_version": cloud.processing_version if cloud else "",
                "match_status": "paired" if geo_status == "matched_exact" and cloud_status == "matched_exact" else "partial",
                "unmatched_fraction": 0.0 if cloud_status == "matched_exact" else 1.0,
                "unmatched_cause": "; ".join(causes),
            }
            output.append(row)

        for role, role_by_key, cause in (
            ("GEO", geo_by_key, "no DNB radiance granule"),
            ("CLOUD", cloud_by_key, "cloud-mask hole (missing input radiance)"),
        ):
            for match_key, candidates in role_by_key.items():
                if match_key in dnb_keys:
                    continue
                for candidate in candidates:
                    output.append(
                        {
                            "night_id": candidate.night_id,
                            "satellite": satellite,
                            "match_key": match_key,
                            "dnb_granule_id": "",
                            "dnb_product": "",
                            "dnb_path": "",
                            "dnb_resolved_path": "",
                            "dnb_start_utc": "",
                            "geo_granule_id": candidate.granule_id if role == "GEO" else "",
                            "geo_product": candidate.product if role == "GEO" else "",
                            "geo_path": candidate.source_path if role == "GEO" else "",
                            "geo_resolved_path": str(candidate.path) if role == "GEO" else "",
                            "geo_start_utc": candidate.start_utc.isoformat() if role == "GEO" else "",
                            "geo_time_difference_s": "",
                            "geo_match_status": "unmatched" if role == "GEO" else "",
                            "cloud_mask_granule_id": candidate.granule_id if role == "CLOUD" else "",
                            "cloud_mask_product": candidate.product if role == "CLOUD" else "",
                            "cloud_mask_path": candidate.source_path if role == "CLOUD" else "",
                            "cloud_mask_resolved_path": str(candidate.path) if role == "CLOUD" else "",
                            "cloud_mask_start_utc": candidate.start_utc.isoformat() if role == "CLOUD" else "",
                            "cloud_mask_time_difference_s": "",
                            "cloud_mask_match_status": "unmatched" if role == "CLOUD" else "",
                            "cloud_mask_candidates": 0,
                            "cloud_mask_selected_processing_version": candidate.processing_version if role == "CLOUD" else "",
                            "match_status": "unmatched",
                            "unmatched_fraction": 1.0,
                            "unmatched_cause": cause,
                        }
                    )
    return sorted(output, key=lambda row: (row["satellite"], row["match_key"], row["match_status"]))


def _get_variable(dataset: Dataset, path: str):
    node: Any = dataset
    parts = path.split("/")
    for index, part in enumerate(parts):
        if index == len(parts) - 1:
            variable = node.variables.get(part)
            if variable is None:
                return None
            return variable
        node = node.groups.get(part)
        if node is None:
            return None
    return None


def _read_variable(dataset: Dataset, path: str) -> tuple[np.ndarray, dict[str, Any]]:
    variable = _get_variable(dataset, path)
    if variable is None:
        raise Phase4Error(f"Required variable is missing: {path} in {dataset.filepath()}")
    raw = variable[:]
    masked = np.ma.isMaskedArray(raw)
    if masked:
        mask = np.ma.getmaskarray(raw)
        values = np.asarray(raw.data, dtype=np.float64)
    else:
        mask = np.zeros(np.shape(raw), dtype=bool)
        values = np.asarray(raw, dtype=np.float64)
    fill_value = getattr(variable, "_FillValue", None)
    if fill_value is not None:
        mask |= values == float(fill_value)
    values[mask] = np.nan
    attrs = {name: getattr(variable, name) for name in variable.ncattrs()}
    return values, attrs


def _mean(values: np.ndarray) -> float:
    finite = values[np.isfinite(values)]
    return float(np.mean(finite)) if finite.size else float("nan")


def _max(values: np.ndarray) -> float:
    finite = values[np.isfinite(values)]
    return float(np.max(finite)) if finite.size else float("nan")


def _dnb_quality(path: Path) -> dict[str, Any]:
    with Dataset(str(path), "r") as dataset:
        observations, attrs = _read_variable(dataset, "observation_data/DNB_observations")
        valid = np.isfinite(observations)
        if "valid_min" in attrs:
            valid &= observations >= float(attrs["valid_min"])
        if "valid_max" in attrs:
            valid &= observations <= float(attrs["valid_max"])
        flags, _ = _read_variable(dataset, "observation_data/DNB_quality_flags")
        valid &= np.isfinite(flags) & (flags == 0)
        total = valid.size
        border = np.zeros(valid.shape, dtype=bool)
        border[0, :] = True
        border[-1, :] = True
        border[:, 0] = True
        border[:, -1] = True
        valid_count = int(valid.sum())
        return {
            "valid_fraction": valid_count / total if total else float("nan"),
            "edge_fraction": float((valid & border).sum() / valid_count) if valid_count else float("nan"),
            "dnb_radiance_units": str(attrs.get("units", "")),
            "dnb_quality_valid_count": valid_count,
            "dnb_pixel_count": int(total),
        }


def _geo_quality(path: Path) -> dict[str, Any]:
    with Dataset(str(path), "r") as dataset:
        values: dict[str, np.ndarray] = {}
        for key in ("moon_illumination_fraction", "lunar_zenith", "solar_zenith", "sensor_zenith"):
            values[key], _ = _read_variable(dataset, f"geolocation_data/{key}")
        return {
            "moon_illumination_mean_pct": _mean(values["moon_illumination_fraction"]),
            "lunar_zenith_mean_deg": _mean(values["lunar_zenith"]),
            "solar_zenith_mean_deg": _mean(values["solar_zenith"]),
            "view_zenith_mean_deg": _mean(values["sensor_zenith"]),
            "view_zenith_max_deg": _max(values["sensor_zenith"]),
        }


def _cloud_quality(path: Path) -> dict[str, Any]:
    with Dataset(str(path), "r") as dataset:
        variable_path = "geophysical_data/Integer_Cloud_Mask"
        if _get_variable(dataset, variable_path) is None:
            variable_path = "geophysical_data_hires/Integer_Cloud_Mask"
        values, attrs = _read_variable(dataset, variable_path)
        valid = np.isfinite(values)
        if "valid_min" in attrs:
            valid &= values >= float(attrs["valid_min"])
        if "valid_max" in attrs:
            valid &= values <= float(attrs["valid_max"])
        valid_count = int(valid.sum())
        clear_value = 3.0
        return {
            "clear_fraction": float(((values == clear_value) & valid).sum() / valid_count) if valid_count else float("nan"),
            "cloud_valid_fraction": valid_count / valid.size if valid.size else float("nan"),
            "cloud_clear_value": int(clear_value),
            "cloud_mask_variable": variable_path,
        }


def compute_quality(pairings: list[dict[str, Any]]) -> list[dict[str, Any]]:
    quality: list[dict[str, Any]] = []
    for pair in pairings:
        if not pair.get("dnb_resolved_path"):
            continue
        dnb_quality = _dnb_quality(Path(pair["dnb_resolved_path"]))
        if pair.get("geo_resolved_path") and pair.get("geo_match_status") == "matched_exact":
            geo_quality = _geo_quality(Path(pair["geo_resolved_path"]))
        else:
            geo_quality = {
                "moon_illumination_mean_pct": float("nan"),
                "lunar_zenith_mean_deg": float("nan"),
                "solar_zenith_mean_deg": float("nan"),
                "view_zenith_mean_deg": float("nan"),
                "view_zenith_max_deg": float("nan"),
            }
        if pair.get("cloud_mask_resolved_path") and pair.get("cloud_mask_match_status") == "matched_exact":
            cloud_quality = _cloud_quality(Path(pair["cloud_mask_resolved_path"]))
        else:
            cloud_quality = {
                "clear_fraction": float("nan"),
                "cloud_valid_fraction": float("nan"),
                "cloud_clear_value": 3,
                "cloud_mask_variable": "",
            }
        quality.append(
            {
                "night_id": pair["night_id"],
                "satellite": pair["satellite"],
                "match_key": pair["match_key"],
                "dnb_granule_id": pair["dnb_granule_id"],
                "geo_granule_id": pair["geo_granule_id"],
                "cloud_mask_granule_id": pair["cloud_mask_granule_id"],
                "dnb_start_utc": pair["dnb_start_utc"],
                "geo_start_utc": pair["geo_start_utc"],
                "cloud_mask_start_utc": pair["cloud_mask_start_utc"],
                "match_status": pair["match_status"],
                "cloud_mask_match_status": pair["cloud_mask_match_status"],
                "unmatched_cause": pair["unmatched_cause"],
                **dnb_quality,
                **geo_quality,
                **cloud_quality,
                "quality_warning": "cloud mask unavailable; cloud-dependent cells remain unknown" if not pair.get("cloud_mask_resolved_path") or pair.get("cloud_mask_match_status") != "matched_exact" else "",
            }
        )
    return quality


PAIRING_FIELDS = [
    "night_id", "satellite", "match_key", "dnb_granule_id", "dnb_product", "dnb_path", "dnb_resolved_path", "dnb_start_utc",
    "geo_granule_id", "geo_product", "geo_path", "geo_resolved_path", "geo_start_utc", "geo_time_difference_s", "geo_match_status",
    "cloud_mask_granule_id", "cloud_mask_product", "cloud_mask_path", "cloud_mask_resolved_path", "cloud_mask_start_utc", "cloud_mask_time_difference_s",
    "cloud_mask_match_status", "cloud_mask_candidates", "cloud_mask_selected_processing_version", "match_status", "unmatched_fraction", "unmatched_cause",
]

QUALITY_FIELDS = [
    "night_id", "satellite", "match_key", "dnb_granule_id", "geo_granule_id", "cloud_mask_granule_id", "dnb_start_utc", "geo_start_utc", "cloud_mask_start_utc",
    "match_status", "cloud_mask_match_status", "unmatched_cause", "valid_fraction", "edge_fraction", "dnb_radiance_units", "dnb_quality_valid_count", "dnb_pixel_count",
    "clear_fraction", "cloud_valid_fraction", "cloud_clear_value", "cloud_mask_variable", "moon_illumination_mean_pct", "lunar_zenith_mean_deg",
    "solar_zenith_mean_deg", "view_zenith_mean_deg", "view_zenith_max_deg", "quality_warning",
]


def write_csv(path: Path, rows: list[dict[str, Any]], fields: list[str]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", newline="", encoding="utf-8") as handle:
        writer = csv.DictWriter(handle, fieldnames=fields, extrasaction="ignore")
        writer.writeheader()
        writer.writerows(rows)


def summarize(rows: list[dict[str, Any]]) -> dict[str, Any]:
    dnb_rows = [row for row in rows if row.get("dnb_granule_id")]
    return {
        "rows": rows,
        "dnb_rows": dnb_rows,
        "satellites": sorted({row["satellite"] for row in rows}),
        "cause_counts": Counter(row["unmatched_cause"] or "none" for row in rows),
    }
