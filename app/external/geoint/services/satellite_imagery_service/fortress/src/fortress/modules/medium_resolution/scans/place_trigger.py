"""Temporary comparisons (Processing -> Change detection): two pictures of your own, or a drawn / uploaded area compared between two dates.

It is the same engine every other comparison uses (``run_change_detection``: the Fortress scan, the chatbot): the two pictures are handed to the model service as files and
the result is the model's own output. **Nothing is written to the database**: no place, no scan item, no imagery record, no alert, no history. Each comparison is a folder under
``<change outputs>/_analyses/<id>/`` that holds its pictures, its result files and a small ``meta.json``; it is listed in the person's own list for a limited time
(``FORTRESS_ANALYSIS_TTL_DAYS``, default 7) and then the whole folder is deleted (also at once when the person deletes it). Without a position the polygons are in picture
pixels, so the result is shown on the picture; with one (a GeoTIFF / world file, or a satellite area) it is placed on the map.
"""
from __future__ import annotations

import json
import logging
import os
import shutil
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

from PIL import Image

from geoint.sdk.core.live_change_detection import ChangeDetectionError, run_change_detection
from geoint.sdk.core.live_config import ChangeDetectionConfig
from fortress.modules.imagery.uploads.application.imagery_upload import IMAGE_SUFFIXES, UploadError, convert_to_mosaic, inspect_image, max_file_bytes, max_pixels
from geoint.sdk.core.ops_schema import new_id, with_ops_read

logger = logging.getLogger("geoint.fortress.analysis")

_POOL = ThreadPoolExecutor(max_workers=2, thread_name_prefix="fortress-analysis")
_LOCK = threading.RLock()
_INFLIGHT: set[str] = set()                 # comparisons this process is running right now


def ttl_days() -> float:
    try:
        return max(0.01, float(os.environ.get("FORTRESS_ANALYSIS_TTL_DAYS", "7")))
    except ValueError:
        return 7.0


def per_owner_limit() -> int:
    try:
        return max(1, int(os.environ.get("FORTRESS_ANALYSIS_MAX_RUNNING", "2")))
    except ValueError:
        return 2


def analyses_root() -> Path:
    base = Path(os.environ.get("FORTRESS_CHANGE_OUTPUT_ROOT", "/app/fortress/change-outputs")).expanduser()
    return base / "_analyses"          # not a place/date/run folder, so the scan-output retention never looks inside


def _utc_now() -> datetime:
    return datetime.now(timezone.utc).replace(tzinfo=None)


def _service_config(output_dir: Path, model: str | None, threshold: float | None) -> tuple[ChangeDetectionConfig, str, float | None]:
    row = with_ops_read(lambda conn: conn.execute("SELECT change_model, change_threshold FROM monitoring_scan_config WHERE config_id = 'default'").fetchone())
    chosen = (model or (row[0] if row else None) or os.environ.get("GEOINT_CD_MODELS", "mccanet").split(",")[0]).strip()
    level = threshold if threshold is not None else (float(row[1]) if row and row[1] is not None else None)
    base = os.environ.get("GEOINT_CHANGE_DETECTION_URL", "http://127.0.0.1:8000").rstrip("/")
    cfg = ChangeDetectionConfig(
        service_url=f"{base}/predict_paths/{chosen}", output_dir=str(output_dir), generate_outputs=True,
        request_timeout_s=float(os.environ.get("FORTRESS_CHANGE_REQUEST_TIMEOUT_S", os.environ.get("CD_REQUEST_TIMEOUT_S", "1800"))), threshold=level)
    return cfg, chosen, level


