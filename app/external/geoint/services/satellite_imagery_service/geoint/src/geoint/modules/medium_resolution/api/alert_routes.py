"""HTTP routes (thin handlers). The logic lives in geoint.modules.medium_resolution.alerts.evaluator."""

from __future__ import annotations

from fastapi import APIRouter, HTTPException, Query
from pydantic import BaseModel
from typing import Optional
from fastapi.responses import RedirectResponse, StreamingResponse
import io
import json
import time
from geoint.modules.medium_resolution.alerts import evaluator as svc
from geoint.modules.medium_resolution.alerts.evaluator import AlertConfig, AlertOut, MarkReadRequest, SendAlertsEmailRequest

router = APIRouter(prefix="/alerts", tags=["alerts"])

@router.get("/list", response_model=list[AlertOut])
async def list_alerts(
    limit: int = Query(50, ge=1, le=1000),
    offset: int = Query(0, ge=0),
    location_id: Optional[int] = Query(None),
    start_date: Optional[str] = Query(None, description="Filter to after_date >= start_date"),
    end_date: Optional[str] = Query(None, description="Filter to after_date <= end_date"),
    min_percent: Optional[float] = Query(None, description="Filter to changed_area_percent >= min_percent"),
    unread_only: bool = Query(False),
    kind: Optional[str] = Query(None, pattern="^(border|places|osm|aircraft|nightlight|not_nightlight)$", description="'border' = only border-scan alerts, 'places' = only monitored places, 'osm' = only OpenStreetMap change alerts"),
):
    """List alerts, newest first, with optional filters for the full alerts table view."""
    conn = svc._connect(read_only=True)
    try:
        where_sql, params = svc._build_filters(location_id, start_date, end_date, min_percent, unread_only, kind)
        rows = conn.execute(
            f"SELECT {svc._ALERT_COLUMNS} FROM alerts {where_sql} "
            f"ORDER BY created_at DESC, alert_id DESC LIMIT ? OFFSET ?",
            [*params, limit, offset],
        ).fetchall()
        alerts = [svc._row_to_alert(r) for r in rows]
        per_user = svc._scope.per_user_read_state()
        if per_user is not None:
            # named people have their own read state: the stored flag is the old shared one and must not decide what this person sees as read
            read = {str(i) for i in per_user[0].read_ids(per_user[1])}
            for a in alerts:
                a.is_read = str(a.alert_id) in read
        return alerts
    finally:
        conn.close()


@router.get("/count")
async def count_alerts(
    location_id: Optional[int] = Query(None),
    start_date: Optional[str] = Query(None),
    end_date: Optional[str] = Query(None),
    min_percent: Optional[float] = Query(None),
    unread_only: bool = Query(False),
    kind: Optional[str] = Query(None, pattern="^(border|places|osm|aircraft|nightlight|not_nightlight)$"),
):
    """Total row count for the given filters, so the full alerts page can paginate."""
    conn = svc._connect(read_only=True)
    try:
        where_sql, params = svc._build_filters(location_id, start_date, end_date, min_percent, unread_only, kind)
        count = conn.execute(f"SELECT COUNT(*) FROM alerts {where_sql}", params).fetchone()[0]
        return {"count": int(count)}
    finally:
        conn.close()


@router.get("/locations")
async def alert_locations():
    """Distinct (location_id, location_name) pairs that have at least one alert — for the region filter."""
    conn = svc._connect(read_only=True)
    try:
        scope_sql, scope_ids = svc._scope.sql_location_filter("location_id")
        rows = conn.execute(
            "SELECT DISTINCT location_id, location_name FROM alerts WHERE source = 'fortress' AND location_id IS NOT NULL AND COALESCE(changed_area_sq_m, 0) >= ?"
            f"{scope_sql} ORDER BY location_name",
            [svc.MIN_ALERT_AREA_SQ_M, *scope_ids],
        ).fetchall()
        return [{"location_id": r[0], "location_name": r[1]} for r in rows]
    finally:
        conn.close()


