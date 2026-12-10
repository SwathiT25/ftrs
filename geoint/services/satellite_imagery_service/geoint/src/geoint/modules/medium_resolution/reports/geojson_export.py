"""Serves the satellite change-detection RAG pipeline's per-query output files
(past/present imagery, mask/overlay/heatmap PNGs + their world files, cloud
masks, and the change-area GeoJSON) so the desktop app's AI Assistant panel
can render them, not just report their figures.

The RAG API (a separate, standalone ``satellite_rag`` project, not part of this
repo) resolves a natural-language question to a location and a
change-detection run, and its ``QueryResponse.change_detection.images`` field
is meant to carry local filesystem paths to those outputs -- but it reports
them as ``null`` in practice (a bug in that other project; out of scope to fix
here). Since the RAG API and this sidecar run on the same host and disk, this
module works around that independently: given the query response's
``file_id`` (which the API does return reliably), it searches the
change-detection service's own output directory directly for files matching
that id, bypassing the broken ``images`` field entirely.
"""

from __future__ import annotations

import io
import json
import logging
import os
import re
import tempfile
import time
import zipfile
from pathlib import Path
from typing import Optional

from fastapi import APIRouter, HTTPException, Response
from fastapi.responses import FileResponse

logger = logging.getLogger("geoint.change_detection.outputs")


# Matches the RAG API's own file_id convention (``<location>_<pre>_<post>_<model>``,
# e.g. "Khurnak_1_2026-01-30_2026-05-27_siamese_resnet"): letters, digits,
# underscore, and hyphen only. Rejecting anything else keeps every path built
# from it below confined to a single filename component -- no `/`, no `..`.
_FILE_ID_RE = re.compile(r"^[A-Za-z0-9_-]+$")

# An ISO date within a file_id (the pre/post dates).
_ISO_DATE_RE = re.compile(r"\d{4}-\d{2}-\d{2}")


def _strip_model_suffix(file_id: str) -> str:
    """Drop the model name a RAG file_id carries -- ``<location>_<pre>_<post>_<model>``
    -> ``<location>_<pre>_<post>`` -- by cutting everything after the final ISO
    date, so a downloaded zip doesn't advertise which model produced the run
    ("Khurnak_1_2026-01-30_2026-05-27_siamese_resnet" ->
    "Khurnak_1_2026-01-30_2026-05-27"). A file_id with no model token (it
    already ends at the post date) is returned unchanged."""
    matches = list(_ISO_DATE_RE.finditer(file_id))
    if matches:
        last = matches[-1]
        if last.end() < len(file_id) and file_id[last.end()] == "_":
            return file_id[: last.end()]
    return file_id


def _canonical_review_id(
    file_id: str,
    *,
    location_name: Optional[str] = None,
    pre_date: Optional[str] = None,
    post_date: Optional[str] = None,
) -> str:
    """Return the stable, model-free name used by every review export.

    RAG uses a deliberately generic ``file_id`` for its output lookup in a
    few deployments (for example ``location_2026-09-25_2026-09-26_mccanet``).
    That identifier is useful internally, but it is not a useful name for an
    operator's downloaded review.  When the resolved location and pair dates
    are available, use the same portable convention everywhere:
    ``<location>_<before>_<after>``.  The raw file id remains the lookup key
    for source artifacts; only the archive's public names are canonicalized.
    """
    def safe(value: Optional[str], fallback: str) -> str:
        cleaned = re.sub(r"[^A-Za-z0-9_-]+", "_", str(value or "").strip()).strip("_-")
        return cleaned or fallback

    if location_name and pre_date and post_date:
        return "_".join((safe(location_name, "location"), safe(pre_date, "before"), safe(post_date, "after")))
    return _strip_model_suffix(file_id)