def _prepare(source: Path, name: str, target: Path) -> tuple[int, int]:
    """Check one picture and save it as a plain PNG for the model service. Returns its size."""
    if Path(name).suffix.lower() not in IMAGE_SUFFIXES:
        raise UploadError("bad_type", f"{name}: only GeoTIFF, PNG and JPG pictures can be compared.")
    if source.stat().st_size > max_file_bytes():
        raise UploadError("too_large", f"{name} is too large; the limit is {max_file_bytes() // (1024 * 1024)} MB.")
    Image.MAX_IMAGE_PIXELS = max_pixels()
    try:
        with Image.open(source) as img:
            if img.width * img.height > max_pixels():
                raise UploadError("too_many_pixels", f"{name} has too many pixels; the limit is {max_pixels() // 1_000_000} megapixels.")
            size = img.size
            img.convert("RGB").save(target, format="PNG")
    except UploadError:
        raise
    except Exception as exc:  # noqa: BLE001 - not a picture, or one that cannot be decoded
        raise UploadError("unreadable", f"{name} could not be read as a picture.") from exc
    return size


# ---------------------------------------------------------------------------------------------------- the registry: one folder + meta.json per comparison
def _folder(analysis_id: str) -> Path:
    safe = "".join(ch for ch in str(analysis_id) if ch.isalnum() or ch in "-_")
    return analyses_root() / safe


def _meta_path(analysis_id: str) -> Path:
    return _folder(analysis_id) / "meta.json"


