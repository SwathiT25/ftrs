"""The backend half of the `imagery_catalog` feed: what the ingestion container needs to know, and where it hands its findings.

The container reads the NAS (read-only) and finds the pictures the database does not have yet; this side validates what it sends and registers it with
the same function the in-process NAS scan uses (`scanner.register_mosaics`), so both paths insert exactly the same rows. Nothing here reads the NAS.
"""
from __future__ import annotations

import logging
import re
from datetime import date
from typing import Any

from geoint.sdk.core.config import get_settings
from fortress.modules.imagery.ingestion.application import scanner

logger = logging.getLogger("geoint.fortress.ingestion.feed")
_FILE = scanner._MOSAIC_RE


class BadUnit(ValueError):
    pass


def known() -> dict[str, Any]:
    return {"places": scanner.known_mosaics(get_settings().mosaic_db_path)}


def _picture(p: Any) -> dict[str, Any]:
    if not isinstance(p, dict):
        raise BadUnit("a picture must be an object")
    try:
        d = date.fromisoformat(str(p["date"])).isoformat()
        zoom = int(p["zoom"])
        pgw = [float(x) for x in p["pgw"]]
        filename, path = str(p["filename"]), str(p["mosaic_path"])
    except (KeyError, TypeError, ValueError) as exc:
        raise BadUnit(f"malformed picture: {exc}") from exc
    if len(pgw) != 6 or not (0 <= zoom <= 30) or not _FILE.match(filename) or len(path) > 1000 or "\x00" in path + filename:
        raise BadUnit(f"malformed picture {filename!r}")
    def opt(key: str, cast):
        v = p.get(key)
        return None if v is None else cast(v)
    try:
        w, h, area = opt("width_px", int), opt("height_px", int), opt("total_area_sq_m", float)
    except (TypeError, ValueError) as exc:
        raise BadUnit(f"malformed size for {filename!r}") from exc
    return {"acq_date": d, "zoom": zoom, "filename": filename, "mosaic_path": path, "pgw": pgw, "width_px": w, "height_px": h, "total_area_sq_m": area}


def register(units: "list[dict[str, Any]]") -> dict[str, Any]:
    """One unit = one place with its NEW pictures. Idempotent: a picture the database has is skipped, so a re-sent unit adds nothing."""
    settings = get_settings()
    out = {"places": 0, "inserted": 0, "skipped_existing": 0, "rejected": []}
    for u in units:
        try:
            payload = u["payload"]
            place = str(payload["place"]).strip()
            if not place or len(place) > 200 or "/" in place or "\\" in place or place.startswith("."):
                raise BadUnit("bad place name")
            rows = sorted((_picture(p) for p in payload["pictures"]), key=lambda r: (r["acq_date"], r["zoom"]))
            if not rows or len(rows) > 5000:
                raise BadUnit("no pictures or too many")
        except (KeyError, TypeError, BadUnit) as exc:
            out["rejected"].append({"key": (u or {}).get("key") if isinstance(u, dict) else None, "reason": str(exc)})
            continue
        res = scanner.IngestResult(dataset="mosaics")
        scanner.register_mosaics(settings.mosaic_db_path, place, rows, res)
        out["places"] += 1
        out["inserted"] += res.inserted
        out["skipped_existing"] += res.skipped_existing
        if res.inserted:
            logger.info("imagery_catalog: %s gained %d picture(s)", place, res.inserted)
    if out["rejected"]:
        logger.warning("imagery_catalog: %d unit(s) rejected: %s", len(out["rejected"]), out["rejected"][:3])
    return out


def known_annotation_pairs() -> dict[str, Any]:
    return {"places": scanner.known_annotations(get_settings().mosaic_db_path)}


_CLASSES = {"Road", "Infrastructure", "Military Deployment", "Others", "Unclassified"}


def _shape(sh: Any) -> dict[str, Any]:
    if not isinstance(sh, dict):
        raise BadUnit("a shape must be an object")
    try:
        label, area, wkt = str(sh["feature_class"]).strip(), float(sh["area_sq_m"]), str(sh["geometry_wkt"])
    except (KeyError, TypeError, ValueError) as exc:
        raise BadUnit(f"malformed shape: {exc}") from exc
    if not label or len(label) > 120 or not wkt.upper().startswith(("POLYGON", "MULTIPOLYGON")) or len(wkt) > 2_000_000 or not (0 <= area < 1e12):
        raise BadUnit("malformed shape")
    return {"feature_class": label, "area_sq_m": area, "geometry_wkt": wkt}


def register_annotations(units: "list[dict[str, Any]]") -> dict[str, Any]:
    """One unit = one change pair of one place with its shapes. Idempotent (a pair that already has shapes is skipped)."""
    settings = get_settings()
    out: dict[str, Any] = {"stored": 0, "shapes": 0, "skipped": 0, "no_place": 0, "no_pictures": 0, "rejected": []}
    for u in units:
        try:
            payload = u["payload"]
            place = str(payload["place"]).strip()
            if not place or len(place) > 200 or "/" in place or "\\" in place or place.startswith("."):
                raise BadUnit("bad place name")
            before, after = date.fromisoformat(str(payload["before"])), date.fromisoformat(str(payload["after"]))
            shapes = [_shape(s) for s in payload["shapes"]]
            if not shapes or len(shapes) > 200_000:
                raise BadUnit("no shapes or too many")
        except (KeyError, TypeError, ValueError, BadUnit) as exc:
            out["rejected"].append({"key": u.get("key") if isinstance(u, dict) else None, "reason": str(exc)})
            continue
        res = scanner.IngestResult(dataset="annotations")
        what = scanner.register_annotation_pair(settings.mosaic_db_path, place, before, after, shapes, res)
        out[what if what != "stored" else "stored"] += 1
        out["shapes"] += res.inserted
        if what == "stored":
            logger.info("annotations: %s %s..%s stored %d shape(s)", place, before, after, res.inserted)
    return out