def chatbot_file_id_for_run(
    run_dir: Path,
    *,
    location_name: Optional[str] = None,
    pre_date: Optional[str] = None,
    post_date: Optional[str] = None,
) -> str:
    """Return the raw service file ID used by the Assistant ZIP download.

    The change service writes ``<location>_<before>_<after>_<model>`` into
    ``images/*_past.png``.  Fortress runs use that exact output tree, so read
    the ID from the generated artifact instead of inventing a second name.
    The fallback is only for a database-only/legacy run with no model image.
    """
    images_dir = Path(run_dir) / "images"
    try:
        past = next(iter(sorted(images_dir.glob("*_past.png"))))
    except StopIteration:
        past = None
    if past is not None:
        raw_id = past.name[: -len("_past.png")]
        if _FILE_ID_RE.fullmatch(raw_id):
            return raw_id

    def safe(value: Optional[str], fallback: str) -> str:
        cleaned = re.sub(r"[^A-Za-z0-9_-]+", "_", str(value or "").strip()).strip("_-")
        return cleaned or fallback

    return "_".join((safe(location_name, "location"), safe(pre_date, "before"), safe(post_date, "after")))

# The change-detection service normally writes to GEOINT_CD_OUTPUT_DIR.  The
# regular scan uses the same CD implementation but deliberately places its
# review tree under FORTRESS_CHANGE_OUTPUT_ROOT so the scan can retain the
# aligned before/after/cloud products.  Both are valid sources for the
# Assistant: resolving only the first one makes a perfectly good live answer
# appear to have no change or cloud layers.
OUTPUT_DIR = Path(os.environ.get("GEOINT_CD_OUTPUT_DIR", "/cd-outputs"))


def _output_roots() -> tuple[Path, ...]:
    roots: list[Path] = []
    for value in (
        os.environ.get("GEOINT_CD_OUTPUT_DIR"),
        os.environ.get("FORTRESS_CHANGE_OUTPUT_ROOT"),
    ):
        if not value:
            continue
        path = Path(value).expanduser().resolve()
        if path not in roots:
            roots.append(path)
    return tuple(roots or [OUTPUT_DIR.expanduser().resolve()])


# A scan can have many historical output directories.  Keep the directory
# discovery briefly cached so one manifest request does not repeat the same
# recursive NAS walk once for every output kind.  The short TTL still lets a
# freshly completed run become visible immediately on the next poll.
_RUN_DIR_CACHE: dict[str, tuple[float, tuple[Path, ...]]] = {}
_RUN_DIR_CACHE_TTL_SECONDS = 60.0
_EMPTY_RUN_DIR_CACHE_TTL_SECONDS = 2.0

# kind -> (subdirectory under a run's output directory, filename suffix
# appended to file_id, media type). Mirrors backend/change-detection's
# postprocess.run_postprocess() layout exactly:
#   images/    original past/present tiles + world files
#   change/    change mask/overlay/heatmap + world file/projection
#   cloud/     the cloud detector's per-image masks + their union (optional --
#              only present when the cloud checkpoint was loaded for that run)
# geojson/ and shapefile/ sit alongside these but are handled separately
# below (geojson is a single well-known filename; shapefile is a multi-file
# bundle discovered by glob).
_KIND_LOCATIONS: dict[str, tuple[str, str, str]] = {
    "past_png": ("images", "_past.png", "image/png"),
    "past_pgw": ("images", "_past.pgw", "text/plain"),
    "present_png": ("images", "_present.png", "image/png"),
    "present_pgw": ("images", "_present.pgw", "text/plain"),
    "mask_png": ("change", "_mask.png", "image/png"),
    "overlay_png": ("change", "_overlay.png", "image/png"),
    "heatmap_png": ("change", "_heatmap.png", "image/png"),
    "mask_pgw": ("change", "_mask.pgw", "text/plain"),
    "mask_prj": ("change", "_mask.prj", "text/plain"),
    # Optional: a run predating cloud detection, or one where the checkpoint
    # wasn't loaded, simply has none of these -- same as any other missing kind.
    "cloud_mask_before": ("cloud", "_cloud_before.png", "image/png"),
    "cloud_mask_after": ("cloud", "_cloud_after.png", "image/png"),
    # The pixel-wise OR of before+after -- the pixels actually excluded from
    # the change mask (equals whichever single mask is non-empty when only
    # one image is cloudy; a real union when both are).
    "cloud_mask_union": ("cloud", "_cloud_union.png", "image/png"),
    # Snow, the second preprocess model (snow/ beside cloud/): the same three masks.
    "snow_mask_before": ("snow", "_snow_before.png", "image/png"),
    "snow_mask_after": ("snow", "_snow_after.png", "image/png"),
    "snow_mask_union": ("snow", "_snow_union.png", "image/png"),
}
_GEOJSON_KIND = "geojson"
_CLOUD_GEOJSON_KIND = "cloud_geojson"
_SNOW_GEOJSON_KIND = "snow_geojson"
ALL_KINDS = frozenset({*_KIND_LOCATIONS, _GEOJSON_KIND, _CLOUD_GEOJSON_KIND, _SNOW_GEOJSON_KIND})


