"""Night-light monitoring for watched places: register what the collector delivers, measure the places, judge each night against the place's own normal, raise alerts.

One run = one registered night (and version). It never raises into the delivery: a problem is stored on the run (`failed`). A night older than `alert_recent_days` is history
(a back-fill), so it stores numbers and events but raises no alert and sends no e-mail. One in-app alert per place, night and rule; ONE e-mail per night.
"""
from __future__ import annotations

import html
import logging
import os
import threading
from datetime import date, datetime, timedelta, timezone
from typing import Any, Optional

from geoint.sdk.core import alerts_service as alerts
from geoint.sdk.core import nightlight as engine

from fortress.modules.nightlight.domain import rules
from fortress.modules.nightlight.infrastructure import regions, store

logger = logging.getLogger("geoint.fortress.nightlight")
EMAIL_LISTED = 15
_lock = threading.Lock()


def deep_link(region_id: Optional[int] = None, day: Optional[str] = None) -> str:
    q = "&".join(p for p in (f"region={region_id}" if region_id else "", f"date={day}" if day else "") if p)
    return "/#/nightlight" + (f"?{q}" if q else "")


def _today() -> date:
    return datetime.now(timezone.utc).date()


# ------------------------------------------------------------------------------------------------------------ delivery
def known() -> dict[str, Any]:
    return engine.known()


def register(units: list[dict[str, Any]]) -> dict[str, Any]:
    """Store what the collector delivered, then (in the background) measure and judge each new night. The delivery answer does not wait for the measuring."""
    out = engine.register(units)
    nights = out["stored"]
    if nights:
        threading.Thread(target=process_nights, args=(nights,), name="nightlight-process", daemon=True).start()
        threading.Thread(target=measure_all_regions, args=(nights,), name="nightlight-measure-all", daemon=True).start()
    return out


def measure_all_regions(days: list[str]) -> int:
    """Measure EVERY region (not only the watched ones) for these nights and keep the numbers, so a region's trend opens at once instead of reading rasters the first time it is looked at.
    Quiet by design: it stores measurements only, judges nothing and raises nothing. Returns how many measurements it made."""
    made = 0
    try:
        rows = regions.all_regions()
    except Exception:  # noqa: BLE001
        logger.exception("nightlight: could not list the regions to measure")
        return 0
    with _lock:
        for d in sorted(days):
            for r in rows:
                try:
                    if engine.stat_for_place(r["region_id"], r["geometry"], date.fromisoformat(d)) is not None:
                        made += 1
                except Exception:  # noqa: BLE001 - one unreadable night or region must not stop the rest
                    logger.exception("nightlight: could not measure region %s on %s", r["region_id"], d)
    return made


def process_nights(days: list[str], force: bool = False, quiet: Optional[bool] = None) -> list[dict[str, Any]]:
    results = []
    with _lock:                                    # one at a time: the operations database has a single writer and a raster read is the slow part
        for d in sorted(days):
            try:
                results.append(process_night(date.fromisoformat(d), force=force, quiet=quiet))
            except Exception:  # noqa: BLE001
                logger.exception("nightlight: processing %s failed", d)
    return results


def process_night(day: date, force: bool = False, quiet: Optional[bool] = None) -> dict[str, Any]:
    """Measure every watched region for this night, judge it, store the events, raise the alerts. Returns the run."""
    s = store.get_settings()
    rows = engine.get_night(day)
    best = engine.best_product(rows)
    if not best:
        return {"date": day.isoformat(), "status": "no_night"}
    history = day < _today() - timedelta(days=int(s["alert_recent_days"]))
    is_quiet = history if quiet is None else bool(quiet)
    run_id, created = store.begin_run(day, best["version"], is_quiet, force=force)
    if not created:
        return {"run_id": run_id, "date": day.isoformat(), "status": "already_done"}
    checked, raised, fired = 0, 0, []
    try:
        if s["enabled"] and best["valid_cells"] > 0:
            for p in regions.regions_by_id(regions.watched_ids()):
                row = engine.stat_for_place(p["region_id"], p["geometry"], day, refresh=True)
                if row is None:
                    continue
                checked += 1
                verdicts = rules.evaluate(engine.judge(p["region_id"], day, int(s["baseline_days"]), int(s["min_baseline_nights"]), float(s["min_observed_percent"])), s)
                if not verdicts:
                    continue
                j = engine.judge(p["region_id"], day, int(s["baseline_days"]), int(s["min_baseline_nights"]), float(s["min_observed_percent"]))
                for v in verdicts:
                    alert_id = None
                    if s["alert_enabled"] and not is_quiet:
                        title = rules.title_of(p["name"], v, float(j["change_percent"]))
                        alerts_url = os.environ.get("GEOINT_ALERTS_INTERNAL_URL", "").strip()
                        if alerts_url:
                            import httpx
                            tok = os.environ.get("GEOINT_INGEST_CONTROL_TOKEN") or os.environ.get("GEOINT_INGEST_TOKEN") or ""
                            resp = httpx.post(
                                alerts_url,
                                json={
                                    "source": alerts.NIGHTLIGHT_SOURCE,
                                    "key": f"nightlight:{day.isoformat()}:{p['region_id']}:{v.rule}",
                                    "title": title,
                                    "before_date": None,
                                    "after_date": day.isoformat(),
                                    "deep_link": deep_link(p["region_id"], day.isoformat()),
                                    "count": int(round(abs(float(j["change_percent"])))),
                                    "location_id": None,
                                },
                                headers={"x-geoint-internal-token": tok},
                                timeout=10.0,
                            )
                            rj = resp.json() if resp.status_code == 200 else {}
                            alert_id, made = rj.get("alert_id"), bool(rj.get("created"))
                        else:
                            alert_id, made = alerts.create_notice_alert_record(
                                source=alerts.NIGHTLIGHT_SOURCE, key=f"nightlight:{day.isoformat()}:{p['region_id']}:{v.rule}", title=title, before_date=None, after_date=day.isoformat(),
                                deep_link=deep_link(p["region_id"], day.isoformat()), count=int(round(abs(float(j["change_percent"])))), location_id=None)
                        if made:
                            raised += 1
                            fired.append((p, v, j))
                    store.add_event(run_id, p["region_id"], day, v.rule, float(j["mean"]), float(j["baseline"]), float(j["change_percent"]), float(j["observed_percent"]), alert_id)
        store.finish_run(run_id, "completed", places=checked, alerts=raised)
    except Exception as exc:  # noqa: BLE001
        logger.exception("nightlight: run %s failed", run_id)
        store.finish_run(run_id, "failed", places=checked, alerts=raised, error=f"{type(exc).__name__}: {exc}"[:500])
        return {"run_id": run_id, "date": day.isoformat(), "status": "failed", "error": str(exc)[:300]}
    emailed = False
    if fired:
        emailed, _err = _email(day, fired)
    return {"run_id": run_id, "date": day.isoformat(), "status": "completed", "places_checked": checked, "alerts": raised, "emailed": emailed}


