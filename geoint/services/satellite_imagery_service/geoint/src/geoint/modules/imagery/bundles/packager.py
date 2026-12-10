"""Stable, user-facing Fortress change-review ZIP builder."""

from __future__ import annotations

import json
import re
import zipfile
from io import BytesIO
from pathlib import Path
from typing import Iterable

# The change-detection service emits WKT2 for EPSG:4326.  That is valid, but
# several Shapefile readers (including older desktop GIS builds) only inspect
# the WKT1 form in the .prj sidecar.  Fortress outputs are WGS84 lon/lat, so
# use the interoperable representation in the downloadable bundle.
_WGS84_WKT1 = (
    'GEOGCS["WGS 84",DATUM["WGS_1984",'
    'SPHEROID["WGS 84",6378137,298.257223563]],'
    'PRIMEM["Greenwich",0],UNIT["degree",0.0174532925199433],'
    'AUTHORITY["EPSG","4326"]]'
)


def _review_files(root: Path) -> Iterable[tuple[Path, str]]:
    """Yield the same review products written by the chatbot CD pipeline.

    The assistant's change-detection service writes a self-contained tree with
    aligned before/after images, cloud masks, change visualisations, world
    files, projection sidecars, GeoJSON, and a Shapefile bundle.  Fortress
    must export that tree rather than rebuilding a partial PNG-only report;
    otherwise the downloaded imagery drifts away from the polygons when a GIS
    consumer opens it.

    TIFF/COG intermediates and unrelated run metadata are deliberately not
    included.  Every raster product that is exposed here has its own world
    file where the chatbot pipeline writes one.
    """
    for path in sorted(root.rglob("*")):
        if not path.is_file():
            continue
        relative = path.relative_to(root)
        if not relative.parts:
            continue
        directory = relative.parts[0].lower()
        name = path.name.lower()
        if directory == "images" and any(name.endswith(suffix) for suffix in (
            "_past.png", "_past.pgw", "_past.prj",
            "_present.png", "_present.pgw", "_present.prj",
        )):
            yield path, relative.as_posix()
        elif directory == "cloud" and any(name.endswith(suffix) for suffix in (
            "_cloud_before.png", "_cloud_before.pgw", "_cloud_before.prj",
            "_cloud_after.png", "_cloud_after.pgw", "_cloud_after.prj",
            "_cloud_union.png", "_cloud_union.pgw", "_cloud_union.prj",
        )):
            yield path, relative.as_posix()
        elif directory == "change" and any(name.endswith(suffix) for suffix in (
            "_mask.png", "_mask.pgw", "_mask.prj",
            "_overlay.png", "_overlay.pgw", "_overlay.prj",
        )):
            yield path, relative.as_posix()
        elif directory == "geojson" and name.endswith(".geojson"):
            yield path, relative.as_posix()
        elif directory == "shapefile" and path.suffix.lower() in {".shp", ".shx", ".dbf", ".prj", ".cpg"}:
            yield path, relative.as_posix()


def review_files(root: Path) -> list[tuple[Path, str]]:
    return list(_review_files(root))


def _safe_component(value: str | None, fallback: str) -> str:
    cleaned = re.sub(r"[^A-Za-z0-9._-]+", "_", str(value or "").strip()).strip("._-")
    return cleaned or fallback


def change_bundle_filename(
    change_run_id: str,
    location_name: str | None,
    before_date: str | None,
    after_date: str | None,
) -> str:
    """Return the Assistant's exact model-free download filename."""
    # ``change_run_id`` is intentionally not part of the user-facing name.
    # The Assistant strips the model suffix and downloads exactly
    # ``<location>_<before>_<after>.zip``.
    del change_run_id
    location = _safe_component(location_name, "location")
    before = _safe_component(before_date, "before")
    after = _safe_component(after_date, "after")
    return f"{location}_{before}_{after}.zip"


def _bundle_bytes(path: Path, relative: str) -> bytes:
    """Read an artifact, repairing the known WGS84 Shapefile CRS sidecar."""
    if relative.lower().startswith("shapefile/") and path.suffix.lower() == ".prj":
        text = path.read_text(encoding="utf-8", errors="replace")
        if "GEOGCRS[" in text and 'ID["EPSG",4326]' in text.replace(" ", ""):
            return _WGS84_WKT1.encode("utf-8")
    return path.read_bytes()


def _chatbot_metadata(root: Path | None) -> dict:
    """Read the model-generated metadata without copying base64 payloads."""
    if root is None:
        return {}
    for path in sorted((root / "geojson").glob("*.geojson")):
        try:
            payload = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        if isinstance(payload, dict):
            return {
                "metadata": payload.get("metadata") or {},
                "statistics": payload.get("statistics") or {},
            }
    return {}