def _validate_file_id(file_id: str) -> None:
    if not _FILE_ID_RE.match(file_id):
        raise HTTPException(status_code=400, detail="Invalid file_id.")


def _candidate_path(run_dir: Path, file_id: str, kind: str) -> Optional[Path]:
    if kind == _GEOJSON_KIND:
        return run_dir / "geojson" / f"{file_id}.geojson"
    if kind == _CLOUD_GEOJSON_KIND:
        return run_dir / "geojson" / f"{file_id}_cloud.geojson"
    if kind == _SNOW_GEOJSON_KIND:
        return run_dir / "snow" / f"{file_id}_snow.geojson"
    subdir, suffix, _ = _KIND_LOCATIONS[kind]
    return run_dir / subdir / f"{file_id}{suffix}"


def _matching_run_dirs(file_id: str) -> tuple[Path, ...]:
    now = time.monotonic()
    cached = _RUN_DIR_CACHE.get(file_id)
    if cached is not None:
        cache_ttl = _RUN_DIR_CACHE_TTL_SECONDS if cached[1] else _EMPTY_RUN_DIR_CACHE_TTL_SECONDS
        if now - cached[0] < cache_ttl:
            return cached[1]

    found: set[Path] = set()

    # Fortress persists the exact output_root in its operations row. Resolve
    # that first; it is both authoritative and O(1), and avoids walking the
    # mounted NAS tree just to answer a chatbot manifest request.
    try:
        import duckdb

        from geoint.platform.master_db import master_db_path
        ops_path = Path(os.environ.get("FORTRESS_OPS_DB_PATH", str(master_db_path()))).expanduser()
        if ops_path.is_file():
            pattern = f"%{file_id}%"
            from geoint.platform.database import get_shared_duckdb
            if ops_path.resolve() == master_db_path().resolve():
                conn = get_shared_duckdb(str(ops_path), load_spatial=True, read_only=False).cursor()
            else:
                conn = duckdb.connect(str(ops_path), read_only=True)
            try:
                rows = conn.execute(
                    """SELECT output_root
                         FROM monitoring_change_runs
                        WHERE output_root IS NOT NULL
                          AND (CAST(geojson_path AS VARCHAR) LIKE ?
                               OR CAST(manifest_path AS VARCHAR) LIKE ?)
                        ORDER BY finished_at_utc DESC NULLS LAST""",
                    [pattern, pattern],
                ).fetchall()
            finally:
                conn.close()
            for (value,) in rows:
                if value:
                    run_dir = Path(str(value)).expanduser().resolve()
                    if run_dir.is_dir():
                        found.add(run_dir)
    except Exception:
        # Standalone assistant deployments may not mount the Fortress ops DB;
        # the normal output-root fallback below remains available.
        pass

    # The ordinary assistant output root has one small request directory per
    # run.  Scan only its immediate children; never recursively scan a NAS
    # root here.  Fortress runs are handled by the DB lookup above.
    configured_fortress_root = os.environ.get("FORTRESS_CHANGE_OUTPUT_ROOT")
    fortress_root = (
        Path(configured_fortress_root).expanduser().resolve()
        if configured_fortress_root
        else None
    )
    for root in _output_roots():
        if not root.is_dir() or (fortress_root is not None and root == fortress_root):
            continue
        try:
            found.update(entry for entry in root.iterdir() if entry.is_dir())
        except OSError:
            continue
    result = tuple(found)
    _RUN_DIR_CACHE[file_id] = (now, result)
    return result


