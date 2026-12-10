"""Aircraft counting for watched places: the scan hook, manual runs, review, alerts and e-mail.

One run = one place and one picture date. The scan calls `count_for_scan_item` once the picture of a place is ready; it never raises into the scan (a problem is stored on the run:
`failed`, `no_model`, `no_picture`). A run is idempotent per place and picture date, so a retried scan item does not count twice. "No aircraft found" is only trusted together with
how much of the ground could be seen (`visible_percent`), and a missing model is `no_model`, never a count of zero.
"""
from __future__ import annotations

import html
import logging
import os
import threading
from datetime import date, datetime, timedelta, timezone
from typing import Any, Optional

from geoint.sdk import host
from geoint.sdk.core import alerts_service as alerts
from geoint.sdk.core import flight_detection as engine

from fortress.modules.medium_resolution.flight_detection.rules import thresholds as rules
from fortress.modules.medium_resolution.flight_detection.results import store

logger = logging.getLogger("geoint.fortress.flight")
EMAIL_LISTED = 10
_inflight: set[int] = set()
_inflight_lock = threading.Lock()


def deep_link(location_id: Optional[int] = None, run_id: Optional[str] = None) -> str:
    q = "&".join(p for p in (f"place={location_id}" if location_id else "", f"run={run_id}" if run_id else "") if p)
    return "/#/aircraft" + (f"?{q}" if q else "")


def enabled_for(location_id: int) -> bool:
    """Is this place counted by the scan? (master switch on AND the place switched on)"""
    try:
        return bool(store.get_settings()["enabled"]) and store.place_enabled(int(location_id))
    except Exception:  # noqa: BLE001 - a settings read problem must not stop a scan
        logger.exception("aircraft: could not read the switch of place %s", location_id)
        return False


class _OnePicture:
    def __init__(self, picture_id: str, path: str, day: date):
        self._pics = [engine.Picture(picture_id, path, day)]

    def pictures(self, area: Any, day: date) -> list[Any]:
        return self._pics


def _inside(dets: list[Any], polygon: Any) -> list[Any]:
    """A polygon place is judged inside its own shape (a box without a position cannot be judged and is kept)."""
    if polygon is None:
        return dets
    from shapely.geometry import Point

    return [d for d in dets if d.lon is None or d.lat is None or polygon.contains(Point(d.lon, d.lat))]


def _execute(run_id: str, location_id: int, place_name: str, picture_date: date, picture_path: str, polygon: Any, source: str, send_email: bool, detector: Any = None) -> dict[str, Any]:
    """Count one picture and store the outcome on the run. Never raises."""
    settings = store.get_settings()
    min_conf = float(settings["min_confidence"])
    det = detector or engine.InferenceDetector(min_confidence=min_conf)
    try:
        result = engine.run_flight_detection({}, picture_date, _OnePicture(run_id, picture_path, picture_date), det, min_confidence=min_conf)
        kept = _inside(result.detections, polygon)
        if not result.sizes:                                   # the one picture never came back: that is a failure, not "no aircraft"
            store.finish_run(run_id, "failed", model=det.name, model_version=det.version, gaps=result.gaps, error=(result.gaps[0] if result.gaps else "The picture could not be processed"))
        else:
            store.finish_run(run_id, "completed", model=result.model, model_version=result.model_version, min_confidence=min_conf, visible_percent=result.visible_percent,
                             size=next(iter(result.sizes.values())), gaps=result.gaps,
                             detections=[{"label": d.label, "confidence": d.confidence, "lon": d.lon, "lat": d.lat, "box": list(d.box) if d.box else None, "polygon": d.polygon, "in_cloud": d.in_cloud} for d in kept])
    except engine.DetectorNotConfigured as exc:
        store.finish_run(run_id, "no_model", error=str(exc)[:500])
        logger.warning("aircraft: no model for place %s: %s", location_id, exc)
    except Exception as exc:  # noqa: BLE001
        logger.exception("aircraft: counting failed for place %s", location_id)
        store.finish_run(run_id, "failed", error=f"{type(exc).__name__}: {exc}"[:500])
    run = store.get_run(run_id) or {"flight_run_id": run_id, "status": "failed"}
    if run.get("status") == "completed":
        try:
            run["alert"] = _alert(run, place_name, source, send_email, settings)
        except Exception:  # noqa: BLE001 - the count is saved; an alert problem is logged, not lost silently
            logger.exception("aircraft: alert step failed for run %s", run_id)
    return run


