"""Client for the Siamese-ResNet change-detection microservice.

Wraps the same request the reference curl command makes:

    curl -s '<service_url>' \\
      -F 'pre_path=<UNC path on NAS>' \\
      -F 'post_path=<UNC path on NAS>' \\
      -F 'generate_outputs=true' \\
      -F 'output_dir=<server-side output dir>'

Response schema (confirmed against a live call to /predict_paths/siamese_resnet):
    status, model, pre_date, post_date, changed_area_pct, area_changed, total_area,
    polygon_count, pgw_used, geojson {...}, output_dir, file_id,
    files: {mask, overlay, heatmap, pgw, prj}  (paths on the same host as this service)
`area_changed` and `total_area` are both in square meters (NOT `area_km2` — the
service never returns that key). The service also inlines
mask_base64/overlay_base64/heatmap_base64, but since `output_dir` is on the same
host as this pipeline, output files are read straight off disk instead of
re-decoding base64.
"""
from __future__ import annotations

import asyncio
import logging
import os
import re
from contextlib import suppress
from typing import Any, Callable, Dict, Optional

import httpx
import requests

from geoint.modules.assistant.infrastructure.live_config import ChangeDetectionConfig

logger = logging.getLogger(__name__)

_OUTPUT_FILE_KEYS = ("mask", "overlay", "heatmap", "pgw", "prj")


class ChangeDetectionError(RuntimeError):
    """Raised when the change-detection service call fails or returns an unusable response."""


class ChangeDetectionCancelled(ChangeDetectionError):
    """Raised when a Fortress run cancels its in-flight inference request."""


def call_change_detection(
    cd_config: ChangeDetectionConfig,
    pre_path: str,
    post_path: str,
    output_dir: str,
    file_id: Optional[str] = None,
    control_action: Callable[[], str | None] | None = None,
) -> Dict[str, Any]:
    """POST pre/post mosaic paths to the change-detection service and return its raw JSON.

    Uses an HTTP client (not shell curl) so the UNC paths round-trip through
    multipart form fields exactly, with no shell-string construction involved.
    """
    form_fields = {
        "pre_path": (None, pre_path),
        "post_path": (None, post_path),
        "generate_outputs": (None, "true" if cd_config.generate_outputs else "false"),
        "output_dir": (None, output_dir),
    }
    if cd_config.threshold is not None:
        form_fields["threshold"] = (None, str(cd_config.threshold))
    if file_id:
        form_fields["file_id"] = (None, file_id)
    logger.debug(
        "call_change_detection: POST %s | pre_path=%r post_path=%r output_dir=%r generate_outputs=%r",
        cd_config.service_url, pre_path, post_path, output_dir, cd_config.generate_outputs,
    )
    try:
        if control_action is None:
            response = requests.post(cd_config.service_url, files=form_fields, timeout=cd_config.request_timeout_s)
            response.raise_for_status()
        else:
            async def interruptible_post() -> httpx.Response:
                timeout = httpx.Timeout(connect=5.0, read=cd_config.request_timeout_s, write=60.0, pool=5.0)
                async with httpx.AsyncClient(timeout=timeout) as client:
                    task = asyncio.create_task(client.post(cd_config.service_url, files=form_fields))
                    while not task.done():
                        if control_action() == "cancel":
                            task.cancel()
                            with suppress(asyncio.CancelledError):
                                await task
                            raise ChangeDetectionCancelled("Change detection request cancelled")
                        await asyncio.wait({task}, timeout=0.2)
                    response = await task
                    response.raise_for_status()
                    return response

            response = asyncio.run(interruptible_post())
    except (requests.RequestException, httpx.HTTPError) as exc:
        body = getattr(exc.response, "text", None) if getattr(exc, "response", None) is not None else None
        logger.error("call_change_detection: request failed: %s | response body=%r", exc, body)
        raise ChangeDetectionError(f"Change detection service call failed: {exc}") from exc

    try:
        payload = response.json()
    except ValueError as exc:
        raise ChangeDetectionError(f"Change detection service returned non-JSON response: {exc}") from exc

    logger.info(
        "call_change_detection: HTTP %s model=%r %s->%s changed_area_pct=%r polygon_count=%r",
        response.status_code, payload.get("model"), payload.get("pre_date"), payload.get("post_date"),
        payload.get("changed_area_pct"), payload.get("polygon_count"),
    )
    return payload


def compute_area_sqkm(cd_response: Dict[str, Any]) -> Optional[float]:
    """The area-changed figure, computed by the CD service from its own geotransform
    (pixel_size_x/y + changed-pixel count over the pre/post mosaics) — never by an LLM.

    The service reports this as `area_changed` in square meters; `area_km2` is kept
    as a fallback in case a future service version returns it directly.
    """
    value = cd_response.get("area_changed")
    if value is not None:
        return round(float(value) / 1_000_000.0, 4)
    value = cd_response.get("area_km2")
    return round(float(value), 4) if value is not None else None