def _resolve(file_id: str, kind: str) -> Optional[Path]:
    """Find the newest matching file for `file_id`/`kind` across every run
    subdirectory, so a re-run of the same query (a fresh subdirectory each
    time) doesn't leave a stale match ahead of the current one."""
    best: Optional[Path] = None
    best_mtime = -1.0
    for run_dir in _matching_run_dirs(file_id):
        candidate = _candidate_path(run_dir, file_id, kind)
        if candidate is None or not candidate.is_file():
            continue
        try:
            mtime = candidate.stat().st_mtime
        except OSError:
            continue
        if mtime > best_mtime:
            best = candidate
            best_mtime = mtime
    return best


def _find_run_dir(file_id: str) -> Optional[Path]:
    """The run directory containing this file_id's outputs (newest, if more
    than one somehow matches) -- anchored on the mask PNG, which every
    completed run produces."""
    best: Optional[Path] = None
    best_mtime = -1.0
    for run_dir in _matching_run_dirs(file_id):
        anchor = _candidate_path(run_dir, file_id, "mask_png")
        if anchor is None or not anchor.is_file():
            continue
        try:
            mtime = anchor.stat().st_mtime
        except OSError:
            continue
        if mtime > best_mtime:
            best = run_dir
            best_mtime = mtime
    return best


def _shapefile_paths(run_dir: Path, file_id: str) -> list[Path]:
    """The run's change-mask shapefile bundle (.shp/.dbf/.shx/.prj/.cpg),
    if the external service wrote one -- a top-level sibling of images/,
    change/, cloud/, and geojson/, keyed by the same file_id."""
    shp_dir = run_dir / "shapefile"
    if not shp_dir.is_dir():
        return []
    return sorted(p for p in shp_dir.glob(f"{file_id}.*") if p.is_file())


def _geojson_shapefile_members(payload: dict, basename: str) -> list[tuple[str, bytes]]:
    """Create a small WGS84 Shapefile bundle from a GeoJSON payload.

    Cloud detection publishes GeoJSON as its authoritative vector artifact and
    does not need a second on-disk cloud shapefile just to support downloads.
    Exporting it here keeps every ZIP consistent, including older runs created
    before cloud shapefile generation was added.  An empty FeatureCollection is
    still emitted as a valid empty Shapefile, so the archive shape is stable.
    """
    try:
        import geopandas as gpd
        import pandas as pd

        features = payload.get("features") if isinstance(payload, dict) else []
        rows: list[dict] = []
        for feature in features or []:
            if not isinstance(feature, dict) or not feature.get("geometry"):
                continue
            properties = feature.get("properties") or {}
            rows.append(
                {
                    "cloud_side": str(properties.get("cloud_side") or "")[:16],
                    "cloud_px": int(properties.get("cloud_pixels") or 0),
                    "cloud_area": float(properties.get("cloud_area_sqm") or 0.0),
                    "geometry": feature["geometry"],
                }
            )

        if rows:
            frame = gpd.GeoDataFrame.from_features(
                [
                    {
                        "type": "Feature",
                        "properties": {
                            "cloud_side": row["cloud_side"],
                            "cloud_px": row["cloud_px"],
                            "cloud_area": row["cloud_area"],
                        },
                        "geometry": row["geometry"],
                    }
                    for row in rows
                ],
                crs="EPSG:4326",
            )
        else:
            frame = gpd.GeoDataFrame(
                {
                    "cloud_side": pd.Series(dtype="str"),
                    "cloud_px": pd.Series(dtype="int64"),
                    "cloud_area": pd.Series(dtype="float64"),
                    "geometry": gpd.GeoSeries([], dtype="geometry"),
                },
                crs="EPSG:4326",
            )

        with tempfile.TemporaryDirectory(prefix="geoint-export-shapefile-") as directory:
            shp_path = Path(directory) / f"{basename}.shp"
            frame.to_file(shp_path, driver="ESRI Shapefile", index=False)
            allowed_suffixes = {".shp", ".shx", ".dbf", ".prj", ".cpg"}
            return [
                (path.suffix.lstrip("."), path.read_bytes())
                for path in sorted(Path(directory).glob(f"{basename}.*"))
                if path.suffix.lower() in allowed_suffixes
            ]
    except Exception as exc:  # noqa: BLE001 - export remains best-effort
        logger.warning("Could not create %s Shapefile export: %s", basename, type(exc).__name__)
        return []


