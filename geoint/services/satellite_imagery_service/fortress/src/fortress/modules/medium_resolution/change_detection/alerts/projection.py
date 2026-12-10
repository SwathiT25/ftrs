"""Fortress alert bridge: the two alert functions that read the Fortress operations store (they used to sit inside GeoInt's alert service)."""
from __future__ import annotations

import io
import logging
import os
from pathlib import Path

from geoint.sdk.core.alerts_service import ALERT_DB_PATH, AlertOut, create_fortress_alert_record, update_fortress_alert_delivery
from geoint.sdk.core.master_db import master_db_path

logger = logging.getLogger(__name__)


def sync_alerts_projection() -> int:
    """Repair the compatibility bell after a temporary core-DB outage.

    Fortress operations are authoritative and may outlive a restart of the
    legacy mosaic database.  Replaying the small alert projection is
    idempotent, so a periodic call can safely recover rows whose first mirror
    attempt failed without sending duplicate notifications.
    """
    # The master database is now the authoritative alert projection as well as
    # the Fortress operations store. Replaying monitoring_alerts back into the
    # same file on every scanner tick only creates needless indexed UPDATE/
    # INSERT traffic and can invalidate DuckDB during startup. This compatibility
    # replay remains available for a genuinely separate legacy projection DB.
    if Path(ALERT_DB_PATH).resolve() == master_db_path().resolve():
        return 0
    try:
        from geoint.sdk.core.ops_schema import with_ops_read

        rows = with_ops_read(
            lambda conn: conn.execute(
                """SELECT fa.change_run_id, fa.location_id,
                          COALESCE(fl.location_name, 'Fortress location'),
                          cr.before_date, cr.after_date,
                          COALESCE(cr.total_area_sq_m, 0),
                          COALESCE(cr.changed_area_sq_m, 0),
                          COALESCE(cr.changed_area_percent, 0),
                          fa.deep_link, fa.email_sent, fa.email_error
                     FROM monitoring_alerts fa
                     JOIN monitoring_change_runs cr
                       ON cr.change_run_id = fa.change_run_id
                LEFT JOIN monitoring_locations fl
                       ON fl.location_id = fa.location_id
                    WHERE fa.deep_link IS NOT NULL
                 ORDER BY fa.created_at"""
            ).fetchall()
        )
    except Exception:
        logger.exception("Could not read Fortress alerts for compatibility sync")
        return 0

    mirrored = 0
    for row in rows:
        try:
            _, inserted = create_fortress_alert_record(
                change_run_id=str(row[0]),
                location_id=int(row[1]),
                location_name=str(row[2]),
                before_date=str(row[3]) if row[3] is not None else None,
                after_date=str(row[4]) if row[4] is not None else None,
                total_area_sq_m=float(row[5] or 0),
                changed_area_sq_m=float(row[6] or 0),
                changed_area_percent=float(row[7] or 0),
                deep_link=str(row[8]),
            )
            # The operations database is authoritative for delivery. Repair
            # an alert row that was mirrored while SMTP was still finishing,
            # or while the projection database was temporarily locked.
            update_fortress_alert_delivery(
                str(row[0]),
                email_sent=bool(row[9]),
                email_error=str(row[10]) if row[10] else None,
            )
            mirrored += int(inserted)
        except Exception:
            logger.exception("Could not mirror Fortress alert %s", row[0])
    return mirrored


def build_alert_export(alert: "AlertOut") -> tuple[str, bytes]:
    """Build the exact same Fortress ZIP used by the alert Export action.

    Fortress rows do not have a legacy ``change_id`` in the core imagery
    warehouse.  Keep this bridge lazy (Fortress imports this alerts module for
    recipient configuration) and delegate to the single shared writer so a
    manual alert resend cannot drift from the browser download.
    """
    from geoint.sdk.core.bundle import change_bundle_filename, write_fortress_change_zip_to_file
    from geoint.sdk.core.ops_schema import with_ops_read
    from fortress.api.routes import _db_change_geojson

    run_id = alert.fortress_change_run_id
    if not run_id:
        raise ValueError("Fortress alert has no change run")

    row = with_ops_read(
        lambda conn: conn.execute(
            """SELECT output_root, total_area_sq_m, changed_area_sq_m,
                      changed_area_percent, changed_feature_count
                 FROM monitoring_change_runs WHERE change_run_id = ?""",
            [run_id],
        ).fetchone()
    )
    if row is None:
        raise ValueError(f"Fortress change run not found: {run_id}")

    geojson = with_ops_read(
        lambda conn: _db_change_geojson(
            conn,
            run_id,
            alert.location_name,
            alert.before_date,
            alert.after_date,
        )
    )
    output = io.BytesIO()
    allowed_root = Path(
        os.environ.get("FORTRESS_CHANGE_OUTPUT_ROOT", "/app/fortress/change-outputs")
    ).expanduser().resolve()
    success = write_fortress_change_zip_to_file(
        row[0],
        output,
        allowed_root=allowed_root,
        change_run_id=run_id,
        location_name=alert.location_name,
        location_id=alert.location_id,
        before_date=alert.before_date,
        after_date=alert.after_date,
        total_area_sq_m=row[1],
        changed_area_sq_m=row[2],
        changed_area_percent=row[3],
        changed_feature_count=row[4],
        database_geojson=geojson,
    )
    if not success:
        raise ValueError(f"Fortress change run has no exportable artifacts: {run_id}")
    return (
        f"{change_bundle_filename(run_id, alert.location_name, alert.before_date, alert.after_date)}",
        output.getvalue(),
    )
