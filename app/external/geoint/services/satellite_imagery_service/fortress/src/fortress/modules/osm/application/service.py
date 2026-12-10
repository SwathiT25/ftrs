"""OSM add-on logic: take in what the collector delivers, close a run, raise the in-app alerts and the e-mail.

Alerts of one run are GROUPED (one row per area and rule, not one per edit): the first run over a big area can hold thousands of edits and a bell with one row per
edit would be unusable. Every row carries a key `osm:<run>:<area>:<rule>`, so a run delivered twice never raises the same alert twice. A quiet run (back-fill)
stores everything and raises nothing.
"""
from __future__ import annotations

import html
import json
import logging
import os
import threading
import time
from datetime import timedelta
from typing import Any, Optional

from geoint.sdk.core import alerts_service as alerts

from geoint.sdk import host

from fortress.modules.imagery.feeds.infrastructure import control_client as cc
from fortress.modules.osm.domain import areas as dom, borders, rules
from fortress.modules.osm.infrastructure import store

logger = logging.getLogger("geoint.fortress.osm")
RECENT_ALERT_HOURS = 48                  # an edit older than this is history, not news (it is stored, not alerted)
EMAIL_LISTED = 15                        # edits listed per alert in the e-mail


def deep_link(area_id: Optional[str] = None, run_id: Optional[int] = None) -> str:
    q = "&".join(p for p in (f"area={area_id}" if area_id else "", f"run={run_id}" if run_id else "") if p)
    return "/#/osm" + (f"?{q}" if q else "")


# ------------------------------------------------------------------------------------------------------------ what is watched
# Two kinds of area are managed here, so the monitor works from the first day without anyone drawing anything:
#   * every MONITORED PLACE (the places the daily scan looks at): its own scan area, one OSM area per place   (FORTRESS_OSM_WATCH_PLACES, default on)
#   * the configured REGIONS (OSM relations, e.g. a border state): "Name=relation id,Name=relation id"        (FORTRESS_OSM_DEFAULT_RELATIONS)
# People can still add their own areas; theirs are never touched here. A managed area can be paused (and stays paused) but not deleted.
_SYNC_EVERY_S = 60.0
_sync_lock = threading.Lock()
_last_sync = 0.0


def _watch_places() -> bool:
    return (os.environ.get("FORTRESS_OSM_WATCH_PLACES", "on").strip().lower() not in {"0", "false", "no", "off"})


def default_region_specs() -> dict[str, dict[str, Any]]:
    """{relation id as text: area spec} from FORTRESS_OSM_DEFAULT_RELATIONS; malformed entries are skipped (and logged)."""
    out: dict[str, dict[str, Any]] = {}
    for part in (os.environ.get("FORTRESS_OSM_DEFAULT_RELATIONS") or "").split(","):
        if not part.strip():
            continue
        try:
            name, rid, codes = borders.parse_default_relation_entry(part)
            out[str(rid)] = {"name": name, "kind": "relation", "geometry": None, "relation_id": rid, "bbox": None, "active": True, "border_codes": codes}
        except dom.AreaError:
            logger.warning("FORTRESS_OSM_DEFAULT_RELATIONS: ignoring %r (use Name=relation id)", part.strip())
    return out


def default_regions() -> dict[str, tuple[str, int]]:
    """{relation id as text: (name, relation id)} from FORTRESS_OSM_DEFAULT_RELATIONS; a malformed entry is skipped (and logged), never fatal."""
    return {k: (v["name"], int(v["relation_id"])) for k, v in default_region_specs().items()}


def _polygon_of(geojson_text: Any) -> Optional[dict[str, Any]]:
    """The geometry inside a stored scan area (a bare geometry or a Feature), if it is a polygon; else None."""
    try:
        g = json.loads(geojson_text) if isinstance(geojson_text, str) else geojson_text
    except (TypeError, ValueError):
        return None
    if isinstance(g, dict) and g.get("type") == "Feature":
        g = g.get("geometry")
    return g if isinstance(g, dict) and g.get("type") in ("Polygon", "MultiPolygon") else None