def _snow_payloads(payload: dict | None, file_id: str) -> dict[str, dict]:
    """Return independent before/after snow GeoJSON collections (the snow detector's outlines, ``snow_side`` before / after)."""
    source = payload if isinstance(payload, dict) else {}
    features = source.get("features") if isinstance(source.get("features"), list) else []
    by_side: dict[str, list[dict]] = {"before": [], "after": []}
    for feature in features:
        if not isinstance(feature, dict) or not feature.get("geometry"):
            continue
        properties = feature.get("properties") or {}
        side = properties.get("snow_side")
        if side not in by_side:
            side = str(properties.get("feature") or "").removeprefix("snow_")
        if side in by_side:
            by_side[side].append(feature)
    return {side: {"type": "FeatureCollection", "name": f"{file_id}_snow_{side}", "metadata": source.get("metadata") or {},
                   "statistics": {"feature_count": len(items)}, "features": items} for side, items in by_side.items()}


def _cloud_payloads(payload: dict | None, file_id: str) -> dict[str, dict]:
    """Return independent before/after/union cloud GeoJSON collections."""
    source = payload if isinstance(payload, dict) else {}
    features = source.get("features") if isinstance(source.get("features"), list) else []
    by_side: dict[str, list[dict]] = {"before": [], "after": []}
    geometries = []
    for feature in features:
        if not isinstance(feature, dict) or not feature.get("geometry"):
            continue
        properties = feature.get("properties") or {}
        side = properties.get("cloud_side")
        if side not in by_side:
            side = str(properties.get("feature") or "").removeprefix("cloud_")
        if side not in by_side:
            continue
        by_side[side].append(feature)
        geometries.append(feature["geometry"])

    def collection(side: str, side_features: list[dict]) -> dict:
        return {
            "type": "FeatureCollection",
            "name": f"{file_id}_cloud_{side}",
            "metadata": source.get("metadata") or {},
            "statistics": {"feature_count": len(side_features)},
            "features": side_features,
        }

    union_features: list[dict] = []
    if geometries:
        try:
            from shapely.geometry import mapping, shape
            from shapely.ops import unary_union

            union_geometry = unary_union([shape(geometry) for geometry in geometries])
            if not union_geometry.is_empty:
                union_features.append(
                    {
                        "type": "Feature",
                        "id": "cloud_union_001",
                        "properties": {
                            "feature": "cloud_union",
                            "cloud_side": "union",
                        },
                        "geometry": mapping(union_geometry),
                    }
                )
        except Exception as exc:  # noqa: BLE001 - preserve side vectors if union fails
            logger.warning("Could not dissolve cloud polygons for export: %s", type(exc).__name__)

    return {
        "before": collection("before", by_side["before"]),
        "after": collection("after", by_side["after"]),
        "union": collection("union", union_features),
    }