@router.get("/unread-count")
async def unread_count(kind: Optional[str] = Query(None, pattern="^(border|places|osm|aircraft|nightlight|not_nightlight)$")):
    try:
        conn = svc._connect(read_only=True)
    except Exception:
        if svc._scope.visible_locations() is not None or svc._scope.per_user_read_state() is not None:
            raise HTTPException(status_code=503, detail="Alert store is busy; try again")   # never serve another scope's cached count
        return {"count": int(svc._UNREAD_COUNT_CACHE["count"]), "stale": True}
    try:
        where_sql, params = svc._build_filters(None, None, None, None, True, kind)
        count = conn.execute(f"SELECT COUNT(*) FROM alerts {where_sql}", params).fetchone()[0]
        if kind is None and svc._scope.visible_locations() is None and svc._scope.per_user_read_state() is None:
            # The stale-fallback cache is global: only an unrestricted, legacy-state caller may feed it.
            svc._UNREAD_COUNT_CACHE["count"] = int(count)
            svc._UNREAD_COUNT_CACHE["updated_monotonic"] = time.monotonic()
        return {"count": int(count)}
    except Exception:
        if svc._scope.visible_locations() is not None or svc._scope.per_user_read_state() is not None:
            raise
        return {"count": int(svc._UNREAD_COUNT_CACHE["count"]), "stale": True}
    finally:
        conn.close()


@router.get("/{alert_id}/export")
async def export_alert(alert_id: int) -> StreamingResponse:
    """Zip export for one alerts-table row -- see _build_alert_export_zip for
    the contents."""
    conn = svc._connect(read_only=True)
    try:
        row = conn.execute(
            f"SELECT {svc._ALERT_COLUMNS} FROM alerts WHERE alert_id = ?", [alert_id]
        ).fetchone()
        if row is None:
            raise HTTPException(status_code=404, detail=f"No alert with id {alert_id}")
        alert = svc._row_to_alert(row)
        # Fortress email links and the in-app Export action must produce the
        # same streamed review bundle, including DB-backed GeoJSON and live
        # before/after imagery.
        if alert.source == "fortress" and alert.fortress_change_run_id:
            return RedirectResponse(
                url=f"/fortress/change-runs/{alert.fortress_change_run_id}/download",
                status_code=307,
            )
        # Only legacy/core alerts need the protected warehouse connection.
        # Opening it for Fortress rows caused a needless DuckDB mixed-mode
        # lock/configuration collision before the redirect could run.
        core = svc._connect_core(read_only=True)
        try:
            zip_bytes, clean_id = svc._build_alert_export_zip(core, alert)
        finally:
            core.close()
    finally:
        conn.close()

    return StreamingResponse(
        io.BytesIO(zip_bytes),
        media_type="application/zip",
        headers={"Content-Disposition": f'attachment; filename="{clean_id}.zip"'},
    )


@router.post("/mark-read")
async def mark_read(body: MarkReadRequest):
    per_user = svc._scope.per_user_read_state()
    if per_user is not None:
        # Named users: read state is per user (one operator reading an alert must not clear it for everyone else).
        provider, user_id = per_user
        conn = svc._connect(read_only=True)
        try:
            where_sql, params = svc._build_filters(None, None, None, None, False)       # already limited to the caller's sectors
            if body.alert_ids:
                marks = ",".join("?" for _ in body.alert_ids)
                rows = conn.execute(f"SELECT alert_id FROM alerts {where_sql} AND alert_id IN ({marks})", [*params, *body.alert_ids]).fetchall()
            else:
                rows = conn.execute(f"SELECT alert_id FROM alerts {where_sql}", params).fetchall()
        finally:
            conn.close()
        provider.mark_read(user_id, [str(r[0]) for r in rows])
        return {"status": "ok"}
    conn = svc._connect()
    try:
        if body.alert_ids:
            conn.execute(
                f"UPDATE alerts SET is_read = true WHERE alert_id IN "
                f"({','.join('?' for _ in body.alert_ids)})",
                body.alert_ids,
            )
        else:
            conn.execute("UPDATE alerts SET is_read = true WHERE is_read = false")
        return {"status": "ok"}
    finally:
        conn.close()