# ------------------------------------------------------------------------------------------------------------ e-mail
def _public_base() -> str:
    return (os.environ.get("GEOINT_PUBLIC_BASE_URL") or os.environ.get("FORTRESS_PUBLIC_BASE_URL") or "").rstrip("/")


def _email(day: date, fired: list[tuple[dict[str, Any], rules.Verdict, dict[str, Any]]]) -> tuple[bool, str]:
    title = f"Night light · {len(fired)} change{'s' if len(fired) != 1 else ''} in {len({p['region_id'] for p, _, _ in fired})} region(s) · {day.isoformat()}"
    lines, items = [title, ""], []
    for p, v, j in fired[:EMAIL_LISTED]:
        lines.append(f"- {p['name']}: {v.text}")
        items.append(f"<li><b>{html.escape(p['name'])}</b>: {html.escape(v.text)}</li>")
    if len(fired) > EMAIL_LISTED:
        lines.append(f"... and {len(fired) - EMAIL_LISTED} more")
        items.append(f"<li>... and {len(fired) - EMAIL_LISTED} more</li>")
    url = f"{_public_base()}{deep_link(None, day.isoformat())}" if _public_base() else ""
    body = "\n".join(lines) + (f"\n\nOpen the night-light panel: {url}\n" if url else "\n")
    page = f"<h3 style='margin:0 0 6px'>{html.escape(title)}</h3><ul>{''.join(items)}</ul>" + (f"<p><a href='{html.escape(url)}'>Open the night-light panel</a></p>" if url else "")
    try:
        return alerts.send_notice_email(title, body, page, kind="nightlight")
    except Exception as exc:  # noqa: BLE001
        logger.exception("nightlight alert e-mail failed")
        return False, str(exc)[:300]


# ------------------------------------------------------------------------------------------------------------ health
def health() -> dict[str, Any]:
    """A plain verdict: is the data there, is it fresh, did the last runs work. Same shape idea as the OSM health (verdict + checks)."""
    checks: list[dict[str, Any]] = []
    try:
        engine_dates = engine.dates()
    except Exception as exc:  # noqa: BLE001
        return {"verdict": "down", "checks": [{"name": "catalog", "ok": False, "text": f"cannot read the night-light catalog: {exc}"}], "nights": 0, "latest": None}
    latest = engine_dates[0]["date"] if engine_dates else None
    configured = bool(os.environ.get("GEOINT_NIGHTLIGHT_ROOT", "").strip())
    checks.append({"name": "volume", "ok": configured, "text": "night-light folder is mounted" if configured else "GEOINT_NIGHTLIGHT_ROOT is not set"})
    checks.append({"name": "nights", "ok": bool(engine_dates), "text": f"{len(engine_dates)} nights registered" if engine_dates else "no night is registered yet"})
    age = (_today() - date.fromisoformat(latest)).days if latest else None
    fresh = age is not None and age <= 5
    checks.append({"name": "fresh", "ok": fresh, "text": (f"latest night is {latest} ({age} days ago)" if latest else "no data") + ("" if fresh else " - older than 5 days")})
    runs = store.recent_runs(10)
    failed = [r for r in runs if r["status"] == "failed"]
    checks.append({"name": "runs", "ok": not failed, "text": "the last runs worked" if not failed else f"{len(failed)} of the last {len(runs)} runs failed: {failed[0]['error']}"})
    ok = [c["ok"] for c in checks]
    verdict = "healthy" if all(ok) else ("down" if not ok[0] or not ok[1] else "degraded")
    return {"verdict": verdict, "checks": checks, "nights": len(engine_dates), "latest": latest, "age_days": age, "runs": runs}