def monitored_places() -> dict[str, dict[str, Any]]:
    """{location id: area description} for every monitored place that has a current scan area."""
    rows = host.ops_read(lambda c: c.execute(
        """SELECT l.location_id, l.location_name, l.active, a.aoi_geojson
             FROM monitoring_locations l
             JOIN monitoring_location_aois a ON a.location_id = l.location_id AND a.active AND a.effective_to_utc IS NULL
            WHERE COALESCE(l.source, '') <> 'border'          -- border-corridor blocks are scan machinery, not places: hundreds of them
         ORDER BY l.location_id""").fetchall())
    out: dict[str, dict[str, Any]] = {}
    for location_id, name, active, aoi in rows:
        geom = _polygon_of(aoi)
        if geom is None:
            continue
        out[str(location_id)] = {"name": str(name), "kind": "polygon", "geometry": geom, "relation_id": None, "bbox": dom.bbox_snwe(geom), "active": bool(active)}
    return out


def sync_managed_areas(force: bool = False) -> dict[str, Any]:
    """Bring the managed areas in line with the monitored places and the configured regions. Cheap, idempotent, throttled to once a minute."""
    global _last_sync
    with _sync_lock:
        if not force and time.monotonic() - _last_sync < _SYNC_EVERY_S:
            return {"skipped": True}
        _last_sync = time.monotonic()
        store.ensure_schema()
        out: dict[str, Any] = {}
        try:
            out["places"] = store.sync_managed("place", monitored_places() if _watch_places() else {})
        except Exception:  # noqa: BLE001 - the monitor keeps working with what it already watches
            logger.exception("could not sync the monitored places into the OSM areas")
        try:
            wanted = default_region_specs()
            out["regions"] = store.sync_managed("default", wanted)
        except Exception:  # noqa: BLE001
            logger.exception("could not sync the default OSM regions")
        if any(v.get("added") or v.get("removed") for v in out.values() if isinstance(v, dict)):
            logger.info("osm managed areas synced: %s", out)
        return out


def areas_for_collector() -> list[dict[str, Any]]:
    sync_managed_areas()
    out = []
    for a in with_outlines(store.list_areas(active_only=True)):
        out.append({"area_id": a["area_id"], "name": a["name"], "relation_id": a["relation_id"], "geometry": a["geometry"], "bbox": a["bbox"], "last_read": a["last_read"]})
    return out


# ------------------------------------------------------------------------------------------------------------ events in
def ingest_events(units: list[dict[str, Any]]) -> dict[str, Any]:
    """Store delivered edits. Double-verifies edit coordinates fall inside each linked area boundary."""
    known = {a["area_id"]: a for a in with_outlines(store.list_areas())}
    prepped = {aid: dom.prep_area(a) for aid, a in known.items()}
    by_run: dict[int, list[dict[str, Any]]] = {}
    rejected: list[dict[str, str]] = []
    for u in units:
        key = str(u.get("key", ""))
        try:
            p = u["payload"]
            e = rules.clean_edit(p)
            cand = [a for a in {str(x) for x in p.get("area_ids", [])} if a in known]
            run_id = int(p["run_id"])
            if not cand:
                raise rules.BadEdit("no known area")
            e["area_ids"] = [a for a in cand if dom.point_in_area(known[a], e.get("lat"), e.get("lon"), prepared=prepped.get(a))]
            if not e["area_ids"]:
                raise rules.BadEdit("coordinates outside watched area")
        except (KeyError, TypeError, ValueError) as exc:
            rejected.append({"key": key, "reason": str(exc)[:200]})
            continue
        by_run.setdefault(run_id, []).append(e)
    stored = sum(store.store_edits(edits, run_id) for run_id, edits in by_run.items())
    if rejected:
        logger.warning("osm events: %d unit(s) rejected, e.g. %s", len(rejected), rejected[0])
    return {"accepted": sum(len(v) for v in by_run.values()), "new": stored, "rejected": rejected}