@router.get("/config", response_model=AlertConfig)
async def get_config():
    conn = svc._connect(read_only=True)
    try:
        row = conn.execute("SELECT from_email, to_emails FROM alert_config WHERE id = 1").fetchone()
        from_email, to_emails, cc_emails = svc._effective_alert_recipient_groups(row)
        return AlertConfig(from_email=from_email, to_emails=to_emails, cc_emails=cc_emails)
    finally:
        conn.close()


@router.put("/config", response_model=AlertConfig)
async def update_config(config: AlertConfig):
    to_emails = svc._unique_recipients([e.strip() for e in config.to_emails if e.strip()])
    cc_emails = svc._unique_recipients([e.strip() for e in config.cc_emails if e.strip()])
    svc._scope.validate_recipients([*to_emails, *cc_emails])
    if not to_emails:
        raise HTTPException(status_code=400, detail="Add at least one To email address")
    cc_emails = [email for email in cc_emails if email.casefold() not in {item.casefold() for item in to_emails}]
    stored_recipients = ", ".join(to_emails)
    if cc_emails:
        stored_recipients = json.dumps({"to": to_emails, "cc": cc_emails}, separators=(",", ":"))
    conn = svc._connect()
    try:
        conn.execute(
            "UPDATE alert_config SET from_email = ?, to_emails = ? WHERE id = 1",
            [config.from_email.strip(), stored_recipients],
        )
        return AlertConfig(from_email=config.from_email.strip(), to_emails=to_emails, cc_emails=cc_emails)
    finally:
        conn.close()


@router.post("/scan")
async def trigger_scan():
    """Run one alert scan immediately (rather than waiting for the background interval)."""
    try:
        created = svc.scan_and_alert()
        return {"new_alerts": created}
    except Exception as e:
        svc.logger.error(f"Manual alert scan failed: {e}")
        raise HTTPException(status_code=500, detail=str(e))


@router.post("/send-email")
async def send_alerts_email(body: SendAlertsEmailRequest):
    """Email a digest of whatever alerts the given filters match (the All
    Alerts panel's Region/From date/To date/etc. controls) to the configured
    recipients, or to `to_emails` when the caller supplies an override for
    this one send. Distinct from the automatic per-change email in
    scan_and_alert -- this is a user-triggered, on-demand send."""
    conn = svc._connect(read_only=True)
    core = svc._connect_core(read_only=True)
    try:
        alert_ids = [i for i in (body.alert_ids or []) if i is not None]
        svc._scope.validate_recipients([*(body.to_emails or []), *(body.cc_emails or [])])
        if alert_ids:
            scope_sql, scope_ids = svc._scope.sql_location_filter("location_id")
            rows = conn.execute(
                f"SELECT {svc._ALERT_COLUMNS} FROM alerts WHERE source = 'fortress' AND alert_id IN "
                f"({','.join('?' for _ in alert_ids)}){scope_sql} ORDER BY created_at DESC, alert_id DESC",
                [*alert_ids, *scope_ids],
            ).fetchall()
        else:
            where_sql, params = svc._build_filters(
                body.location_id, body.start_date, body.end_date, body.min_percent, body.unread_only, body.kind
            )
            rows = conn.execute(
                f"SELECT {svc._ALERT_COLUMNS} FROM alerts {where_sql} ORDER BY created_at DESC, alert_id DESC",
                params,
            ).fetchall()
        config_row = conn.execute("SELECT from_email, to_emails FROM alert_config WHERE id = 1").fetchone()

        if not rows:
            raise HTTPException(
                status_code=404,
                detail="No alerts match the selected filters" if not alert_ids else "No matching alerts found",
            )

        alerts = [svc._row_to_alert(r) for r in rows]
        from_email, default_to_emails, default_cc_emails = svc._effective_alert_recipient_groups(config_row)
        if body.to_emails is not None or body.cc_emails is not None:
            to_emails = svc._unique_recipients([e.strip() for e in (body.to_emails or []) if e.strip()])
            cc_emails = svc._unique_recipients([e.strip() for e in (body.cc_emails or []) if e.strip()])
        else:
            to_emails = default_to_emails
            cc_emails = default_cc_emails
        cc_emails = [email for email in cc_emails if email.casefold() not in {item.casefold() for item in to_emails}]
        if not from_email:
            raise HTTPException(
                status_code=400,
                detail="SMTP is not configured -- set GEOINT_SMTP_HOST/GEOINT_SMTP_USERNAME/"
                "GEOINT_SMTP_PASSWORD.",
            )
        if not to_emails:
            raise HTTPException(
                status_code=400,
                detail="No To recipient email configured -- set it via the bell icon's "
                "Configure alert emails dialog, or GEOINT_ALERT_TO_EMAILS.",
            )

        date_range = ""
        if body.start_date or body.end_date:
            date_range = f" ({svc.dmy(body.start_date) or '…'} to {svc.dmy(body.end_date) or '…'})"
        selection_note = "selected alert(s)" if alert_ids else f"selected filters{date_range}"

        # Exactly one alert gets the rich single-alert format plus its export
        # zip attached (same content the Export button downloads); more than
        # one falls back to the digest list (attaching N zips would bloat the
        # email, so those stay a pointer to each row's own Export instead).
        attachment: Optional[tuple[str, bytes]] = None
        html_body: Optional[str] = None
        if len(alerts) == 1:
            alert = alerts[0]
            ctx = svc._alert_email_context(core, alert)
            try:
                if alert.source == "fortress" and alert.fortress_change_run_id:
                    from geoint.sdk import monitoring

                    attachment = monitoring.get().build_alert_export(alert)
                else:
                    zip_bytes, clean_id = svc._build_alert_export_zip(core, alert)
                    attachment = (f"{clean_id}.zip", zip_bytes)
            except Exception:
                svc.logger.exception("Could not build export zip for alert_id=%s", alert.alert_id)
            email_body, html_body = svc._compose_single_alert_email(
                alert, ctx, has_attachment=attachment is not None, manual=True
            )
        else:
            email_body = svc._compose_digest_email(alerts, date_range, selection_note)
    finally:
        conn.close()
        core.close()

    subject = f"[OSINT Alert] {len(alerts)} change alert(s){date_range}"
    sent, error = svc._send_alert_email(
        from_email, to_emails, subject, email_body, html_body=html_body, attachment=attachment, cc_emails=cc_emails
    )
    if not sent:
        raise HTTPException(status_code=502, detail=error or "Failed to send email")
    return {"status": "ok", "sent_to": to_emails, "sent_cc": cc_emails, "alert_count": len(alerts)}