def _catalog_picture_files(location_name: Optional[str], day: Optional[str]) -> tuple[Optional[Path], Optional[Path]]:
    """The catalogued picture (PNG) and its world file for a place and day, or (None, None) when there is none."""
    if not location_name or not day:
        return None, None
    try:
        from geoint.modules.imagery.mosaics.builder import find_mosaic_by_location_and_date, resolve_png
        from geoint.platform.mosaic_catalog import catalog_mosaic

        found = find_mosaic_by_location_and_date(location_name, str(day)[:10])
        if not found:
            return None, None
        row = catalog_mosaic(int(found["mosaic_id"])) or {}
        source = str(row.get("preview_path") or row.get("mosaic_path") or found.get("mosaic_path") or "")
        if not source:
            return None, None
        name = source.rsplit("\\", 1)[-1].rsplit("/", 1)[-1]
        if not name.lower().endswith((".png", ".jpg", ".jpeg")) and "." in name:
            source = source.rsplit(".", 1)[0] + ".png"
        png = resolve_png(source)
        world = row.get("worldfile_path")
        pgw = Path(str(world)) if world else png.with_suffix(".pgw")
        if not pgw.is_file():
            alt = png.with_suffix(".pgw")
            pgw = alt if alt.is_file() else None
        return png, pgw
    except Exception:  # noqa: BLE001 - a picture that cannot be found is simply left out of the ZIP
        return None, None