# ------------------------------------------------------------------------------------------------------------ run closed -> alerts
def _groups(pairs: list[dict[str, Any]]) -> dict[tuple[str, str], list[dict[str, Any]]]:
    """{(area_id, rule): edits} for one run, applying the 48 h rule and the bulk rule per area."""
    cutoff = store.now() - timedelta(hours=RECENT_ALERT_HOURS)
    out: dict[tuple[str, str], list[dict[str, Any]]] = {}
    per_area: dict[str, list[dict[str, Any]]] = {}
    for p in pairs:
        per_area.setdefault(p["area_id"], []).append(p)
        if store.parse_ts(p["ts"]) < cutoff:
            continue
        for rule in p["hits"]:
            out.setdefault((p["area_id"], rule), []).append(p)
    for area_id, items in per_area.items():
        recent = [i for i in items if store.parse_ts(i["ts"]) >= cutoff]
        busy = rules.bulk_editors(recent)
        if busy:
            out[(area_id, rules.RULE_BULK)] = [i for i in recent if i["editor"] in busy]
    return out


def _title(rule: str, area_name: str, n: int) -> str:
    what = {rules.RULE_SENSITIVE: f"{n} sensitive tag change{'s' if n != 1 else ''}", rules.RULE_DISPLACEMENT: f"{n} object{'s' if n != 1 else ''} moved over {int(rules.DISPLACEMENT_M)} m",
            rules.RULE_BULK: f"bulk editing ({n} edits)"}[rule]
    return f"OSM · {area_name} · {what}"


def close_run(status: dict[str, Any]) -> dict[str, Any]:
    """The run's closing message: record it, then (unless quiet) raise the grouped alerts and send ONE e-mail for the run."""
    run_id = int(status["run_id"])
    quiet = bool(status.get("quiet"))
    areas, failures = list(status.get("areas") or []), [str(f) for f in (status.get("failures") or [])]
    ok_areas = sum(1 for a in areas if a.get("ok"))
    run_status = "failed" if areas and not ok_areas else "partial" if failures else "ok"
    store.record_run(run_id, run_status, quiet, status.get("since"), int(status.get("changes") or 0), areas, failures)
    read_at = None
    if status.get("read_at"):
        try:
            read_at = store.parse_ts(str(status["read_at"]))
        except (TypeError, ValueError):
            read_at = None
    store.record_area_reads(areas, when=read_at, run_id=run_id)
    raised: list[tuple[int, str, str, list[dict[str, Any]]]] = []
    if not quiet:
        names = {a["area_id"]: a["name"] for a in store.list_areas()}
        for (area_id, rule), items in sorted(_groups(store.run_edits(run_id)).items()):
            n = len({(i["type"], i["osm_id"], i["version"]) for i in items})
            title = _title(rule, names.get(area_id, area_id), n)
            dates = sorted(i["ts"][:10] for i in items)
            alert_id, created = alerts.create_osm_alert_record(key=f"osm:{run_id}:{area_id}:{rule}", title=title, before_date=dates[0], after_date=dates[-1],
                                                               deep_link=deep_link(area_id, run_id), count=n)
            if created:
                raised.append((alert_id or 0, f"osm:{run_id}:{area_id}:{rule}", title, items))
        if run_status != "ok":
            title = f"OSM monitor · {'all areas failed' if run_status == 'failed' else 'some areas could not be read'}"
            alert_id, created = alerts.create_osm_alert_record(key=f"osm:{run_id}:pipeline", title=title, before_date=None, after_date=store.now().date().isoformat(),
                                                               deep_link=deep_link(run_id=run_id), count=len(failures))
            if created:
                raised.append((alert_id or 0, f"osm:{run_id}:pipeline", title, [{"pipeline": f} for f in failures]))
    emailed, email_error = (False, "")
    if raised:
        emailed, email_error = _email(run_id, raised)
        for _id, key, _t, _i in raised:
            try:
                alerts.update_fortress_alert_delivery(key, email_sent=emailed, email_error=email_error or None)
            except Exception:  # noqa: BLE001 - delivery bookkeeping never fails the run
                logger.exception("could not record e-mail state for %s", key)
    apply_retention()                                  # the history is kept as long as Settings says (default: for ever)
    if cc.configured() and os.environ.get("FORTRESS_OSM_WARM_SHAPES", "1") != "0":
        threading.Thread(target=warm_shapes, args=(run_id,), name="osm-warm-shapes", daemon=True).start()      # the shapes people are most likely to open are read in the background, once
    return {"run_id": run_id, "status": run_status, "alerts": len(raised), "emailed": emailed, "email_error": email_error}