# ------------------------------------------------------------------------------------------------ personal alert e-mail
class SubscriptionIn(BaseModel):
    email: str
    imagery: bool = True
    nightlight: bool = True


class CodeIn(BaseModel):
    code: str


def _user_key() -> str:
    actor = svc._scope.current_actor()
    if not actor:
        raise HTTPException(status_code=401, detail="Sign in to set up e-mail alerts.")
    return str(actor)


def _state(user_key: str) -> dict:
    from geoint.modules.medium_resolution.alerts import subscribers

    return {"subscription": subscribers.get(user_key), "available": svc._scope.visible_locations() is None}


@router.get("/subscription")
async def get_subscription():
    """The signed-in person's own alert e-mail settings (never anyone else's)."""
    return _state(_user_key())


@router.put("/subscription")
async def put_subscription(body: SubscriptionIn):
    from geoint.modules.medium_resolution.alerts import subscribers

    key = _user_key()
    if svc._scope.visible_locations() is not None:
        raise HTTPException(status_code=403, detail="Your account is limited to certain places, so alert e-mails are not available to it.")
    try:
        saved = subscribers.save(key, body.email, body.imagery, body.nightlight, True, svc.send_personal_code)
    except subscribers.BadSubscription as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    return {**_state(key), "code_sent": bool(saved.get("code_sent"))}


@router.post("/subscription/confirm")
async def confirm_subscription(body: CodeIn):
    from geoint.modules.medium_resolution.alerts import subscribers

    key = _user_key()
    try:
        ok = subscribers.confirm(key, body.code)
    except subscribers.BadSubscription as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    if not ok:
        raise HTTPException(status_code=422, detail="That code is not right.")
    return _state(key)


@router.delete("/subscription")
async def delete_subscription():
    from geoint.modules.medium_resolution.alerts import subscribers

    key = _user_key()
    subscribers.remove(key)
    return _state(key)