def _source_mosaics(
    location_name: str | None,
    before_date: str | None,
    after_date: str | None,
) -> list[tuple[Path, str]]:
    """Resolve the same PNG mosaics used by the chatbot review flow.

    The change service's aligned before/after images are already included with
    their PGWs.  Adding the original catalogued PNGs makes an emailed ZIP
    independently useful without pulling COG/TIFF sidecars from the NAS.
    Missing source dates are ignored so an old run can still be downloaded.
    """
    if not location_name:
        return []
    try:
        from geoint.modules.imagery.mosaics.builder import find_mosaic_by_location_and_date, unc_to_mount_path
    except Exception:
        return []
    found: list[tuple[Path, str]] = []
    for label, value in (("before", before_date), ("after", after_date)):
        if not value:
            continue
        try:
            row = find_mosaic_by_location_and_date(str(location_name), str(value))
            if not row or not row.get("mosaic_path"):
                continue
            # ZIP construction is synchronous and must never wait on a remote
            # SMB transfer. Use the mounted/local catalog file when present;
            # the CD output itself remains downloadable even if that source
            # image is temporarily offline.
            image = Path(str(row["mosaic_path"]))
            if not image.is_file():
                try:
                    image = unc_to_mount_path(str(row["mosaic_path"]))
                except Exception:
                    continue
            if image.is_file():
                image_name = f"{label}_{_safe_component(value, label)}_{_safe_component(image.stem, 'mosaic')}"
                found.append((image, f"imagery/{image_name}.png"))
                # Keep the original catalogued mosaic independently
                # georeferenced too.  The chatbot-aligned images above have
                # their own PGWs; this sidecar belongs to the raw source PNG
                # included under imagery/.
                worldfile = image.with_suffix(".pgw")
                if worldfile.is_file():
                    found.append((worldfile, f"imagery/{image_name}.pgw"))
                projection = image.with_suffix(".prj")
                if projection.is_file():
                    found.append((projection, f"imagery/{image_name}.prj"))
        except Exception:
            # Source imagery is an enhancement to the CD artifact bundle, not
            # a reason to make a valid shapefile/GeoJSON download fail.
            continue
    return found


def build_fortress_change_zip(
    output_root: str | Path | None,
    *,
    allowed_root: str | Path,
    change_run_id: str,
    location_name: str,
    location_id: int | None,
    before_date: str | None,
    after_date: str | None,
    total_area_sq_m: float | None,
    changed_area_sq_m: float | None,
    changed_area_percent: float | None,
    changed_feature_count: int | None,
    database_geojson: dict | None = None,
) -> bytes | None:
    """Build a valid Assistant-style review ZIP with deterministic contents."""
    buffer = BytesIO()
    success = write_fortress_change_zip_to_file(
        output_root,
        buffer,
        allowed_root=allowed_root,
        change_run_id=change_run_id,
        location_name=location_name,
        location_id=location_id,
        before_date=before_date,
        after_date=after_date,
        total_area_sq_m=total_area_sq_m,
        changed_area_sq_m=changed_area_sq_m,
        changed_area_percent=changed_area_percent,
        changed_feature_count=changed_feature_count,
        database_geojson=database_geojson,
    )
    if not success:
        return None
    return buffer.getvalue()


def write_fortress_change_zip_to_file(
    output_root: str | Path | None,
    target_dest: str | Path | BytesIO,
    *,
    allowed_root: str | Path,
    change_run_id: str,
    location_name: str,
    location_id: int | None,
    before_date: str | None,
    after_date: str | None,
    total_area_sq_m: float | None,
    changed_area_sq_m: float | None,
    changed_area_percent: float | None,
    changed_feature_count: int | None,
    database_geojson: dict | None = None,
) -> bool:
    """Stream the Assistant-compatible ZIP directly to disk or a buffer.

    The scan has already sent the original present/past paths through the same
    CD service used by the chatbot.  Reuse the Assistant writer here so the
    response and email attachment have identical names and archive members.
    ``location_id`` and the summary metrics remain API metadata; they are not
    added as extra files to the chatbot ZIP.
    """
    del location_id, total_area_sq_m, changed_area_sq_m, changed_area_percent, changed_feature_count
    # The mosaic package imports the Fortress catalog during startup.  Keep
    # this assistant-output import lazy so catalog initialization cannot loop
    # back through this bundle module before its resolvers are defined.
    from geoint.modules.medium_resolution.reports.geojson_export import chatbot_file_id_for_run, write_chatbot_change_zip

    allowed = Path(allowed_root).expanduser().resolve()
    root: Path | None = None
    if output_root:
        candidate = Path(output_root).expanduser().resolve()
        try:
            candidate.relative_to(allowed)
        except ValueError:
            return False
        if candidate.is_dir() or database_geojson is not None:
            root = candidate
    if root is None and database_geojson is not None:
        # DB-backed review exports can outlive the temporary CD directory.
        # Use a deliberately nonexistent child so the shared writer emits
        # only its persisted geometry plus any resolvable catalog imagery.
        root = allowed / "__database_review_only__"
    if root is None:
        return False

    file_id = chatbot_file_id_for_run(
        root,
        location_name=location_name,
        pre_date=before_date,
        post_date=after_date,
    )
    return write_chatbot_change_zip(
        target_dest,
        root,
        file_id=file_id,
        location_name=location_name,
        pre_date=before_date,
        post_date=after_date,
        database_geojson=database_geojson,
    )