RETENTION_CHOICES = (0, 90, 180, 365, 730, 1095, 1825)        # days; 0 = keep for ever


def retention_days() -> int:
    try:
        return int(store.state_get("retention_days") or 0)
    except ValueError:
        return 0


def apply_retention() -> dict[str, int]:
    """Delete what is older than the retention time (nothing when it is 'for ever'). Never raises: a failed clean-up must not fail a run."""
    days = retention_days()
    if days <= 0:
        return {"edits": 0, "links": 0, "runs": 0}
    try:
        out = store.purge_older_than(days)
        if out["edits"]:
            store.state_set("last_purge", json.dumps({"at": store.now().isoformat() + "Z", "days": days, **out}))
        return out
    except Exception:  # noqa: BLE001
        logger.exception("OSM retention clean-up failed")
        return {"edits": 0, "links": 0, "runs": 0}


# ------------------------------------------------------------------------------------------------------------ e-mail (same recipients and SMTP as every alert)
def _public_base() -> str:
    return (os.environ.get("GEOINT_PUBLIC_BASE_URL") or os.environ.get("FORTRESS_PUBLIC_BASE_URL") or "").rstrip("/")


def _email(run_id: int, raised: list[tuple[int, str, str, list[dict[str, Any]]]]) -> tuple[bool, str]:
    base = _public_base()
    subject = raised[0][2] if len(raised) == 1 else f"OSM · {len(raised)} alerts from the latest OpenStreetMap check"
    text: list[str] = []
    page: list[str] = []
    for _alert_id, _key, title, items in raised:
        text.append(title)
        page.append(f"<h3 style='margin:14px 0 4px'>{html.escape(title)}</h3><ul style='margin:0;padding-left:18px'>")
        for it in items[:EMAIL_LISTED]:
            if "pipeline" in it:
                text.append(f"  - {it['pipeline']}")
                page.append(f"<li>{html.escape(it['pipeline'])}</li>")
                continue
            url = rules.osm_url(it["type"], it["osm_id"])
            label = f"{it['type']}/{it['osm_id']} v{it['version']} by {it['editor'] or '?'}: {it['tag_changes'][:200]}"
            text.append(f"  - {label}\n    {url}")
            page.append(f"<li><a href='{html.escape(url)}'>{html.escape(label)}</a></li>")
        if len(items) > EMAIL_LISTED:
            text.append(f"  … and {len(items) - EMAIL_LISTED} more (see the OSM page)")
            page.append(f"<li>… and {len(items) - EMAIL_LISTED} more (see the OSM page)</li>")
        page.append("</ul>")
        text.append("")
    link = f"{base}{deep_link(run_id=run_id)}" if base else ""
    body = "\n".join(text) + (f"\nOpen the OSM page: {link}\n" if link else "")
    html_body = "".join(page) + (f"<p><a href='{html.escape(link)}'>Open the OSM page</a></p>" if link else "")
    try:
        return alerts.send_notice_email(subject, body, html_body)
    except Exception as exc:  # noqa: BLE001
        logger.exception("OSM alert e-mail failed")
        return False, str(exc)[:300]



# ------------------------------------------------------------------------------------------------------------ warm the shapes people will open
WARM_MAX_OBJECTS = 20            # per check: the newest sensitive ways / relations
WARM_BUDGET_S = 600              # and no longer than this (OpenStreetMap's map server is slow for a past shape and often busy)


def _seconds_before(ts: str, seconds: int = 1) -> str:
    from datetime import datetime, timezone
    t = datetime.fromisoformat(ts.replace("Z", "+00:00")).astimezone(timezone.utc) - timedelta(seconds=seconds)
    return t.strftime("%Y-%m-%dT%H:%M:%SZ")