def write_chatbot_change_zip(
    target_dest: str | Path | io.BytesIO,
    run_dir: Path,
    *,
    file_id: Optional[str] = None,
    location_name: Optional[str] = None,
    pre_date: Optional[str] = None,
    post_date: Optional[str] = None,
    database_geojson: Optional[dict] = None,
) -> bool:
    """Write the canonical change-review ZIP used by every export surface.

    The archive is intentionally a portable, model-free bundle:

        <location>_<before>_<after>/
          images/<id>_before.png/.pgw, <id>_after.png/.pgw
          change/<id>_overlay.png, <id>_change.geojson/.shp/.shx/.dbf/.prj/.cpg
          cloud/before/<id>_cloud_before.png/.geojson/.shp/.shx/.dbf/.prj/.cpg
          cloud/after/<id>_cloud_after.png/.geojson/.shp/.shx/.dbf/.prj/.cpg
          cloud/union/<id>_cloud_union.png/.geojson/.shp/.shx/.dbf/.prj/.cpg

    Internal masks, heatmaps, TIFF/COG intermediates, duplicate source
    mosaics, and model-specific filenames are not export deliverables.  This
    writer is shared by the Assistant download, Fortress review download,
    alert export, and email attachment paths.
    """
    root = Path(run_dir).expanduser().resolve()
    # A completed scan may deliberately remove its temporary raster tree
    # after persisting the polygons in DuckDB.  In that case the Fortress
    # download still has a valid DB-backed GeoJSON artifact and, when
    # available, catalogued source mosaics; do not reject that export merely
    # because the optional run directory is gone.
    if not root.is_dir() and database_geojson is None:
        return False
    raw_id = file_id or chatbot_file_id_for_run(
        root, location_name=location_name, pre_date=pre_date, post_date=post_date
    )
    if not _FILE_ID_RE.fullmatch(raw_id):
        return False
    clean_id = _canonical_review_id(
        raw_id,
        location_name=location_name,
        pre_date=pre_date,
        post_date=post_date,
    )
    added_any = False
    archive_root = f"{clean_id}/"

    # The exact canonical source names are deliberately independent of the
    # model file id.  Every consumer can therefore unzip the same structure
    # without having to discover suffixes or model names.
    image_names = {
        "past_png": f"images/{clean_id}_before.png",
        "past_pgw": f"images/{clean_id}_before.pgw",
        "present_png": f"images/{clean_id}_after.png",
        "present_pgw": f"images/{clean_id}_after.pgw",
    }
    change_geojson_written = False
    change_shapefile_written = False
    cloud_payload: dict | None = None
    cloud_png_paths: dict[str, Path] = {}
    snow_payload: dict | None = None
    snow_png_paths: dict[str, Path] = {}

    with zipfile.ZipFile(target_dest, "w", zipfile.ZIP_DEFLATED) as archive:
        archive.writestr(archive_root, b"")
        for directory in ("images/", "change/", "cloud/"):
            archive.writestr(f"{archive_root}{directory}", b"")
        written_images: set[str] = set()
        if root.is_dir():
            for kind, archive_path in image_names.items():
                path = _candidate_path(root, raw_id, kind)
                if path is not None and path.is_file():
                    archive.write(path, arcname=f"{archive_root}{archive_path}")
                    written_images.add(kind)
                    added_any = True
        # The scan's own picture files are temporary. When they are gone, the before/after pictures come from the catalogue, exactly as
        # the review viewer shows them.
        for side, kind_prefix, day in (("before", "past", pre_date), ("after", "present", post_date)):
            if f"{kind_prefix}_png" in written_images:
                continue
            png, pgw = _catalog_picture_files(location_name, day)
            if png is not None:
                archive.write(png, arcname=f"{archive_root}{image_names[f'{kind_prefix}_png']}")
                added_any = True
                if pgw is not None:
                    archive.write(pgw, arcname=f"{archive_root}{image_names[f'{kind_prefix}_pgw']}")

            change_geojson_path = _candidate_path(root, raw_id, _GEOJSON_KIND)
            change_geojson_payload: dict | None = None
            if change_geojson_path is not None and change_geojson_path.is_file():
                archive.write(
                    change_geojson_path,
                    arcname=f"{archive_root}change/{clean_id}_change.geojson",
                )
                added_any = True
                change_geojson_written = True
                try:
                    change_geojson_payload = json.loads(change_geojson_path.read_text(encoding="utf-8"))
                except (OSError, ValueError):
                    change_geojson_payload = None

            overlay_path = _candidate_path(root, raw_id, "overlay_png")
            if overlay_path is not None and overlay_path.is_file():
                archive.write(overlay_path, arcname=f"{archive_root}change/{clean_id}_overlay.png")
                added_any = True

            cloud_geojson_path = _candidate_path(root, raw_id, _CLOUD_GEOJSON_KIND)
            if cloud_geojson_path is not None and cloud_geojson_path.is_file():
                try:
                    cloud_payload = json.loads(cloud_geojson_path.read_text(encoding="utf-8"))
                except (OSError, ValueError):
                    cloud_payload = None
            for side in ("before", "after", "union"):
                cloud_path = _candidate_path(root, raw_id, f"cloud_mask_{side}")
                if cloud_path is not None and cloud_path.is_file():
                    cloud_png_paths[side] = cloud_path
            snow_geojson_path = _candidate_path(root, raw_id, _SNOW_GEOJSON_KIND)
            if snow_geojson_path is not None and snow_geojson_path.is_file():
                try:
                    snow_payload = json.loads(snow_geojson_path.read_text(encoding="utf-8"))
                except (OSError, ValueError):
                    snow_payload = None
            for side in ("before", "after"):
                snow_path = _candidate_path(root, raw_id, f"snow_mask_{side}")
                if snow_path is not None and snow_path.is_file():
                    snow_png_paths[side] = snow_path

            # The change model writes one Shapefile for changed polygons.
            # Rename its five sidecars into the canonical change.* names.
            change_shapefile_added = False
            for shp_path in _shapefile_paths(root, raw_id):
                extension = shp_path.suffix.lower()
                if extension in {".shp", ".shx", ".dbf", ".prj", ".cpg"}:
                    archive.write(
                        shp_path,
                        arcname=f"{archive_root}change/{clean_id}_change{extension}",
                    )
                    added_any = True
                    change_shapefile_added = True
                    change_shapefile_written = True

            if change_geojson_payload is not None and not change_shapefile_added:
                for extension, data in _geojson_shapefile_members(
                    change_geojson_payload,
                    f"{clean_id}_change",
                ):
                    archive.writestr(f"{archive_root}change/{clean_id}_change.{extension}", data)
                    added_any = True
                    change_shapefile_written = True

        # A legacy run may have only DB-owned geometry.  Use it only as a
        # fallback; normal model-generated GeoJSON remains byte-for-byte the
        # same artifact the Assistant downloads.
        database_geojson_path = _candidate_path(root, raw_id, _GEOJSON_KIND)
        if database_geojson is not None and (
            not root.is_dir() or database_geojson_path is None or not database_geojson_path.is_file()
        ):
            archive.writestr(
                f"{archive_root}change/{clean_id}_change.geojson",
                json.dumps(database_geojson, separators=(",", ":")),
            )
            change_geojson_written = True
            for extension, data in _geojson_shapefile_members(
                database_geojson,
                f"{clean_id}_change",
            ):
                archive.writestr(f"{archive_root}change/{clean_id}_change.{extension}", data)
                change_shapefile_written = True
            added_any = True

        # Keep the archive contract stable for zero-change and older runs that
        # predate one of the optional vector artifacts. Empty GeoJSON and valid
        # empty Shapefiles are preferable to forcing every consumer to branch
        # on whether a scan happened to contain polygons.
        if not change_geojson_written:
            empty_change = {"type": "FeatureCollection", "name": clean_id, "features": []}
            archive.writestr(
                f"{archive_root}change/{clean_id}_change.geojson",
                json.dumps(empty_change, separators=(",", ":")),
            )
            change_geojson_written = True
            added_any = True
            if not change_shapefile_written:
                for extension, data in _geojson_shapefile_members(empty_change, f"{clean_id}_change"):
                    archive.writestr(f"{archive_root}change/{clean_id}_change.{extension}", data)
                    change_shapefile_written = True

        # Split the common cloud vector into the exact before/after/union
        # export contract. The union is dissolved from both sides so it is a
        # true single cloud footprint rather than a duplicate feature list.
        for side, side_payload in _cloud_payloads(cloud_payload, clean_id).items():
            side_dir = f"{archive_root}cloud/{side}"
            archive.writestr(
                f"{side_dir}/{clean_id}_cloud_{side}.geojson",
                json.dumps(side_payload, separators=(",", ":")),
            )
            for extension, data in _geojson_shapefile_members(
                side_payload,
                f"{clean_id}_cloud_{side}",
            ):
                archive.writestr(f"{side_dir}/{clean_id}_cloud_{side}.{extension}", data)
            cloud_path = cloud_png_paths.get(side)
            if cloud_path is not None:
                archive.write(
                    cloud_path,
                    arcname=f"{side_dir}/{clean_id}_cloud_{side}.png",
                )
            added_any = True
        # Snow, the second preprocess model: snow/before and snow/after, same members as cloud (only when snow detection ran for this result).
        if snow_payload is not None or snow_png_paths:
            archive.writestr(f"{archive_root}snow/", b"")
            for side, side_payload in _snow_payloads(snow_payload, clean_id).items():
                side_dir = f"{archive_root}snow/{side}"
                archive.writestr(f"{side_dir}/{clean_id}_snow_{side}.geojson", json.dumps(side_payload, separators=(",", ":")))
                for extension, data in _geojson_shapefile_members(side_payload, f"{clean_id}_snow_{side}"):
                    archive.writestr(f"{side_dir}/{clean_id}_snow_{side}.{extension}", data)
                if side in snow_png_paths:
                    archive.write(snow_png_paths[side], arcname=f"{side_dir}/{clean_id}_snow_{side}.png")
                added_any = True
    return added_any