def compute_area_sqm(cd_response: Dict[str, Any]) -> Optional[float]:
    """The same area-changed figure as `compute_area_sqkm`, but in its native square
    meters (rounded, not unit-converted) — so the summary can show both units without
    the model doing any conversion itself."""
    value = cd_response.get("area_changed")
    return round(float(value), 2) if value is not None else None


def compute_total_area_sqkm(cd_response: Dict[str, Any]) -> Optional[float]:
    """The total analyzed tile area, as computed by the CD service (`total_area`, in
    square meters) — the real denominator behind `changed_area_pct`, not a generic
    geometric estimate."""
    value = cd_response.get("total_area")
    return round(float(value) / 1_000_000.0, 4) if value is not None else None


def compute_change_percentage(cd_response: Dict[str, Any]) -> Optional[float]:
    """Change percentage, computed deterministically as (area_changed / total_area) * 100
    from the same raw square-meter values behind area_change_sq_km/total_area_sq_km.

    Computed here rather than trusted from the service's own `changed_area_pct` field so
    the percentage always stays internally consistent with the area figures shown
    alongside it in the summary. Falls back to `changed_area_pct` only if the raw area
    fields are missing.
    """
    area_changed = cd_response.get("area_changed")
    total_area = cd_response.get("total_area")
    if area_changed is not None and total_area:
        return round(float(area_changed) / float(total_area) * 100.0, 4)
    value = cd_response.get("changed_area_pct")
    return float(value) if value is not None else None


def _sqm_to_sqkm(value: Any) -> Optional[float]:
    return round(float(value) / 1_000_000.0, 4) if value is not None else None