def warm_shapes(run_id: int) -> int:
    """After a check, read the before and after shape of the sensitive ways and relations it found and keep them, so the first time anyone opens one the shape is already in the database.
    One object at a time, politely, and it gives up after three failures in a row (the server is busy: the next check tries again). Returns how many shapes were kept."""
    try:
        rows = [r for r in store.run_edits(run_id) if r["hits"] and r["type"] in ("way", "relation")]
    except Exception:  # noqa: BLE001
        return 0
    todo, seen = [], set()
    for r in sorted(rows, key=lambda r: r["ts"], reverse=True):
        if (r["type"], r["osm_id"]) not in seen:
            seen.add((r["type"], r["osm_id"])); todo.append(r)
        if len(todo) >= WARM_MAX_OBJECTS:
            break
    deadline, kept, failures = time.monotonic() + WARM_BUDGET_S, 0, 0
    for r in todo:
        wanted = [(max(1, r["version"] - 1), _seconds_before(r["ts"])), (r["version"], r["ts"])] if r["version"] > 1 else [(r["version"], r["ts"])]
        for version, at in wanted:
            if time.monotonic() > deadline or failures >= 3:
                return kept
            try:
                if store.shape_get(r["type"], r["osm_id"], version):
                    continue
                res = cc.call("GET", f"/osm/{r['type']}/{r['osm_id']}/snapshot", params={"at": at}, timeout=130.0)
                failures = 0
                if res.get("version") and store.shape_put(r["type"], r["osm_id"], int(res["version"]), res, "warm"):
                    kept += 1
            except Exception:  # noqa: BLE001 - a busy server is normal here
                failures += 1
    return kept


# ------------------------------------------------------------------------------------------------------------ outlines of watched relations
_outline_tried: dict[int, float] = {}
_outline_lock = threading.Lock()


def with_outlines(areas: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Give each watched relation (a border region) its outline and box, so the map can draw it and zoom to it. Kept in the database; a missing or legacy MultiLineString
    one is read/upgraded in the background (one request through the collector) and shows up on the next look. Never slows or breaks the list."""
    out, missing = [], []
    for a in areas:
        rid = a.get("relation_id")
        if a.get("kind") == "relation" and rid and not a.get("geometry"):
            try:
                kept = store.outline_get(int(rid))
            except Exception:  # noqa: BLE001
                kept = None
            if kept:
                a = {**a, "geometry": kept["geometry"], "bbox": kept["bbox"]}
                if (kept.get("geometry") or {}).get("type") == "MultiLineString":
                    missing.append(int(rid))
            else:
                missing.append(int(rid))
        out.append(a)
    if missing and cc.configured():
        threading.Thread(target=_read_outlines, args=(missing,), daemon=True, name="osm-outlines").start()
    return out


def _read_outlines(ids: list[int]) -> None:
    for rid in ids:
        with _outline_lock:
            if time.monotonic() - _outline_tried.get(rid, -1e9) < 600:      # one try per ten minutes
                continue
            _outline_tried[rid] = time.monotonic()
        try:
            res = cc.call("GET", f"/osm/relation/{rid}/outline", timeout=90.0, actor="osm-monitor")
            if res.get("found") and res.get("bbox"):
                store.outline_put(rid, res)
                if (res.get("geometry") or {}).get("type") in ("Polygon", "MultiPolygon"):
                    for area in store.list_areas():
                        if area.get("relation_id") == rid:
                            verified = {**area, "geometry": res["geometry"], "bbox": res["bbox"]}
                            pruned = store.prune_outside_links(area["area_id"], lambda la, lo, a=verified: dom.point_in_area(a, la, lo))
                            if pruned:
                                logger.info("pruned %d out-of-bounds edit links for relation %s (%s)", pruned, rid, area["name"])
        except Exception as exc:  # noqa: BLE001 - the region still works without an outline
            logger.warning("could not read the outline of relation %s: %s", rid, exc)
