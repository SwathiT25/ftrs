"""HTTP routes (thin handlers). The logic lives in geoint.modules.medium_resolution.reports.geojson_export."""

from __future__ import annotations

from fastapi import APIRouter, HTTPException, Response
from fastapi.responses import FileResponse
from typing import Optional
import io
from geoint.modules.medium_resolution.reports import geojson_export as svc

router = APIRouter(prefix="/assistant", tags=["assistant"])

@router.get("/cd-outputs/{file_id}/zip")
def cd_output_zip(
    file_id: str,
    location_name: Optional[str] = None,
    pre_date: Optional[str] = None,
    post_date: Optional[str] = None,
) -> Response:
    """Bundle the run as ``<location>_<before>_<after>/``.

    The shared writer emits the same portable ``images/``, ``change/``, and
    ``cloud/`` structure for chatbot downloads, review links, alert exports,
    and email attachments.
    """
    svc._validate_file_id(file_id)
    run_dir = svc._find_run_dir(file_id)
    if run_dir is None:
        raise HTTPException(status_code=404, detail="No change-detection run found for this id.")

    # Present the zip (filename and entry names) under the operator-facing
    # location/date base name, not the raw file_id that embeds a model or the
    # generic ``location`` placeholder.
    clean_id = svc._canonical_review_id(
        file_id,
        location_name=location_name,
        pre_date=pre_date,
        post_date=post_date,
    )

    buffer = io.BytesIO()
    if not svc.write_chatbot_change_zip(
        buffer,
        run_dir,
        file_id=file_id,
        location_name=location_name,
        pre_date=pre_date,
        post_date=post_date,
    ):
        raise HTTPException(status_code=404, detail="Nothing to zip for this change-detection run.")

    return Response(
        content=buffer.getvalue(),
        media_type="application/zip",
        headers={"Content-Disposition": f'attachment; filename="{clean_id}.zip"'},
    )


@router.get("/cd-outputs/{file_id}")
def cd_output_manifest(file_id: str) -> dict[str, bool]:
    """Which output files exist for a change-detection run, keyed by kind.

    The AI Assistant panel calls this after a query resolves to a
    `change_detection.file_id`, to know which of "before/after imagery",
    "change overlay", "cloud mask", and "change polygon" pieces it can
    actually fetch and render -- a partial/empty result (e.g. the run is
    still in progress, predates cloud detection, or never produced a
    GeoJSON) is a normal case, not an error.
    """
    svc._validate_file_id(file_id)
    return {kind: svc._resolve(file_id, kind) is not None for kind in svc.ALL_KINDS}


@router.get("/cd-outputs/{file_id}/{kind}")
def cd_output_file(file_id: str, kind: str):
    """Serve one output file's bytes (PNG), text (world file / .prj), or JSON
    (change polygon(s)). 404s when that piece doesn't exist for this run."""
    svc._validate_file_id(file_id)
    if kind not in svc.ALL_KINDS:
        raise HTTPException(status_code=404, detail=f"Unknown output kind: {kind!r}")
    path = svc._resolve(file_id, kind)
    if path is None:
        raise HTTPException(status_code=404, detail="Not found for this change-detection run.")
    media_type = "application/geo+json" if kind in {svc._GEOJSON_KIND, svc._CLOUD_GEOJSON_KIND, svc._SNOW_GEOJSON_KIND} else svc._KIND_LOCATIONS[kind][2]
    return FileResponse(path, media_type=media_type)