def _read(analysis_id: str) -> dict[str, Any] | None:
    try:
        return json.loads(_meta_path(analysis_id).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None


def _write(record: dict[str, Any]) -> None:
    """Atomic: write beside, then rename, so a reader never sees half a file."""
    path = _meta_path(record["analysis_id"])
    tmp = path.with_name(".meta.json.part")
    with _LOCK:
        tmp.write_text(json.dumps(record, default=str), encoding="utf-8")
        os.replace(tmp, path)


def _update(analysis_id: str, **fields: Any) -> dict[str, Any] | None:
    with _LOCK:
        record = _read(analysis_id)
        if record is None:
            return None                            # deleted while it ran: nothing to update
        record.update(fields)
        _write(record)
        return record


def _all() -> list[dict[str, Any]]:
    root = analyses_root()
    if not root.is_dir():
        return []
    out = []
    for path in root.glob("*/meta.json"):
        try:
            out.append(json.loads(path.read_text(encoding="utf-8")))
        except (OSError, ValueError):
            continue
    return out


def create_record(*, owner: str | None, kind: str, label: str, stats: dict[str, Any]) -> dict[str, Any]:
    """Make the folder and record the comparison as running. Returns the record."""
    analysis_id = new_id()
    folder = _folder(analysis_id)
    (folder / "input").mkdir(parents=True, exist_ok=True)
    now = _utc_now()
    record = {"analysis_id": analysis_id, "owner": owner, "kind": kind, "label": (label or "Comparison")[:120], "status": "running", "model": None, "threshold": None,
              "file_id": None, "stats": stats, "error": None, "created_at": now.isoformat(sep=" "), "expires_at": (now + timedelta(days=ttl_days())).isoformat(sep=" ")}
    _write(record)
    _INFLIGHT.add(analysis_id)
    return record


def running_for(owner: str | None) -> int:
    return sum(1 for r in _all() if r.get("owner") == owner and r.get("status") == "running" and r["analysis_id"] in _INFLIGHT)


def ensure_capacity(owner: str | None) -> None:
    purge_expired()
    if running_for(owner) >= per_owner_limit():
        raise UploadError("busy", f"You already have {per_owner_limit()} comparisons running. Wait for one to finish.")


def _try_located(source: Path, name: str, world: Path | None, prj: Path | None, crs: str | None, png: Path, pgw: Path) -> tuple[int, int] | None:
    """When the picture has a position (a GeoTIFF, or a PNG/JPG with its world file) save it as a north-up WGS84 PNG with a ``.pgw`` beside it, which is how the
    model service finds the position. Returns its size, or ``None`` when the picture has no position."""
    if source.suffix.lower() not in IMAGE_SUFFIXES:
        raise UploadError("bad_type", f"{name}: only GeoTIFF, PNG and JPG pictures can be compared.")
    georef = inspect_image(source, name, world, prj, crs)
    if georef.needs_crs:
        raise UploadError("needs_crs", georef.message)
    if not georef.located:
        return None
    done = convert_to_mosaic(source, world, prj, crs, georef, png, pgw)
    return int(done["width"]), int(done["height"])


def start_unlocated(*, owner: str | None, label: str, before: tuple[str, Path], after: tuple[str, Path], model: str | None = None, threshold: float | None = None,
                    background: bool = True, before_world: Path | None = None, after_world: Path | None = None, before_prj: Path | None = None,
                    after_prj: Path | None = None, crs: str | None = None, before_date: str | None = None, after_date: str | None = None) -> dict[str, Any]:
    """Validate the two pictures, record the analysis as running and run it (in the background by default). Returns the record.

    Pictures that carry a position (GeoTIFF, or PNG/JPG with a world file) are compared ON the map grid and the result is georeferenced; both must have one, or neither."""
    ensure_capacity(owner)
    analysis_id = new_id()
    folder = _folder(analysis_id)
    inputs = folder / "input"
    inputs.mkdir(parents=True, exist_ok=True)
    try:
        before_size = _try_located(before[1], before[0], before_world, before_prj, crs, inputs / "before.png", inputs / "before.pgw")
        after_size = _try_located(after[1], after[0], after_world, after_prj, crs, inputs / "after.png", inputs / "after.pgw")
        if (before_size is None) != (after_size is None):
            side = "before" if before_size is None else "after"
            raise UploadError("one_located", f"Only one of the two pictures has a position (the {side} picture has none). Give both a position (a GeoTIFF, or a world file for each), or compare both without.")
        located = before_size is not None
        if before_size is None:
            before_size = _prepare(before[1], before[0], inputs / "before.png")
            after_size = _prepare(after[1], after[0], inputs / "after.png")
    except Exception:
        shutil.rmtree(folder, ignore_errors=True)
        raise
    warnings: list[str] = []
    if before_size != after_size:
        warnings.append(f"The pictures have different sizes ({before_size[0]}x{before_size[1]} and {after_size[0]}x{after_size[1]}); they are resized to match, "
                        "so differences in framing can show up as change.")
    stats = {"located": located, "warnings": warnings, "before": {"name": before[0], "size": list(before_size)}, "after": {"name": after[0], "size": list(after_size)},
             "before_date": before_date, "after_date": after_date, "source": "pictures"}
    now = _utc_now()
    record = {"analysis_id": analysis_id, "owner": owner, "kind": "located" if located else "unlocated", "label": (label or "Comparison")[:120], "status": "running",
              "model": None, "threshold": None, "file_id": None, "stats": stats, "error": None, "created_at": now.isoformat(sep=" "),
              "expires_at": (now + timedelta(days=ttl_days())).isoformat(sep=" ")}
    _write(record)
    _INFLIGHT.add(analysis_id)
    job = lambda: _run(analysis_id, folder, label or "Comparison", model, threshold, stats)       # noqa: E731
    if background:
        _POOL.submit(job)
    else:
        job()
    return get(analysis_id) or {"analysis_id": analysis_id}


def _run(analysis_id: str, folder: Path, label: str, model: str | None, threshold: float | None, stats: dict[str, Any], polygon: Any = None) -> None:
    try:
        compare_and_store(analysis_id, folder, label, model, threshold, stats, polygon)
    finally:
        _INFLIGHT.discard(analysis_id)


def _keep_cloud(result: dict[str, Any], folder: Path, polygon: Any, produced: dict[str, str]) -> dict[str, Any]:
    """Keep what the engine found about cloud: the outlines of each picture (``cloud.geojson``, cut to the area when there is one), a tinted picture of each mask for the
    picture view, and the percentages (inside the area when there is one, else of the whole picture). Returns the figures for the record."""
    gstats = result.get("geojson_stats") or {}
    info: dict[str, Any] = {"before_percent": gstats.get("cloud_before_percentage"), "after_percent": gstats.get("cloud_after_percentage"),
                            "scenario": gstats.get("cloud_scenario"), "quality": gstats.get("cloud_data_quality"), "feature_count": 0}
    out = Path(str(result.get("output_dir") or ""))
    file_id = result.get("file_id")
    path = out / "geojson" / f"{file_id}_cloud.geojson" if file_id else None
    if path is not None and path.is_file():
        try:
            payload = json.loads(path.read_text(encoding="utf-8"))
            features = list(payload.get("features") or [])
        except (OSError, ValueError):
            features = []
        if polygon is not None:
            from geoint.sdk.core import clip
            from geoint.sdk.core.aoi_shapes import geodesic_area_m2

            features = clip.clip_cloud_features(features, polygon)
            whole = geodesic_area_m2(polygon)
            for side in ("before", "after"):                                    # the share of THE AREA that is cloud, not of the whole downloaded frame
                covered = sum(float((f.get("properties") or {}).get("cloud_area_sqm") or 0) for f in features if (f.get("properties") or {}).get("cloud_side") == side)
                if whole > 0 and info.get(f"{side}_percent") is not None:
                    info[f"{side}_percent"] = round(min(100.0, covered / whole * 100.0), 2)
        (folder / "cloud.geojson").write_text(json.dumps({"type": "FeatureCollection", "features": features}), encoding="utf-8")
        produced["cloud_geojson"] = "cloud.geojson"
        info["feature_count"] = len(features)
    for side in ("before", "after"):                                            # a see-through sky-blue picture of each mask, for the picture view
        mask = out / "cloud" / f"{file_id}_cloud_{side}.png" if file_id else None
        if mask is None or not mask.is_file():
            continue
        try:
            with Image.open(mask) as img:
                gray = img.convert("L")
                alpha = gray.point(lambda v: 170 if v > 0 else 0)
                tint = Image.new("RGBA", gray.size, (56, 189, 248, 0))
                tint.putalpha(alpha)
                tint.save(folder / f"cloud_{side}.png", format="PNG")
            produced[f"cloud_{side}"] = f"cloud_{side}.png"
        except Exception:  # noqa: BLE001 - a picture of the mask is a convenience; the outlines are what matter
            logger.warning("Could not tint the %s cloud mask of %s", side, folder.name)
    return info


def _keep_snow(result: dict[str, Any], folder: Path, polygon: Any, produced: dict[str, str]) -> dict[str, Any]:
    """Keep what the engine found about snow, like ``_keep_cloud``: the outlines of each picture (``snow.geojson``, cut to the area when there is one), a tinted picture of
    each mask for the picture view, and the percentages. Returns the figures for the record (empty percentages when snow detection did not run)."""
    gstats = result.get("geojson_stats") or {}
    info: dict[str, Any] = {"before_percent": gstats.get("snow_before_percentage"), "after_percent": gstats.get("snow_after_percentage"), "feature_count": 0}
    out = Path(str(result.get("output_dir") or ""))
    file_id = result.get("file_id")
    path = out / "snow" / f"{file_id}_snow.geojson" if file_id else None
    if path is not None and path.is_file():
        try:
            features = list(json.loads(path.read_text(encoding="utf-8")).get("features") or [])
        except (OSError, ValueError):
            features = []
        if polygon is not None:
            from geoint.sdk.core import clip
            from geoint.sdk.core.aoi_shapes import geodesic_area_m2

            features = clip.clip_cloud_features(features, polygon, kind="snow")
            whole = geodesic_area_m2(polygon)
            for side in ("before", "after"):
                covered = sum(float((f.get("properties") or {}).get("snow_area_sqm") or 0) for f in features if (f.get("properties") or {}).get("snow_side") == side)
                if whole > 0 and info.get(f"{side}_percent") is not None:
                    info[f"{side}_percent"] = round(min(100.0, covered / whole * 100.0), 2)
        (folder / "snow.geojson").write_text(json.dumps({"type": "FeatureCollection", "features": features}), encoding="utf-8")
        produced["snow_geojson"] = "snow.geojson"
        info["feature_count"] = len(features)
    for side in ("before", "after"):
        mask = out / "snow" / f"{file_id}_snow_{side}.png" if file_id else None
        if mask is None or not mask.is_file():
            continue
        try:
            with Image.open(mask) as img:
                gray = img.convert("L")
                tint = Image.new("RGBA", gray.size, (217, 70, 239, 0))        # fuchsia: apart from the sky-blue cloud
                tint.putalpha(gray.point(lambda v: 170 if v > 0 else 0))
                tint.save(folder / f"snow_{side}.png", format="PNG")
            produced[f"snow_{side}"] = f"snow_{side}.png"
        except Exception:  # noqa: BLE001 - a picture of the mask is a convenience; the outlines are what matter
            logger.warning("Could not tint the %s snow mask of %s", side, folder.name)
    return info


def compare_and_store(analysis_id: str, folder: Path, label: str, model: str | None, threshold: float | None, stats: dict[str, Any], polygon: Any = None) -> None:
    """Run the shared engine on ``folder/input/before.png`` and ``after.png`` (a ``.pgw`` beside each when they have a position) and keep the result in the folder.
    ``polygon`` (an area comparison) cuts the result to the shape before anything is kept."""
    try:
        cfg, chosen, level = _service_config(folder, model, threshold)
        safe = "".join(ch if ch.isalnum() or ch in "_-" else "_" for ch in label).strip("_-") or "comparison"
        result = run_change_detection(
            cfg,
            {"location_id": None, "location_name": safe, "mosaic_path": str(folder / "input" / "before.png"), "acquisition_date": "before"},
            {"location_id": None, "location_name": safe, "mosaic_path": str(folder / "input" / "after.png"), "acquisition_date": "after"},
            "out")                                                          # "out" is not a run id, so the retention sweep ignores this folder
        if polygon is not None:
            from geoint.sdk.core import clip

            clip.clip_result(result, polygon)
        gstats = result.get("geojson_stats") or {}
        produced: dict[str, str] = {}                                         # kind -> path inside this comparison's folder (only what really sits there)
        for kind, path in (result.get("output_files") or {}).items():
            try:
                if path and Path(path).is_file():
                    produced[str(kind)] = str(Path(path).resolve().relative_to(folder.resolve()))
            except ValueError:
                continue
        produced["before"], produced["after"] = "input/before.png", "input/after.png"
        for side in ("before", "after"):                                        # a picture with a position has its world file beside it: the review viewer needs it to place the picture
            if (folder / "input" / f"{side}.pgw").is_file():
                produced[f"{side}_pgw"] = f"input/{side}.pgw"
        stats["cloud"] = _keep_cloud(result, folder, polygon, produced)
        stats["snow"] = _keep_snow(result, folder, polygon, produced)
        collection = result.get("geojson")
        if collection and "geojson" not in produced and (collection.get("features") if isinstance(collection, dict) else None) is not None:
            (folder / "changes.geojson").write_text(json.dumps(collection), encoding="utf-8")       # the changed areas, in map coordinates when the pictures have a position
            produced["geojson"] = "changes.geojson"
        stats.update({
            "files": produced,
            "change_percentage": result.get("change_percentage"),
            "feature_count": gstats.get("feature_count"),
            "file_id": result.get("file_id"),
            "alignment": result.get("alignment"),
            "georeferencing": result.get("georeferencing"),
        })
        _update(analysis_id, status="completed", model=chosen, threshold=level, file_id=result.get("file_id"), stats=stats)
        try:
            _record_analysis_item(analysis_id)
        except Exception:  # noqa: BLE001 - history must never fail a comparison
            logger.exception("Could not add processing comparison %s to the change history", analysis_id)
    except Exception as exc:  # noqa: BLE001 - whatever failed is shown to the person; nothing else is touched
        logger.exception("Comparison %s failed", analysis_id)
        message = str(exc) if isinstance(exc, (ChangeDetectionError, UploadError)) else f"{type(exc).__name__}: {exc}"
        _update(analysis_id, status="failed", error=message[:600], stats=stats)


def _record_analysis_item(analysis_id: str) -> None:
    """Put a finished Processing comparison in the shared keyword-tagged history.

    Processing results used to live only in this folder (and the person's
    session), so Administration → Change history could not see them. The
    analysis folder and its polygons stay as they are; this only adds a search
    and download record with keyword `processing`.
    """
    from geoint.sdk.core import change_items

    record = get(analysis_id)
    if not record:
        return
    stats = dict(record.get("stats") or {})
    before, after = record.get("before_date"), record.get("after_date")
    label = str(record.get("label") or "Processing")
    geojson = None
    try:
        path = folder_of(analysis_id) / "changes.geojson"
        if path.is_file():
            geojson = json.loads(path.read_text(encoding="utf-8"))
    except Exception:  # noqa: BLE001 - the polygons are optional for the history row
        geojson = None
    change_items.store_item(
        item_id=f"processing:{analysis_id}", keyword="processing", owner=record.get("owner"),
        title=f"{label}" + (f": {before} → {after}" if before and after else " (pictures)"),
        summary=f"{round(float(stats.get('change_percentage') or 0), 2)}% changed · {stats.get('feature_count') or 0} areas",
        payload={
            "analysis_id": analysis_id, "file_id": record.get("file_id"), "model": record.get("model"),
            "before_date": str(before), "after_date": str(after), "kind": record.get("kind"),
            "source": stats.get("source"), "change_percentage": stats.get("change_percentage"),
            "feature_count": stats.get("feature_count"), "expires_at": str(record.get("expires_at") or ""),
        },
        geojson=geojson,
    )


def get(analysis_id: str) -> dict[str, Any] | None:
    return _read(analysis_id)


def list_for(owner: str | None, *, everyone: bool = False, limit: int = 50) -> list[dict[str, Any]]:
    purge_expired()
    rows = [r for r in _all() if everyone or r.get("owner") == owner]
    rows.sort(key=lambda r: r.get("created_at") or "", reverse=True)
    return rows[:limit]


def folder_of(analysis_id: str) -> Path:
    return _folder(analysis_id)


def file_for(analysis_id: str, kind: str) -> Path | None:
    """One stored picture of a comparison (``before``, ``after``, the engine's overlay / mask / heatmap ...). Only names this comparison recorded are served."""
    record = get(analysis_id)
    relative = ((record or {}).get("stats") or {}).get("files", {}).get(kind)
    if not relative:
        return None
    folder = _folder(analysis_id).resolve()
    path = (folder / relative).resolve()
    try:
        path.relative_to(folder)
    except ValueError:
        return None
    return path if path.is_file() else None


def delete(analysis_id: str) -> bool:
    folder = _folder(analysis_id)
    if not _meta_path(analysis_id).is_file():
        return False
    with _LOCK:
        shutil.rmtree(folder, ignore_errors=True)
    _INFLIGHT.discard(analysis_id)
    return True


def purge_expired() -> int:
    """Remove the comparisons whose time is up (the whole folder). Returns how many went."""
    now = _utc_now()
    removed = 0
    with _LOCK:
        for record in _all():
            analysis_id = record["analysis_id"]
            if record.get("status") == "running" and analysis_id not in _INFLIGHT:
                # marked "running" but this process is not running it: a restart cut it off, and it must not block the owner's limit for ever
                _update(analysis_id, status="failed", error="Interrupted by a restart; run it again.")
                continue
            try:
                expired = datetime.fromisoformat(str(record.get("expires_at"))) < now
            except ValueError:
                expired = False
            if expired and record.get("status") != "running":
                shutil.rmtree(_folder(analysis_id), ignore_errors=True)
                removed += 1
        root = analyses_root()
        if root.is_dir():                            # a folder with no meta.json (a start that crashed) is removed after a day
            for path in root.iterdir():
                if path.is_dir() and not (path / "meta.json").exists() and time.time() - path.stat().st_mtime > 86400:
                    shutil.rmtree(path, ignore_errors=True)
    return removed