# ------------------------------------------------------------------------------------------------------------ the scan hook
def count_for_scan_item(item: dict[str, Any], location: dict[str, Any], imagery_run_id: Optional[str], picture_date: str, picture_path: str, polygon: Any, send_email: bool) -> Optional[dict[str, Any]]:
    """Called by the daily scan after the picture of a place is ready, for places switched on. Returns the run, or None when there is nothing to do. Never raises."""
    try:
        lid = int(item["location_id"])
        if not enabled_for(lid):
            return None
        day = date.fromisoformat(str(picture_date)[:10])
        run_id, created = store.begin_run(lid, day, imagery_run_id, picture_path, "scan", str(item.get("item_id") or item.get("scan_item_id") or "") or None, None)
        if not created:
            return store.get_run(run_id)                       # already counted for this picture
        return _execute(run_id, lid, str(location["location_name"]), day, picture_path, polygon, "scan", send_email)
    except Exception:  # noqa: BLE001
        logger.exception("aircraft: scan hook failed")
        return None


# ------------------------------------------------------------------------------------------------------------ manual run
class NoPicture(LookupError):
    pass


def start_manual(location_id: int, picture_date: Optional[str], actor: Optional[str], force: bool = False) -> dict[str, Any]:
    """Count the latest picture of a place (or one date) now, in the background. Returns the run (status running); poll the place's runs for the result."""
    from fortress.modules.medium_resolution.daily_scan.application import pipeline as scan

    day_text = picture_date[:10] if picture_date else date.today().isoformat()

    def find(conn: Any) -> Optional[tuple[dict[str, Any], dict[str, Any]]]:
        loc = scan._location_context(conn, location_id)
        if not loc:
            return None
        entry = scan._find_requested_imagery(conn, location_id, loc["aoi_id"], day_text, exact=True) if picture_date else scan._latest_after(conn, location_id, loc["aoi_id"], day_text)
        return (loc, entry) if entry else None

    found = host.ops_read(find)
    if not found:
        raise NoPicture("This place has no picture" + (f" for {picture_date}." if picture_date else " yet."))
    loc, entry = found
    path = scan._imagery_image_path(entry)
    if path is None:
        raise NoPicture("The picture file of this place is not available.")
    day = date.fromisoformat(str(entry["acquisition_date"])[:10])
    with _inflight_lock:
        if location_id in _inflight:
            raise RuntimeError("A count for this place is already running.")
        _inflight.add(location_id)
    try:
        run_id, created = store.begin_run(location_id, day, entry["imagery_run_id"], str(path), "manual", None, actor, force=force)
    except Exception:
        with _inflight_lock:
            _inflight.discard(location_id)
        raise
    if not created:
        with _inflight_lock:
            _inflight.discard(location_id)
        return store.get_run(run_id) or {}
    polygon = scan.aoi_polygon(loc)

    def work() -> None:
        try:
            _execute(run_id, location_id, str(loc["location_name"]), day, str(path), polygon, "manual", False)
        finally:
            with _inflight_lock:
                _inflight.discard(location_id)
    threading.Thread(target=work, name=f"aircraft-{location_id}", daemon=True).start()
    return store.get_run(run_id) or {}