def extract_geojson_stats(cd_response: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    """Pulls the generated GeoJSON's own `metadata.image`/`metadata.cloud`/`statistics`
    blocks (see backend/change-detection/serve/postprocess.py's export_shapefile) out of
    the CD service's inline `geojson` field -- the exact same numbers written to
    the temporary CD output root's <request_id>/geojson/<file_id>.geojson, just unit-converted to sq km
    (never recomputed, estimated, or altered) so the summarizer restates real figures.

    Returns None if the response has no `geojson` block (e.g. an older service version,
    or `generate_outputs=False`) -- callers treat that the same as any other missing fact.
    """
    geojson = cd_response.get("geojson")
    if not isinstance(geojson, dict):
        return None
    metadata = geojson.get("metadata") or {}
    image = metadata.get("image") or {}
    cloud = metadata.get("cloud") or {}
    cloud_before = cloud.get("before") or {}
    cloud_after = cloud.get("after") or {}
    statistics = geojson.get("statistics") or {}
    features = geojson.get("features") or []
    significant_features = [
        f for f in features
        if ((f.get("properties") or {}).get("changed_area_sqm") or 0) > 100
    ]
    return {
        "image_total_pixels": image.get("total_pixels"),
        "image_total_area_sqkm": _sqm_to_sqkm(image.get("total_area_sqm")),
        "cloud_before_pixels": cloud_before.get("cloud_pixels"),
        "cloud_before_area_sqkm": _sqm_to_sqkm(cloud_before.get("cloud_area_sqm")),
        "cloud_before_percentage": cloud_before.get("cloud_percentage"),
        "cloud_after_pixels": cloud_after.get("cloud_pixels"),
        "cloud_after_area_sqkm": _sqm_to_sqkm(cloud_after.get("cloud_area_sqm")),
        "cloud_after_percentage": cloud_after.get("cloud_percentage"),
        "snow_before_percentage": ((metadata.get("snow") or {}).get("before") or {}).get("snow_percentage"),
        "snow_after_percentage": ((metadata.get("snow") or {}).get("after") or {}).get("snow_percentage"),
        "snow_excluded_pixels": statistics.get("snow_excluded_pixels"),
        "cloud_scenario": cloud.get("scenario"),
        "cloud_data_quality": cloud.get("data_quality"),
        "feature_count": statistics.get("feature_count"),
        "changed_pixels": statistics.get("changed_pixels"),
        "changed_area_sqkm": _sqm_to_sqkm(statistics.get("changed_area_sqm")),
        "change_percentage_valid_area": statistics.get("change_percentage"),
        "valid_pixels": statistics.get("valid_pixels"),
        "valid_area_sqkm": _sqm_to_sqkm(statistics.get("valid_area_sqm")),
        "cloud_excluded_pixels": statistics.get("cloud_excluded_pixels"),
        "cloud_excluded_area_sqkm": _sqm_to_sqkm(statistics.get("cloud_excluded_area_sqm")),
        "significant_feature_count": len(significant_features),
    }


def fetch_output_files(cd_response: Dict[str, Any]) -> Dict[str, Optional[str]]:
    """Verify on disk the mask/overlay/heatmap image and .pgw/.prj georeference
    files the CD service wrote to `output_dir`, per the paths in its response.

    Returns a dict of file-kind -> local path, or None for any file the service
    listed but that isn't actually readable on disk.
    """
    files = cd_response.get("files") or {}
    fetched: Dict[str, Optional[str]] = {}
    for key in _OUTPUT_FILE_KEYS:
        path = files.get(key)
        if path and os.path.isfile(path):
            fetched[key] = path
        else:
            if path:
                logger.warning("CD output file '%s' listed but not found on disk: %s", key, path)
            fetched[key] = None
    return fetched


def run_change_detection(
    cd_config: ChangeDetectionConfig,
    pre_row: Dict[str, Any],
    post_row: Dict[str, Any],
    request_id: str,
    control_action: Callable[[], str | None] | None = None,
) -> Dict[str, Any]:
    """Run change detection for one resolved (pre, post) mosaic pair.

    `request_id` gets its own output subfolder so two concurrent queries can
    never overwrite each other's result files.
    """
    pre_path = pre_row["mosaic_path"]
    post_path = post_row["mosaic_path"]
    output_dir = os.path.join(cd_config.output_dir, request_id)

    # Not INFO: pipeline.py already logs an equivalent "Running change
    # detection for..." line (with the same request_id) right before calling
    # this, so a second one here would just be the same milestone twice.
    logger.debug(
        "run_change_detection: location=%r location_id=%s pre_date=%s (%s) post_date=%s (%s) request_id=%s",
        pre_row.get("location_name"), pre_row.get("location_id"),
        pre_row["acquisition_date"], pre_path, post_row["acquisition_date"], post_path, request_id,
    )

    # Never derive the user-facing output name from a raw NAS path. A live
    # path can contain a duplicated/nested folder or a neighbouring location;
    # the resolved catalog row is authoritative for the chatbot layer name.
    location = str(pre_row.get("location_name") or "location").strip()
    safe_location = re.sub(r"[^A-Za-z0-9_-]+", "_", location).strip("_-") or "location"
    pre_date = str(pre_row["acquisition_date"])
    post_date = str(post_row["acquisition_date"])
    model_name = cd_config.service_url.rstrip("/").rsplit("/", 1)[-1] or "change"
    model_name = re.sub(r"[^A-Za-z0-9_-]+", "_", model_name)
    file_id = f"{safe_location}_{pre_date}_{post_date}_{model_name}"
    cd_response = call_change_detection(cd_config, pre_path, post_path, output_dir, file_id=file_id, control_action=control_action)
    if cd_response.get("status") != "success":
        logger.error("run_change_detection: CD service status=%r, full response=%s", cd_response.get("status"), cd_response)
        raise ChangeDetectionError(f"CD service returned status={cd_response.get('status')!r}")

    result = {
        "location_name": pre_row.get("location_name"),
        "location_id": pre_row.get("location_id"),
        "pre_date": pre_row["acquisition_date"],
        "post_date": post_row["acquisition_date"],
        "pre_path": pre_path,
        "post_path": post_path,
        "request_id": request_id,
        "area_change_sq_km": compute_area_sqkm(cd_response),
        "area_change_sq_m": compute_area_sqm(cd_response),
        "total_area_sq_km": compute_total_area_sqkm(cd_response),
        "change_percentage": compute_change_percentage(cd_response),
        "geojson_stats": extract_geojson_stats(cd_response),
        "output_files": fetch_output_files(cd_response),
        "file_id": cd_response.get("file_id"),
        "model": model_name,
        "threshold": getattr(cd_config, "threshold", None),
        # Keep the exact service output root available to callers that need to
        # expose the complete chatbot-compatible artifact tree.
        "output_dir": output_dir,
        "pgw_used": cd_response.get("pgw_used"),
        "georeferencing": cd_response.get("georeferencing"),
        "alignment": cd_response.get("alignment"),
        "cloud": cd_response.get("cloud"),
    }
    geojson_path = os.path.join(output_dir, "geojson", f"{result['file_id'] or request_id}.geojson")
    if os.path.isfile(geojson_path):
        try:
            import json
            with open(geojson_path, "r", encoding="utf-8") as handle:
                result["geojson"] = json.load(handle)
        except (OSError, ValueError):
            logger.warning("Generated CD GeoJSON could not be read: %s", geojson_path)
    logger.info(
        "run_change_detection(request_id=%s): change_percentage=%s area_change_sq_km=%s",
        request_id, result["change_percentage"], result["area_change_sq_km"],
    )
    logger.debug("run_change_detection: result -> %s", {k: v for k, v in result.items() if k != "output_files"})
    return result