# ------------------------------------------------------------------------------------------------------------ alerts
def _alert(run: dict[str, Any], place_name: str, source: str, send_email: bool, s: dict[str, Any]) -> Optional[dict[str, Any]]:
    """Compare with the previous clear observation and, when a rule fires, raise ONE in-app alert for the run and (optionally) one e-mail."""
    if source != "scan" or not s.get("alert_enabled"):
        return None
    day = date.fromisoformat(run["picture_date"][:10])
    if day < date.today() - timedelta(days=int(s["alert_recent_days"])):
        return None                                           # history (a late scan or a re-count), not news
    prev = store.previous_clear(int(run["location_id"]), day, float(s["min_visible_percent"]))
    count = int(run["count"])
    verdicts = rules.evaluate(count, prev["count"] if prev else None, prev["picture_date"][:10] if prev else None, s)
    if not verdicts:
        return None
    title = rules.title_of(place_name, count, verdicts, prev["count"] if prev else None)
    key = f"aircraft:{run['flight_run_id']}"
    link = deep_link(int(run["location_id"]), run["flight_run_id"])
    alert_id, created = alerts.create_notice_alert_record(source=alerts.AIRCRAFT_SOURCE, key=key, title=title, before_date=prev["picture_date"][:10] if prev else None,
                                                          after_date=day.isoformat(), deep_link=link, count=count, location_id=int(run["location_id"]))
    out = {"alert_id": alert_id, "created": created, "title": title, "rules": [v.rule for v in verdicts], "emailed": False}
    if created and send_email:
        sent, err = _email(title, place_name, run, prev, verdicts, link)
        out.update(emailed=sent, email_error=err)
        try:
            alerts.update_fortress_alert_delivery(key, email_sent=sent, email_error=err or None)
        except Exception:  # noqa: BLE001
            logger.exception("aircraft: could not record the e-mail state of %s", key)
    return out


def _public_base() -> str:
    return (os.environ.get("GEOINT_PUBLIC_BASE_URL") or os.environ.get("FORTRESS_PUBLIC_BASE_URL") or "").rstrip("/")


def _email(title: str, place: str, run: dict[str, Any], prev: Optional[dict[str, Any]], verdicts: list[rules.Verdict], link: str) -> tuple[bool, str]:
    dets = [d for d in store.detections_of(run["flight_run_id"]) if d["review"] != "rejected"]
    seen = f"{run['visible_percent']:.0f}% of the ground visible" if run.get("visible_percent") is not None else "visibility not measured"
    lines = [title, ""] + [f"- {v.text}" for v in verdicts] + [f"Picture of {run['picture_date'][:10]}, {seen}. Model {run.get('model') or '?'} {run.get('model_version') or ''}.", ""]
    items = []
    for d in dets[:EMAIL_LISTED]:
        where = f" at {d['lat']:.5f}, {d['lon']:.5f}" if d.get("lat") is not None else ""
        lines.append(f"  {d['label']} {d['confidence']:.0%}{where}{' (under cloud)' if d['in_cloud'] else ''}")
        items.append(f"<li>{html.escape(d['label'])} {d['confidence']:.0%}{html.escape(where)}{' (under cloud)' if d['in_cloud'] else ''}</li>")
    if len(dets) > EMAIL_LISTED:
        lines.append(f"  … and {len(dets) - EMAIL_LISTED} more")
        items.append(f"<li>… and {len(dets) - EMAIL_LISTED} more</li>")
    url = f"{_public_base()}{link}" if _public_base() else ""
    body = "\n".join(lines) + (f"\nOpen the Aircraft page: {url}\n" if url else "\n")
    page = (f"<h3 style='margin:0 0 6px'>{html.escape(title)}</h3><ul>" + "".join(f"<li>{html.escape(v.text)}</li>" for v in verdicts) + "</ul>"
            f"<p>Picture of {html.escape(run['picture_date'][:10])}, {html.escape(seen)}.</p><ul>{''.join(items)}</ul>"
            + (f"<p><a href='{html.escape(url)}'>Open the Aircraft page</a></p>" if url else ""))
    try:
        return alerts.send_notice_email(title, body, page)
    except Exception as exc:  # noqa: BLE001
        logger.exception("aircraft alert e-mail failed")
        return False, str(exc)[:300]


# ------------------------------------------------------------------------------------------------------------ status + upload
def model_status() -> dict[str, Any]:
    return engine.InferenceDetector().info()


def analyse_upload(raw: bytes, filename: str, pgw_text: Optional[str], min_confidence: Optional[float]) -> dict[str, Any]:
    """Count aircraft in an uploaded picture. Nothing is stored; the answer holds boxes in picture pixels (and positions when the picture has one)."""
    conf = float(min_confidence) if min_confidence is not None else float(store.get_settings()["min_confidence"])
    return engine.InferenceDetector().detect_bytes(raw, filename, pgw_text, conf)
