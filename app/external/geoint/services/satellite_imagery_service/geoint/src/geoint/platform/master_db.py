"""Canonical single-file GeoInt database.

The production database is deliberately one DuckDB file.  The historical
warehouse, the catalog, Fortress operations, and alerts keep their original
table names (or a ``catalog_`` prefix where the legacy warehouse already owns
the name) so existing writers remain compatible, while the ``geoint_*`` views
are persistent, connection-independent projections for analytics.

Image, mask, and annotation bytes remain on the configured NAS mounts.  This
module stores metadata and database-backed GeoJSON only; it never moves image
files.
"""
from __future__ import annotations

import ast
import json
import logging
import os
import re
from pathlib import Path
from typing import Any

import duckdb

logger = logging.getLogger(__name__)


def master_db_path() -> Path:
    return Path(
        os.environ.get("GEOINT_MASTER_DB_PATH")
        or os.environ.get("GEOINT_MOSAIC_DB_PATH")
        or os.environ.get("SATELLITE_DUCKDB_PATH")
        or "/app/db/geoint_master.duckdb"
    ).expanduser()


MASTER_DDL = """
INSTALL spatial;
LOAD spatial;

CREATE TABLE IF NOT EXISTS locations (
    location_id INTEGER PRIMARY KEY,
    location_name VARCHAR NOT NULL,
    center_lat DOUBLE,
    center_lon DOUBLE,
    radius_m DOUBLE,
    geom GEOMETRY,
    location_key VARCHAR,
    region_group VARCHAR,
    active BOOLEAN DEFAULT TRUE,
    timezone VARCHAR,
    source VARCHAR,
    created_at TIMESTAMP,
    updated_at TIMESTAMP
);

CREATE TABLE IF NOT EXISTS mosaics (
    mosaic_id BIGINT PRIMARY KEY,
    location_id INTEGER REFERENCES locations(location_id),
    mosaic_no INTEGER,
    acquisition_date DATE,
    zoom_level INTEGER,
    mosaic_filename VARCHAR,
    mosaic_path VARCHAR,
    preview_path VARCHAR,
    cog_path VARCHAR,
    worldfile_path VARCHAR,
    pixel_size_x DOUBLE,
    pixel_size_y DOUBLE,
    rotation_x DOUBLE,
    rotation_y DOUBLE,
    top_left_x DOUBLE,
    top_left_y DOUBLE,
    image_width_px INTEGER,
    image_height_px INTEGER,
    total_area_sq_m DOUBLE,
    provider VARCHAR,
    imagery_run_id VARCHAR,
    storage_pool VARCHAR,
    source VARCHAR,
    created_at TIMESTAMP
);

CREATE TABLE IF NOT EXISTS change_detection (
    change_id INTEGER PRIMARY KEY,
    location_id INTEGER REFERENCES locations(location_id),
    before_mosaic_no INTEGER,
    after_mosaic_no INTEGER,
    predict_file VARCHAR,
    created_at TIMESTAMP
);

CREATE TABLE IF NOT EXISTS feature_shapes (
    shape_id INTEGER PRIMARY KEY,
    source_type VARCHAR,
    change_id INTEGER REFERENCES change_detection(change_id),
    location_id INTEGER REFERENCES locations(location_id),
    mosaic_no INTEGER,
    feature_class VARCHAR,
    area_sq_m DOUBLE,
    geometry_wkt VARCHAR,
    created_at TIMESTAMP,
    geom GEOMETRY
);

CREATE SEQUENCE IF NOT EXISTS seq_alert_id START 1;
CREATE TABLE IF NOT EXISTS alerts (
    alert_id INTEGER PRIMARY KEY DEFAULT nextval('seq_alert_id'),
    change_id INTEGER REFERENCES change_detection(change_id),
    location_id INTEGER REFERENCES locations(location_id),
    location_name VARCHAR,
    before_date DATE,
    after_date DATE,
    total_area_sq_m DOUBLE,
    changed_area_sq_m DOUBLE,
    changed_area_percent DOUBLE,
    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
    is_read BOOLEAN DEFAULT FALSE,
    email_sent BOOLEAN DEFAULT FALSE,
    email_error VARCHAR,
    source VARCHAR DEFAULT 'core',
    fortress_change_run_id VARCHAR,
    deep_link VARCHAR
);
CREATE TABLE IF NOT EXISTS alert_config (
    id INTEGER PRIMARY KEY,
    from_email VARCHAR DEFAULT '',
    to_emails VARCHAR DEFAULT ''
);

CREATE TABLE IF NOT EXISTS catalog_locations (
    location_id INTEGER PRIMARY KEY,
    location_name VARCHAR NOT NULL,
    center_lat DOUBLE,
    center_lon DOUBLE,
    radius_m DOUBLE,
    source VARCHAR NOT NULL,
    updated_at TIMESTAMP NOT NULL
);
CREATE TABLE IF NOT EXISTS catalog_mosaics (
    mosaic_id BIGINT PRIMARY KEY,
    location_id INTEGER NOT NULL,
    mosaic_no INTEGER,
    acquisition_date DATE NOT NULL,
    zoom_level INTEGER NOT NULL,
    mosaic_filename VARCHAR,
    mosaic_path VARCHAR NOT NULL,
    preview_path VARCHAR,
    cog_path VARCHAR,
    worldfile_path VARCHAR,
    pixel_size_x DOUBLE,
    pixel_size_y DOUBLE,
    rotation_x DOUBLE,
    rotation_y DOUBLE,
    top_left_x DOUBLE,
    top_left_y DOUBLE,
    provider VARCHAR NOT NULL,
    imagery_run_id VARCHAR,
    source VARCHAR NOT NULL,
    created_at TIMESTAMP NOT NULL
);
CREATE TABLE IF NOT EXISTS catalog_changes (
    change_id VARCHAR PRIMARY KEY,
    location_id INTEGER NOT NULL,
    before_date DATE,
    after_date DATE,
    status VARCHAR,
    changed_area_sq_m DOUBLE,
    changed_area_percent DOUBLE,
    geojson_path VARCHAR,
    shapefile_manifest_path VARCHAR,
    output_root VARCHAR,
    source VARCHAR NOT NULL,
    created_at TIMESTAMP NOT NULL
);

CREATE TABLE IF NOT EXISTS change_runs (
    change_id VARCHAR PRIMARY KEY,
    location_id INTEGER REFERENCES locations(location_id),
    before_date DATE,
    after_date DATE,
    before_mosaic_id BIGINT REFERENCES mosaics(mosaic_id),
    after_mosaic_id BIGINT REFERENCES mosaics(mosaic_id),
    before_imagery_run_id VARCHAR,
    after_imagery_run_id VARCHAR,
    status VARCHAR NOT NULL DEFAULT 'completed',
    model_name VARCHAR,
    threshold DOUBLE,
    total_area_sq_m DOUBLE,
    valid_area_sq_m DOUBLE,
    changed_area_sq_m DOUBLE DEFAULT 0,
    changed_area_percent DOUBLE DEFAULT 0,
    feature_count INTEGER DEFAULT 0,
    cloud_scenario VARCHAR,
    cloud_quality VARCHAR,
    cloud_before_percent DOUBLE,
    cloud_after_percent DOUBLE,
    cloud_union_percent DOUBLE,
    change_geojson VARCHAR,
    cloud_before_geojson VARCHAR,
    cloud_after_geojson VARCHAR,
    cloud_union_geojson VARCHAR,
    storage_pool VARCHAR,
    mask_relative_path VARCHAR,
    diff_relative_path VARCHAR,
    cloud_mask_before_relative_path VARCHAR,
    cloud_mask_after_relative_path VARCHAR,
    cloud_mask_union_relative_path VARCHAR,
    output_root VARCHAR,
    manifest_path VARCHAR,
    shapefile_manifest_path VARCHAR,
    created_at TIMESTAMP
);
CREATE TABLE IF NOT EXISTS change_features (
    feature_id VARCHAR PRIMARY KEY,
    change_id VARCHAR NOT NULL REFERENCES change_runs(change_id),
    location_id INTEGER REFERENCES locations(location_id),
    feature_index INTEGER,
    feature_type VARCHAR NOT NULL,
    feature_class VARCHAR,
    area_sq_m DOUBLE,
    centroid_lat DOUBLE,
    centroid_lon DOUBLE,
    geometry_geojson VARCHAR,
    geometry_wkt VARCHAR,
    properties_json VARCHAR,
    created_at TIMESTAMP
);
CREATE TABLE IF NOT EXISTS scan_jobs (
    job_id VARCHAR PRIMARY KEY,
    location_id INTEGER REFERENCES locations(location_id),
    target_date DATE,
    status VARCHAR,
    tiles_total INTEGER DEFAULT 0,
    tiles_downloaded INTEGER DEFAULT 0,
    error_message VARCHAR,
    started_at TIMESTAMP,
    completed_at TIMESTAMP,
    created_at TIMESTAMP
);

CREATE INDEX IF NOT EXISTS idx_mosaics_location_date
    ON mosaics(location_id, acquisition_date);
CREATE INDEX IF NOT EXISTS idx_change_runs_location_after
    ON change_runs(location_id, after_date);
CREATE INDEX IF NOT EXISTS idx_change_features_change
    ON change_features(change_id);
CREATE INDEX IF NOT EXISTS idx_alerts_location_after
    ON alerts(location_id, after_date);
CREATE INDEX IF NOT EXISTS idx_scan_jobs_location_date
    ON scan_jobs(location_id, target_date);
"""


def _statements(sql: str) -> list[str]:
    return [part.strip() for part in sql.split(";") if part.strip()]


def _fortress_ddl() -> str:
    """Read the operational DDL without importing the Fortress application.

    Migration and first-boot schema creation must work before optional runtime
    packages (notably Yukta) are installed/importable.  Importing the
    ``fortress`` package just to access its constant executes the whole API
    package and used to make a clean migration fail for that unrelated reason.
    The DDL is still defined in one place; this extracts only its literal AST
    value and never executes the module.
    """
    schema_file = Path(__file__).resolve().parents[1] / "modules" / "medium_resolution" / "store" / "schema.py"
    tree = ast.parse(schema_file.read_text(encoding="utf-8"), filename=str(schema_file))
    for node in tree.body:
        if isinstance(node, ast.Assign) and any(
            isinstance(target, ast.Name) and target.id == "FORTRESS_DDL"
            for target in node.targets
        ):
            value = ast.literal_eval(node.value)
            if isinstance(value, str):
                return value
    raise RuntimeError(f"FORTRESS_DDL was not found in {schema_file}")


def migrate_monitoring_tables(conn: Any) -> dict[str, int]:
    """Rename the operations store's tables by copying: ``fortress_<x>`` -> ``monitoring_<x>``. Idempotent, verified, all-or-nothing.

    The shared operations store used to name its tables after the first customer. DuckDB cannot rename a table that has indexes or
    foreign keys, so each old table is copied into its new (already created) table by column name, the row counts are compared, and only
    then are the old tables dropped (children first), inside one transaction. Nothing happens on a database that has no old tables.
    If an old and a new table BOTH hold rows the migration stops without changing anything: that needs a person (take a backup first).
    Returns {new table: rows copied}.
    """
    new_tables: list[str] = []
    for m in re.finditer(r"CREATE TABLE IF NOT EXISTS (monitoring_\w+)", _fortress_ddl()):
        if m.group(1) not in new_tables:
            new_tables.append(m.group(1))
    present = {r[0] for r in conn.execute("SELECT table_name FROM information_schema.tables WHERE table_schema = 'main'").fetchall()}
    pairs = [("fortress_" + n[len("monitoring_"):], n) for n in new_tables]
    legacy = [(old, new) for old, new in pairs if old in present]
    if not legacy:
        return {}
    absent = [new for _old, new in legacy if new not in present]
    if absent:
        raise RuntimeError(f"cannot migrate: the new tables {absent} were not created first")
    copied: dict[str, int] = {}
    conn.execute("BEGIN TRANSACTION")
    try:
        for old, new in legacy:                                   # parents before children (creation order)
            old_cols = [r[1] for r in conn.execute(f"PRAGMA table_info('{old}')").fetchall()]
            new_info = conn.execute(f"PRAGMA table_info('{new}')").fetchall()           # (cid, name, type, notnull, default, pk)
            new_cols = [r[1] for r in new_info]
            common = [c for c in new_cols if c in old_cols]
            # an older build added some columns as optional; the new definition says NOT NULL DEFAULT x: old NULL means "the default"
            fill = {r[1]: r[4] for r in new_info if r[3] and r[4] is not None and r[1] in old_cols}
            rows_old = conn.execute(f"SELECT COUNT(*) FROM {old}").fetchone()[0]
            rows_new = conn.execute(f"SELECT COUNT(*) FROM {new}").fetchone()[0]
            if rows_old and rows_new:
                raise RuntimeError(f"cannot migrate: both {old} ({rows_old} rows) and {new} ({rows_new} rows) hold data; resolve by hand")
            if rows_old:
                cols = ", ".join(common)
                select = ", ".join(f"COALESCE({c}, {fill[c]})" if c in fill else c for c in common)
                conn.execute(f"INSERT INTO {new} ({cols}) SELECT {select} FROM {old}")
                after = conn.execute(f"SELECT COUNT(*) FROM {new}").fetchone()[0]
                if after != rows_old:
                    raise RuntimeError(f"cannot migrate: {new} has {after} rows after the copy, expected {rows_old}")
            copied[new] = rows_old
        for old, _new in reversed(legacy):                        # children before parents
            conn.execute(f"DROP TABLE {old}")
        conn.execute("COMMIT")
    except Exception:
        conn.execute("ROLLBACK")
        raise
    logger.info("Operations store: renamed %d fortress_* tables to monitoring_* (%d rows copied)", len(copied), sum(copied.values()))
    return copied


def seed_scan_defaults(conn: Any) -> None:
    """Make sure the default scan configuration and scheduler state exist (idempotent).

    The automatic daily scan starts **disabled**. A stored "on" that no administrator ever confirmed with their password (it came from
    the old environment switch) is switched off once. Used both for a dedicated operations database and for the master database
    (a fresh install would otherwise have no configuration row at all and the scan settings API would answer 503).
    """
    from datetime import datetime, timezone

    now = datetime.now(timezone.utc).replace(tzinfo=None)
    if conn.execute("SELECT COUNT(*) FROM monitoring_scan_config WHERE config_id = 'default'").fetchone()[0] == 0:
        conn.execute(
            """INSERT INTO monitoring_scan_config (
                config_id, name, enabled, frequency, local_time, timezone,
                location_scope, acquisition_policy, ingestion_mode,
                lookback_days, max_scene_cloud_percent,
                min_tile_coverage_percent, planet_zoom_level, change_model,
                change_threshold, max_cloud_percent, min_valid_pixel_percent,
                alert_enabled, min_changed_area_percent,
                min_changed_area_sq_m, min_feature_count, dry_run,
                recipient_emails, created_at, updated_at
            ) VALUES ('default', 'Fortress regular scan', ?, 'daily', ?, ?,
                'all_enabled', 'latest_available', 'auto', 0, 30, 50, 15,
                'mccanet', 0.5, 60, 50, true, 0, 500, 0, false, '', ?, ?)
            """,
            [
                False,                                   # the automatic scan always starts off; an administrator switches it on with their password
                os.environ.get("FORTRESS_DEFAULT_SCAN_TIME", "10:00"),
                os.environ.get("FORTRESS_TIMEZONE", "Asia/Kolkata"),
                now,
                now,
            ],
        )
    else:
        conn.execute("""UPDATE monitoring_scan_config SET enabled = false
                         WHERE config_id = 'default' AND enabled = true
                           AND NOT EXISTS (SELECT 1 FROM monitoring_audit_log WHERE action = 'scan.auto_enable')""")
    if conn.execute("SELECT COUNT(*) FROM monitoring_scheduler_state WHERE state_id = 1").fetchone()[0] == 0:
        conn.execute(
            "INSERT INTO monitoring_scheduler_state (state_id, paused, updated_at) VALUES (1, false, ?)",
            [now],
        )


def backfill_change_items(conn: Any) -> int:
    """Copy already-finished change runs into the keyword-tagged history, once.

    Scans that finished before the change store existed have no item row. A
    marker in the correction-meta table makes this a one-time, non-destructive
    migration: it inserts (never updates) items keyed by ``run:<change_run_id>``.
    """
    from datetime import datetime, timezone

    if conn.execute("SELECT 1 FROM monitoring_correction_meta WHERE key = 'change_items_backfilled'").fetchone():
        return 0
    rows = conn.execute(
        """SELECT r.change_run_id, r.location_id, l.location_name, l.created_by, r.before_date, r.after_date,
                  r.changed_area_sq_m, r.changed_area_percent, r.changed_feature_count, r.status, r.model,
                  COALESCE(r.geojson_path, r.shapefile_manifest_path, r.output_root)
             FROM monitoring_change_runs r LEFT JOIN monitoring_locations l ON l.location_id = r.location_id
            WHERE r.status = 'completed'"""
    ).fetchall()
    now = datetime.now(timezone.utc).replace(tzinfo=None)
    for run_id, location_id, name, owner, before, after, area, percent, features, status, model, artifact in rows:
        keyword = "border" if int(location_id or 0) >= 1_000_000_000 else "scan"
        conn.execute(
            """INSERT INTO monitoring_change_items
                   (item_id, keyword, owner, location_id, location_name, title, summary, payload_json,
                    geojson, artifact_path, parent_item_id, created_at, updated_at)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?, NULL, ?, NULL, ?, ?)
               ON CONFLICT(item_id) DO NOTHING""",
            [f"run:{run_id}", keyword, owner, location_id, name,
             f"{name or 'Monitored place'}: {before} → {after}",
             f"{round(float(area or 0)):,} m² changed ({round(float(percent or 0), 2)}%) · {features or 0} polygons",
             json.dumps({"change_run_id": str(run_id), "status": status, "model": model,
                         "changed_area_sq_m": area, "changed_area_percent": percent, "feature_count": features},
                        separators=(",", ":")),
             artifact, now, now],
        )
    conn.execute("INSERT OR IGNORE INTO monitoring_correction_meta (key, value) VALUES ('change_items_backfilled', '1')")
    return len(rows)


def backfill_processing_items(conn: Any) -> int:
    """Add already-kept Processing comparisons to the keyword-tagged history, once.

    Processing results live as folders with meta.json on the change-output
    share, not as database rows. This mirrors them as keyword `processing`
    items so Administration → Change history and the Manually processed tab
    can show them with a download and a before/after review link.
    """
    from datetime import datetime, timezone

    if conn.execute("SELECT 1 FROM monitoring_correction_meta WHERE key = 'processing_items_backfilled'").fetchone():
        return 0
    try:
        from geoint.sdk import monitoring

        provider = monitoring.get() if monitoring.registered() else None
        root = provider.analyses_root() if provider is not None and provider.analyses_root is not None else None
        folders = [f for f in root.iterdir() if f.is_dir()] if root is not None and root.is_dir() else []
    except Exception:  # noqa: BLE001 - no customer module registered in a GeoInt-only process
        folders = []
    now = datetime.now(timezone.utc).replace(tzinfo=None)
    added = 0
    for folder in folders:
        meta_path = folder / "meta.json"
        if not meta_path.is_file():
            continue
        try:
            record = json.loads(meta_path.read_text(encoding="utf-8"))
        except Exception:  # noqa: BLE001
            continue
        analysis_id = str(record.get("analysis_id") or folder.name)
        stats = dict(record.get("stats") or {})
        before, after = record.get("before_date"), record.get("after_date")
        geojson = None
        try:
            polys = folder / "changes.geojson"
            if polys.is_file():
                geojson = json.loads(polys.read_text(encoding="utf-8"))
        except Exception:  # noqa: BLE001
            geojson = None
        payload = {
            "analysis_id": analysis_id, "file_id": record.get("file_id"), "model": record.get("model"),
            "before_date": str(before), "after_date": str(after), "kind": record.get("kind"),
            "source": stats.get("source"), "change_percentage": stats.get("change_percentage"),
            "feature_count": stats.get("feature_count"), "expires_at": str(record.get("expires_at") or ""),
        }
        conn.execute(
            """INSERT INTO monitoring_change_items
                   (item_id, keyword, owner, location_id, location_name, title, summary, payload_json,
                    geojson, artifact_path, parent_item_id, created_at, updated_at)
               VALUES (?, 'processing', ?, NULL, NULL, ?, ?, ?, ?, NULL, NULL, ?, ?)
               ON CONFLICT(item_id) DO NOTHING""",
            [f"processing:{analysis_id}", record.get("owner"),
             (f"{record.get('label') or 'Processing'}: {before} → {after}" if before and after else f"{record.get('label') or 'Processing'} (pictures)"),
             f"{round(float(stats.get('change_percentage') or 0), 2)}% changed · {stats.get('feature_count') or 0} areas",
             json.dumps(payload, separators=(",", ":")),
             json.dumps(geojson, separators=(",", ":")) if geojson is not None else None,
             now, now],
        )
        added += 1
    conn.execute("INSERT OR IGNORE INTO monitoring_correction_meta (key, value) VALUES ('processing_items_backfilled', '1')")
    return added


def ensure_master_schema(path: str | Path | None = None) -> Path:
    """Create/upgrade the master schema without deleting existing rows."""
    target = Path(path or master_db_path()).expanduser().resolve()
    target.parent.mkdir(parents=True, exist_ok=True)
    conn = duckdb.connect(str(target))
    try:
        for statement in _statements(MASTER_DDL):
            conn.execute(statement)
        # Fortress tables are kept in the same physical file.  Extracting its
        # literal DDL avoids maintaining a second copy and keeps migrations
        # independent of optional runtime packages.
        for statement in _statements(_fortress_ddl()):
            conn.execute(statement)
        migrate_monitoring_tables(conn)       # a database made by an older build still has fortress_* tables: copy them over, once
        # The master DB is persistent across deployments.  CREATE TABLE IF NOT
        # EXISTS preserves an older monitoring_scan_runs definition, so keep its
        # additive runtime columns in sync before any API/status query opens a
        # connection.  This is intentionally non-destructive: existing rows
        # remain untouched and new fields are nullable for legacy runs.
        for table, column, definition in (
            ("monitoring_scan_runs", "stage", "VARCHAR"),
            ("monitoring_scan_runs", "progress_percent", "DOUBLE"),
            ("monitoring_scan_runs", "current_item_id", "VARCHAR"),
            ("monitoring_scan_runs", "current_location_name", "VARCHAR"),
            ("monitoring_scan_runs", "current_message", "VARCHAR"),
            ("monitoring_scan_runs", "compare_two_dates", "BOOLEAN"),
            ("monitoring_scan_runs", "requested_before_date", "DATE"),
            ("monitoring_scan_runs", "requested_after_date", "DATE"),
            ("monitoring_scan_runs", "next_retry_at_utc", "TIMESTAMP"),
            ("monitoring_scan_items", "stage", "VARCHAR"),
            ("monitoring_scan_items", "progress_percent", "DOUBLE"),
            ("monitoring_scan_items", "message", "VARCHAR"),
            ("change_runs", "snow_before_percent", "DOUBLE"),
            ("change_runs", "snow_after_percent", "DOUBLE"),
            ("change_runs", "snow_before_geojson", "VARCHAR"),
            ("change_runs", "snow_after_geojson", "VARCHAR"),
        ):
            conn.execute(f"ALTER TABLE {table} ADD COLUMN IF NOT EXISTS {column} {definition}")
        # Existing master databases may have persisted the old one-day
        # lookback policy. Daily scans are exact-day only; missing current-day
        # imagery is handled by the scheduler retry state instead.
        seed_scan_defaults(conn)      # a fresh install must have a (disabled) default scan configuration
        conn.execute("UPDATE monitoring_scan_config SET lookback_days = 0 WHERE config_id = 'default'")
        backfill_change_items(conn)   # existing finished results become downloadable history, once
        backfill_processing_items(conn)   # and the Processing comparisons kept on disk
        # Planet mosaic IDs are deterministic signed 64-bit hashes.  The
        # legacy Fortress DDL used INTEGER (32-bit) for this one column, which
        # makes an otherwise valid live row impossible to migrate or ingest.
        mosaic_id_type = conn.execute(
            """SELECT data_type FROM information_schema.columns
               WHERE table_name = 'monitoring_imagery_runs'
                 AND column_name = 'mosaic_id'"""
        ).fetchone()
        if mosaic_id_type and str(mosaic_id_type[0]).upper() != "BIGINT":
            conn.execute(
                "ALTER TABLE monitoring_imagery_runs ALTER COLUMN mosaic_id TYPE BIGINT"
            )
        conn.execute(
            "ALTER TABLE monitoring_catalog_sync_jobs ADD COLUMN IF NOT EXISTS nas_signature VARCHAR"
        )
        if conn.execute("SELECT COUNT(*) FROM alert_config WHERE id = 1").fetchone()[0] == 0:
            conn.execute("INSERT INTO alert_config (id, from_email, to_emails) VALUES (1, '', '')")

        # Migrate any hardcoded UNC server/IP paths (e.g. \\<server>\<share>\...)
        # to IP-relative paths (\Data_Annotations\...) so the NAS IP is strictly driven by
        # environment variables (GEOINT_MOSAIC_SMB_SERVER) with zero DB migrations required.
        for tbl, cols in (
            ("catalog_mosaics", ["mosaic_path", "worldfile_path", "preview_path"]),
            ("mosaics", ["mosaic_path", "worldfile_path", "preview_path"]),
            ("monitoring_imagery_runs", ["mosaic_path", "preview_path"]),
        ):
            for col in cols:
                try:
                    conn.execute(
                        f"UPDATE {tbl} SET {col} = regexp_replace({col}, '^[\\\\/]{{2}}[^\\\\/]+', '') WHERE {col} LIKE '\\\\%' OR {col} LIKE '//%'"
                    )
                except Exception:
                    pass

        # Normalize alert deep links to relative paths (/?changeRun=...)
        for tbl in ("alerts", "monitoring_alerts"):
            try:
                conn.execute(
                    f"UPDATE {tbl} SET deep_link = regexp_replace(deep_link, '^https?://[^/]+', '') WHERE deep_link LIKE 'http%'"
                )
            except Exception:
                pass

        conn.commit()
    finally:
        conn.close()
    return target


def ensure_master_views(conn: Any) -> None:
    """Create the persistent analytics projection on the master file."""
    statements = (
        """
        CREATE OR REPLACE VIEW geoint_locations AS
        SELECT location_id, location_name, center_lat, center_lon, radius_m, source
        FROM locations
        WHERE COALESCE(active, TRUE)
        """,
        """
        CREATE OR REPLACE VIEW geoint_mosaics AS
        SELECT m.mosaic_id, m.location_id, m.mosaic_no, m.acquisition_date,
               m.zoom_level, m.mosaic_filename, m.mosaic_path, m.preview_path,
               m.cog_path, m.worldfile_path, m.pixel_size_x, m.pixel_size_y,
               m.rotation_x, m.rotation_y, m.top_left_x, m.top_left_y,
               COALESCE(m.total_area_sq_m, PI() * POWER(COALESCE(l.radius_m, 0), 2)) AS total_area_sq_m,
               COALESCE(m.source, 'historical') AS source
        FROM mosaics m LEFT JOIN locations l ON l.location_id = m.location_id
        WHERE NOT {PHANTOM}
        UNION ALL
        -- Pictures of places scanned live (the Fortress catalogue): they are not in ``mosaics``, so without this the chatbot and the analytics saw
        -- "no imagery" for a place such as one added on the screen. Their ids are negative, so they never clash with the historical ones.
        SELECT c.mosaic_id, c.location_id, c.mosaic_no, c.acquisition_date,
               c.zoom_level, c.mosaic_filename, c.mosaic_path, c.preview_path,
               c.cog_path, c.worldfile_path, c.pixel_size_x, c.pixel_size_y,
               c.rotation_x, c.rotation_y, c.top_left_x, c.top_left_y,
               PI() * POWER(COALESCE(l2.radius_m, 0), 2) AS total_area_sq_m,
               'live' AS source
        FROM catalog_mosaics c JOIN locations l2 ON l2.location_id = c.location_id
        WHERE c.source = 'live' AND c.location_id < 1000000000
          AND NOT EXISTS (SELECT 1 FROM mosaics m2 WHERE m2.location_id = c.location_id
                          AND m2.acquisition_date = c.acquisition_date AND m2.zoom_level = c.zoom_level)
        """,
        """
        CREATE OR REPLACE VIEW geoint_change_events AS
        SELECT change_id, location_id, before_date, after_date, status,
               changed_area_sq_m, changed_area_percent, total_area_sq_m,
               valid_area_sq_m,
               model_name, threshold, feature_count,
               cloud_before_percent, cloud_after_percent, cloud_union_percent,
               change_geojson, cloud_before_geojson, cloud_after_geojson,
               cloud_union_geojson, output_root,
               COALESCE(storage_pool, 'live') AS source
        FROM change_runs
        """,
        """
        CREATE OR REPLACE VIEW geoint_feature_shapes AS
        SELECT feature_id AS shape_id, feature_type AS source_type,
               change_id, location_id, CAST(NULL AS INTEGER) AS mosaic_no,
               feature_class, area_sq_m
        FROM change_features
        """,
        """
        CREATE OR REPLACE VIEW geoint_coverage AS
        SELECT location_id, location_id AS source_location_id,
               SUM(CASE WHEN feature_type = 'cloud' THEN area_sq_m ELSE 0 END) AS coverage_sq_m
        FROM change_features
        GROUP BY location_id
        """,
    )
    from .mosaic_dates import phantom_row_sql

    for statement in statements:
        conn.execute(statement.replace("{PHANTOM}", phantom_row_sql("m", "mosaics")))


def ensure_master_runtime(path: str | Path | None = None) -> Path:
    """Bootstrap schema and views before application connections are opened."""
    target = ensure_master_schema(path)
    conn = duckdb.connect(str(target))
    try:
        ensure_master_views(conn)
        conn.commit()
    finally:
        conn.close()
    return target


def _cloud_collections(payload: dict[str, Any]) -> tuple[dict[str, Any], dict[str, Any], dict[str, Any]]:
    """Split the model's combined cloud GeoJSON into DB-owned layer payloads."""
    features = payload.get("features") if isinstance(payload.get("features"), list) else []
    by_side: dict[str, list[dict[str, Any]]] = {"before": [], "after": []}
    for feature in features:
        if not isinstance(feature, dict) or not feature.get("geometry"):
            continue
        properties = feature.get("properties") or {}
        side = properties.get("cloud_side")
        if side not in by_side:
            side = str(properties.get("feature") or "").removeprefix("cloud_")
        if side in by_side:
            by_side[side].append(feature)

    def collection(side: str) -> dict[str, Any]:
        return {
            "type": "FeatureCollection",
            "name": f"cloud_{side}",
            "metadata": payload.get("metadata") or {},
            "statistics": {"feature_count": len(by_side[side])},
            "features": by_side[side],
        }

    # Keep the original combined payload for the union layer. It preserves the
    # exact cloud polygons and metadata emitted by the detector; the frontend
    # can render it without depending on a NAS GeoJSON file.
    union = dict(payload)
    union.setdefault("type", "FeatureCollection")
    return collection("before"), collection("after"), union


def _snow_collections(payload: dict[str, Any]) -> tuple[dict[str, Any], dict[str, Any], dict[str, Any]]:
    """Split the model's combined snow GeoJSON (``snow/<id>_snow.geojson``) into its before / after layer payloads, plus the percentages it carries."""
    features = payload.get("features") if isinstance(payload.get("features"), list) else []
    by_side: dict[str, list[dict[str, Any]]] = {"before": [], "after": []}
    for feature in features:
        if not isinstance(feature, dict) or not feature.get("geometry"):
            continue
        properties = feature.get("properties") or {}
        side = properties.get("snow_side")
        if side not in by_side:
            side = str(properties.get("feature") or "").removeprefix("snow_")
        if side in by_side:
            by_side[side].append(feature)
    meta = ((payload.get("metadata") or {}).get("snow") or {})
    percents = {"before": meta.get("before_percentage"), "after": meta.get("after_percentage")}

    def collection(side: str) -> dict[str, Any]:
        return {"type": "FeatureCollection", "name": f"snow_{side}", "metadata": payload.get("metadata") or {},
                "statistics": {"feature_count": len(by_side[side])}, "features": by_side[side]}

    return collection("before"), collection("after"), percents


def _read_snow_payload(root: Path) -> dict[str, Any] | None:
    """The run's snow GeoJSON (``snow/*_snow.geojson``), or None when snow detection did not run for it."""
    if not root.is_dir():
        return None
    for candidate in reversed(sorted((root / "snow").glob("*_snow.geojson"))):
        try:
            value = json.loads(candidate.read_text(encoding="utf-8"))
        except (OSError, UnicodeError, ValueError):
            continue
        if isinstance(value, dict):
            return value
    return None


def _read_cloud_payload(root: Path) -> tuple[dict[str, Any] | None, Path | None]:
    if not root.is_dir():
        return None, None
    candidates = sorted((root / "geojson").glob("*_cloud.geojson"))
    for candidate in reversed(candidates):
        try:
            value = json.loads(candidate.read_text(encoding="utf-8"))
        except (OSError, UnicodeError, ValueError):
            continue
        if isinstance(value, dict):
            return value, candidate

    # Older live runs persisted the cloud masks and their PGWs but did not
    # persist the vector companion.  Reuse those already-georeferenced masks
    # instead of running GPU inference again.  This keeps the repair fast and
    # guarantees that the generated vectors use the exact same pixel grid as
    # the cloud layers already shown/exported by the run.
    cloud_dir = root / "cloud"
    before_files = sorted(cloud_dir.glob("*_cloud_before.png"))
    after_files = sorted(cloud_dir.glob("*_cloud_after.png"))
    if not before_files and not after_files:
        return None, None
    try:
        import numpy as np
        from PIL import Image
        from geoint.modules.medium_resolution.change_detection.postprocessing.polygonize import export_cloud_geojson

        before_path = before_files[-1] if before_files else None
        after_path = after_files[-1] if after_files else None

        def load_mask(path: Path | None) -> tuple[Any | None, list[float] | None]:
            if path is None:
                return None, None
            pgw_path = path.with_suffix(".pgw")
            values = [
                float(line.strip())
                for line in pgw_path.read_text(encoding="utf-8").splitlines()
                if line.strip()
            ]
            if len(values) < 6:
                return None, None
            with Image.open(path) as image:
                rgba = np.asarray(image.convert("RGBA"))
            # The mask PNGs are white cloud pixels, opaque valid pixels, and
            # transparent uncovered pixels.  Preserve both conditions so the
            # vector layer never turns no-data into a cloud polygon.
            mask = (rgba[..., :3].max(axis=2) > 0) & (rgba[..., 3] > 0)
            return mask, values[:6]

        before_mask, before_pgw = load_mask(before_path)
        after_mask, after_pgw = load_mask(after_path)
        pgw = before_pgw or after_pgw
        if pgw is None:
            return None, None
        reference = before_mask if before_mask is not None else after_mask
        if reference is None:
            return None, None
        height, width = reference.shape
        if before_mask is not None and before_mask.shape != reference.shape:
            before_mask = None
        if after_mask is not None and after_mask.shape != reference.shape:
            after_mask = None
        file_source = before_path or after_path
        assert file_source is not None
        file_id = file_source.stem.rsplit("_cloud_", 1)[0]
        geojson_path, payload = export_cloud_geojson(
            before_mask,
            after_mask,
            pgw,
            str(root),
            file_id,
            width,
            height,
            metadata={},
            source_crs="EPSG:4326",
        )
        return payload, Path(geojson_path)
    except Exception:
        logger.exception("Could not reconstruct cloud GeoJSON from masks in %s", root)
        return None, None


def _sync_canonical_change_run_cursor(conn: Any, change_run_id: str) -> bool:
    """Mirror one Fortress run into the canonical relational tables.

    Fortress operation tables remain the compatibility write surface, while
    ``change_runs``/``change_features`` are the database-native read surface.
    Keeping this mirror in one transaction makes new scans and maintenance
    reprocessing populate the same cloud layers as the initial migration.
    """
    row = conn.execute(
        """SELECT cr.change_run_id, cr.location_id, cr.before_date, cr.after_date,
                      cr.status, cr.model, cr.threshold, cr.total_area_sq_m,
                      cr.valid_area_sq_m, cr.changed_area_sq_m, cr.changed_area_percent,
                      cr.changed_feature_count, cr.cloud_before_percent,
                      cr.cloud_after_percent, cr.cloud_union_percent, cr.output_root,
                      cr.manifest_path, cr.geojson_path, cr.shapefile_manifest_path,
                      cr.started_at_utc, cr.finished_at_utc,
                      cr.before_imagery_run_id, cr.after_imagery_run_id,
                      bi.mosaic_id, ai.mosaic_id
                 FROM monitoring_change_runs cr
                 LEFT JOIN monitoring_imagery_runs bi ON bi.imagery_run_id = cr.before_imagery_run_id
                 LEFT JOIN monitoring_imagery_runs ai ON ai.imagery_run_id = cr.after_imagery_run_id
                WHERE cr.change_run_id = ?""",
        [change_run_id],
    ).fetchone()
    if row and int(row[1]) < 1_000_000_000:
        ensure_canonical_locations(conn)      # the run has a foreign key to its place
    if row and int(row[1]) >= 1_000_000_000:
        return False         # a border-corridor block: it lives only in the Fortress operations tables (the canonical tables have a foreign key to the core places)
    if not row:
        return False

    (
        run_id, location_id, before_date, after_date, status, model, threshold,
        total_area, valid_area, changed_area, changed_percent, feature_count,
        cloud_before, cloud_after, cloud_union, output_root, manifest_path,
        geojson_path, shapefile_path, started_at, finished_at,
        before_imagery, after_imagery, before_mosaic, after_mosaic,
    ) = row
    # Live mosaics are registered in the Fortress catalogue and may not exist in the core ``mosaics`` table. The
    # core row has a real foreign key to it, so an unknown id is stored as NULL (the run is still keyed by its own id
    # and the review reads its pictures from the Fortress tables). Before this, such runs could never be stored at all.
    def _core_mosaic(mosaic_id: Any) -> Any:
        if mosaic_id is None:
            return None
        return mosaic_id if conn.execute("SELECT 1 FROM mosaics WHERE mosaic_id = ? LIMIT 1", [mosaic_id]).fetchone() else None

    before_mosaic, after_mosaic = _core_mosaic(before_mosaic), _core_mosaic(after_mosaic)
    change_geojson = None
    if geojson_path:
        try:
            candidate = Path(str(geojson_path))
            if candidate.is_file():
                change_geojson = candidate.read_text(encoding="utf-8")
        except (OSError, UnicodeError):
            pass
    # A completed run with zero detected polygons is still a valid change
    # result. Persist an explicit empty FeatureCollection so alert links,
    # chatbot responses, and exports never have to interpret NULL as either
    # "no change" or "missing artifact".
    if change_geojson is None and not int(feature_count or 0):
        change_geojson = json.dumps(
            {
                "type": "FeatureCollection",
                "name": str(run_id),
                "metadata": {
                    "change_id": str(run_id),
                    "before_date": str(before_date) if before_date is not None else None,
                    "after_date": str(after_date) if after_date is not None else None,
                    "source": "geoint_master.duckdb",
                    "feature_count": 0,
                },
                "features": [],
            },
            separators=(",", ":"),
        )
    snow_payload = _read_snow_payload(Path(str(output_root or "")))
    cloud_payload, cloud_path = _read_cloud_payload(Path(str(output_root or "")))
    cloud_before_json = cloud_after_json = cloud_union_json = None
    cloud_before_path = cloud_after_path = cloud_union_path = None
    if cloud_payload is not None:
        before_payload, after_payload, union_payload = _cloud_collections(cloud_payload)
        cloud_before_json = json.dumps(before_payload, separators=(",", ":"))
        cloud_after_json = json.dumps(after_payload, separators=(",", ":"))
        cloud_union_json = json.dumps(union_payload, separators=(",", ":"))
        root = Path(str(output_root)).resolve()
        for side in ("before", "after", "union"):
            candidate = root / "cloud" / f"{Path(cloud_path).stem.replace('_cloud', '')}_cloud_{side}.png"
            if candidate.is_file():
                relative = str(candidate.relative_to(root)).replace("\\", "/")
            else:
                relative = None
            if side == "before":
                cloud_before_path = relative
            elif side == "after":
                cloud_after_path = relative
            else:
                cloud_union_path = relative

    # DuckDB implements INSERT ... ON CONFLICT by replacing the conflicting
    # parent row. The canonical tables have real foreign keys, so replacing a
    # change_runs row that already has change_features/feature_shapes is not
    # legal. Update in place and insert only when the parent is absent.
    existing = conn.execute(
        "SELECT 1 FROM change_runs WHERE change_id = ? LIMIT 1", [str(run_id)]
    ).fetchone()
    if existing:
        conn.execute(
            """UPDATE change_runs SET
                       cloud_before_percent = ?, cloud_after_percent = ?,
                       cloud_union_percent = ?,
                       change_geojson = COALESCE(?, change_geojson),
                       cloud_before_geojson = COALESCE(?, cloud_before_geojson),
                       cloud_after_geojson = COALESCE(?, cloud_after_geojson),
                       cloud_union_geojson = COALESCE(?, cloud_union_geojson),
                       cloud_mask_before_relative_path = COALESCE(?, cloud_mask_before_relative_path),
                       cloud_mask_after_relative_path = COALESCE(?, cloud_mask_after_relative_path),
                       cloud_mask_union_relative_path = COALESCE(?, cloud_mask_union_relative_path),
                       output_root = COALESCE(?, output_root),
                       manifest_path = COALESCE(?, manifest_path),
                       shapefile_manifest_path = COALESCE(?, shapefile_manifest_path)
                 WHERE change_id = ?""",
            [
                cloud_before, cloud_after, cloud_union, change_geojson,
                cloud_before_json, cloud_after_json, cloud_union_json,
                cloud_before_path, cloud_after_path, cloud_union_path,
                output_root, manifest_path, shapefile_path, str(run_id),
            ],
        )
    else:
        conn.execute(
            """INSERT INTO change_runs (
                       change_id, location_id, before_date, after_date, before_mosaic_id,
                       after_mosaic_id, before_imagery_run_id, after_imagery_run_id,
                       status, model_name, threshold, total_area_sq_m, valid_area_sq_m,
                       changed_area_sq_m, changed_area_percent, feature_count,
                       cloud_before_percent, cloud_after_percent, cloud_union_percent,
                       change_geojson, cloud_before_geojson, cloud_after_geojson,
                       cloud_union_geojson, storage_pool, mask_relative_path,
                       diff_relative_path, cloud_mask_before_relative_path,
                       cloud_mask_after_relative_path, cloud_mask_union_relative_path,
                       output_root, manifest_path, shapefile_manifest_path, created_at
                   ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?,
                             'live', NULL, NULL, ?, ?, ?, ?, ?, ?, ?)""",
            [
                str(run_id), location_id, before_date, after_date, before_mosaic, after_mosaic,
                before_imagery, after_imagery, status or "completed", model, threshold,
                total_area, valid_area, changed_area or 0, changed_percent or 0,
                feature_count or 0, cloud_before, cloud_after, cloud_union, change_geojson,
                cloud_before_json, cloud_after_json, cloud_union_json,
                cloud_before_path, cloud_after_path, cloud_union_path,
                output_root, manifest_path, shapefile_path, finished_at or started_at,
            ],
        )

    # Snow outlines and percentages (second preprocess model). Kept when present; a re-sync after the output folder is gone never blanks them.
    if snow_payload is not None:
        snow_before, snow_after, snow_pcts = _snow_collections(snow_payload)
        conn.execute(
            """UPDATE change_runs SET snow_before_percent = COALESCE(?, snow_before_percent), snow_after_percent = COALESCE(?, snow_after_percent),
                      snow_before_geojson = ?, snow_after_geojson = ? WHERE change_id = ?""",
            [snow_pcts["before"], snow_pcts["after"], json.dumps(snow_before, separators=(",", ":")),
             json.dumps(snow_after, separators=(",", ":")), str(run_id)])

    # The changed polygons too (the trend, the timeline and the exports read them from ``change_features``).
    if change_geojson:
        store_change_polygons(conn, str(run_id), int(location_id), change_geojson)

    # Cloud polygons are first-class canonical features. Do not duplicate them
    # when a reprocess updates the same run.
    prefix = f"live-cloud:{run_id}:"
    # Filter by change_id first: a LIKE prefix alone cannot use an index and scanned the whole table for every run.
    conn.execute("DELETE FROM change_features WHERE change_id = ? AND feature_id LIKE ?", [str(run_id), prefix + "%"])
    if cloud_payload is not None:
        from shapely.geometry import shape
        from shapely import wkt as shapely_wkt

        for index, feature in enumerate(cloud_payload.get("features") or [], start=1):
            if not isinstance(feature, dict) or not feature.get("geometry"):
                continue
            properties = dict(feature.get("properties") or {})
            side = properties.get("cloud_side") or str(properties.get("feature") or "").removeprefix("cloud_")
            if side not in {"before", "after"}:
                continue
            try:
                geometry_wkt = shapely_wkt.dumps(shape(feature["geometry"]), rounding_precision=8)
            except Exception:
                continue
            conn.execute(
                """INSERT INTO change_features (
                           feature_id, change_id, location_id, feature_index,
                           feature_type, feature_class, area_sq_m,
                           geometry_geojson, geometry_wkt, properties_json, created_at
                       ) VALUES (?, ?, ?, ?, 'cloud', ?, ?, ?, ?, ?, CURRENT_TIMESTAMP)""",
                [
                    f"{prefix}{side}:{index}", str(run_id), location_id, index,
                    f"cloud_{side}", properties.get("cloud_area_sqm") or 0,
                    json.dumps(feature["geometry"], separators=(",", ":")),
                    geometry_wkt, json.dumps(properties, separators=(",", ":")),
                ],
            )
    return True


def sync_canonical_change_run(change_run_id: str) -> bool:
    """Synchronize one live operation run into the canonical master tables."""
    from .database import get_shared_duckdb, locked_shared_duckdb

    path = master_db_path()
    with locked_shared_duckdb(path):
        conn = get_shared_duckdb(str(path), load_spatial=True, read_only=False).cursor()
        try:
            updated = _sync_canonical_change_run_cursor(conn, str(change_run_id))
            conn.commit()
        finally:
            conn.close()
    if updated:
        # The keyword-tagged history and the download/QA flows read
        # monitoring_change_items. Record the finished result there too, once
        # per change run, using the same id so a re-sync only refreshes it.
        try:
            _record_change_item(change_run_id)
        except Exception:                                       # noqa: BLE001 - history must never fail a scan
            logger.exception("Could not add change run %s to the change history", change_run_id)
    return updated


def _record_change_item(change_run_id: str) -> None:
    """Mirror one finished Fortress change run into the keyword-tagged change store."""
    from geoint.modules.medium_resolution.store import change_items
    from geoint.modules.medium_resolution.store.schema import with_ops_read

    row = with_ops_read(lambda c: c.execute(
        """SELECT r.location_id, l.location_name, l.created_by, r.before_date, r.after_date, r.status,
                  r.model, r.changed_area_sq_m, r.changed_area_percent, r.changed_feature_count,
                  r.output_root, r.shapefile_manifest_path, r.geojson_path
             FROM monitoring_change_runs r LEFT JOIN monitoring_locations l ON l.location_id = r.location_id
            WHERE r.change_run_id = ?""", [change_run_id],
    ).fetchone())
    if not row:
        return
    location_id, location_name, created_by, before, after, status, model, area, percent, features, output_root, shapefile, geojson_path = row
    keyword = "border" if int(location_id or 0) >= 1_000_000_000 else "scan"
    title = f"{location_name or 'Monitored place'}: {before} → {after}"
    payload = {
        "change_run_id": str(change_run_id), "status": status, "model": model,
        "changed_area_sq_m": area, "changed_area_percent": percent, "feature_count": features,
        "before_date": str(before), "after_date": str(after),
    }
    artifact = geojson_path or shapefile or output_root
    change_items.store_item(
        item_id=f"run:{change_run_id}", keyword=keyword, owner=created_by,
        location_id=location_id, location_name=location_name, title=title,
        summary=f"{round(float(area or 0)):,} m² changed ({round(float(percent or 0), 2)}%) · {features or 0} polygons",
        payload=payload, artifact_path=artifact,
    )


def ensure_canonical_locations(conn: Any) -> int:
    """Copy every monitored place that the canonical ``locations`` table lacks (the places added on the screen) into it.

    The chatbot, the alerts and the exports read ``locations``, and ``change_runs`` / ``alerts`` / ``mosaics`` have a foreign key to it, so a place
    that exists only in the Fortress tables could never be found by the chatbot and its scan results could never be stored. Idempotent; a place whose
    name already exists there (spelled differently) is left alone. Returns the number of places added.
    """
    rows = conn.execute(
        """SELECT f.location_id, f.location_name, f.location_key, f.active, f.timezone, f.source, a.center_lat, a.center_lon, a.radius_m
             FROM monitoring_locations f
             JOIN monitoring_location_aois a ON a.location_id = f.location_id
                  AND a.version = (SELECT MAX(version) FROM monitoring_location_aois x WHERE x.location_id = f.location_id)
            WHERE f.location_id < 1000000000 AND COALESCE(f.source, '') <> 'border'
              AND NOT EXISTS (SELECT 1 FROM locations l WHERE l.location_id = f.location_id)""").fetchall()
    if not rows:
        return 0
    from datetime import datetime, timezone

    taken = {re.sub(r"[^a-z0-9]", "", str(r[0] or "").lower()) for r in conn.execute("SELECT location_name FROM locations").fetchall()}
    added = 0
    now = datetime.now(timezone.utc).replace(tzinfo=None)
    for location_id, name, key, active, tz, source, lat, lon, radius in rows:
        norm = re.sub(r"[^a-z0-9]", "", str(name or "").lower())
        if not norm or norm in taken or lat is None or lon is None:
            continue
        values = [int(location_id), name, float(lat), float(lon), float(radius or 3000.0)]
        tail = [key, True if active is None else bool(active), tz, source or "ui", now, now]
        try:
            conn.execute("INSERT INTO locations (location_id, location_name, center_lat, center_lon, radius_m, geom, location_key, active, timezone, source, created_at, updated_at) "
                         "VALUES (?, ?, ?, ?, ?, ST_Point(?, ?), ?, ?, ?, ?, ?, ?)", values + [float(lon), float(lat)] + tail)
        except Exception:  # noqa: BLE001 - the spatial extension may not be loaded on this connection: the point is optional
            conn.execute("INSERT INTO locations (location_id, location_name, center_lat, center_lon, radius_m, location_key, active, timezone, source, created_at, updated_at) "
                         "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)", values + tail)
        taken.add(norm)
        added += 1
    if added:
        logger.info("Added %d screen-added place(s) to the canonical locations table", added)
    return added


def _safe_rollback(conn: Any) -> None:
    """Roll back after a failed statement; DuckDB may already have ended the transaction."""
    try:
        conn.rollback()
    except Exception:  # noqa: BLE001
        pass


def backfill_canonical_live_runs() -> dict[str, int]:
    """Store the products of every scan run in the database while its files still exist.

    ``backfill_canonical_cloud`` only repairs runs that already have a ``change_runs`` row; scan runs that never got
    one (and runs missing their change GeoJSON or cloud outlines) are repaired here. The sync is idempotent and
    reads the run's GeoJSON / cloud outlines from its output folder, so run it BEFORE that folder is removed.
    """
    from .database import get_shared_duckdb, locked_shared_duckdb

    path = master_db_path()
    with locked_shared_duckdb(path):
        conn = get_shared_duckdb(str(path), load_spatial=True, read_only=False).cursor()
        try:
            rows = conn.execute(
                """SELECT cr.change_run_id, cr.output_root
                     FROM monitoring_change_runs cr
                     LEFT JOIN change_runs r ON r.change_id = cr.change_run_id
                    WHERE cr.output_root LIKE '/%'
                      AND (r.change_id IS NULL OR r.change_geojson IS NULL
                           OR r.cloud_before_geojson IS NULL OR r.cloud_after_geojson IS NULL)
                    ORDER BY cr.started_at_utc NULLS LAST"""
            ).fetchall()
            candidates = [(str(run_id), root) for run_id, root in rows if Path(str(root)).is_dir()]
            result = {"considered": len(rows), "with_files": len(candidates), "no_files": len(rows) - len(candidates), "synced": 0, "errors": 0}
            for run_id, _root in candidates:
                try:
                    if _sync_canonical_change_run_cursor(conn, run_id):
                        result["synced"] += 1
                    conn.commit()           # one run per transaction: a failed statement aborts the transaction, so never batch
                except Exception:
                    result["errors"] += 1
                    logger.exception("Could not store scan run %s in the database", run_id)
                    _safe_rollback(conn)
            return result
        finally:
            conn.close()


def store_change_polygons(conn: Any, change_id: str, location_id: int, geojson: Any) -> int:
    """Write the changed polygons of one run to ``change_features`` when it has none yet. Returns how many were written.

    A scan keeps its polygons as GeoJSON in ``change_runs.change_geojson`` (and in the Fortress tables); the trend, the timeline, the chatbot and the
    exports read ``change_features``. Never replaces polygons a run already has.
    """
    if isinstance(geojson, str):
        try:
            geojson = json.loads(geojson)
        except ValueError:
            return 0
    features = geojson.get("features") if isinstance(geojson, dict) else None
    if conn.execute("SELECT 1 FROM change_features WHERE change_id = ? AND feature_type = 'change' LIMIT 1", [change_id]).fetchone():
        return 0
    if not features:
        # Some runs kept an empty GeoJSON but their polygons in the Fortress operations tables: copy those instead.
        if not _has_table(conn, "monitoring_change_features"):
            return 0
        before = conn.execute("SELECT COUNT(*) FROM change_features WHERE change_id = ?", [change_id]).fetchone()[0]
        conn.execute(
            """INSERT INTO change_features (feature_id, change_id, location_id, feature_index, feature_type, feature_class, area_sq_m,
                      geometry_wkt, properties_json, created_at)
               SELECT g.feature_id, g.change_run_id, ?, g.feature_index, 'change', COALESCE(g.feature_class, 'change'), g.area_sq_m,
                      g.geometry_wkt, g.properties_json, CURRENT_TIMESTAMP
                 FROM monitoring_change_features g
                WHERE g.change_run_id = ? AND g.geometry_wkt IS NOT NULL
                  AND NOT EXISTS (SELECT 1 FROM change_features f WHERE f.feature_id = g.feature_id)""", [location_id, change_id])
        return conn.execute("SELECT COUNT(*) FROM change_features WHERE change_id = ?", [change_id]).fetchone()[0] - before
    from shapely.geometry import shape

    batch: list[list[Any]] = []
    for index, feature in enumerate(features, start=1):
        if not isinstance(feature, dict) or not isinstance(feature.get("geometry"), dict):
            continue
        try:
            geometry = shape(feature["geometry"])
            if geometry.is_empty:
                continue
            wkt = shapely_wkt_dumps(geometry)
            centroid = geometry.centroid
        except Exception:  # noqa: BLE001
            continue
        props = feature.get("properties") if isinstance(feature.get("properties"), dict) else {}
        batch.append([f"{change_id}:feature:{index}", change_id, location_id, index, props.get("feature_class") or "change",
                      float(props.get("changed_area_sqm") or props.get("area_sq_m") or 0), float(centroid.y), float(centroid.x), wkt,
                      json.dumps(props, default=str, separators=(",", ":"))])
    if batch:
        # One bulk insert through an in-memory table: row-by-row inserts into an indexed table cost ~15 ms each (minutes for a whole database).
        import pandas as pd

        frame = pd.DataFrame(batch, columns=["feature_id", "change_id", "location_id", "feature_index", "feature_class", "area_sq_m",
                                              "centroid_lat", "centroid_lon", "geometry_wkt", "properties_json"])
        conn.register("_new_change_polygons", frame)
        try:
            conn.execute(
                """INSERT INTO change_features (feature_id, change_id, location_id, feature_index, feature_type, feature_class, area_sq_m,
                          centroid_lat, centroid_lon, geometry_wkt, properties_json, created_at)
                   SELECT feature_id, change_id, location_id, feature_index, 'change', feature_class, area_sq_m, centroid_lat, centroid_lon,
                          geometry_wkt, properties_json, CURRENT_TIMESTAMP FROM _new_change_polygons""")
        finally:
            conn.unregister("_new_change_polygons")
    return len(batch)


def shapely_wkt_dumps(geometry: Any) -> str:
    from shapely import wkt as shapely_wkt

    return shapely_wkt.dumps(geometry, rounding_precision=8)


def backfill_canonical_live_polygons(conn: Any) -> int:
    """Give every scan run that has change GeoJSON but no ``change_features`` its polygons (see ``store_change_polygons``). Idempotent."""
    rows = conn.execute(
        """SELECT r.change_id, r.location_id, r.change_geojson FROM change_runs r
            WHERE r.change_geojson IS NOT NULL AND r.status = 'completed' AND COALESCE(r.model_name, '') <> 'preingested'
              AND COALESCE(r.changed_area_sq_m, 0) > 0
              AND NOT EXISTS (SELECT 1 FROM change_features f WHERE f.change_id = r.change_id AND f.feature_type = 'change')"""
    ).fetchall()
    total = 0
    for change_id, location_id, geojson in rows:
        try:
            total += store_change_polygons(conn, str(change_id), int(location_id), geojson)
            conn.commit()
        except Exception:  # noqa: BLE001 - one bad run must not stop the others
            logger.exception("Could not store the polygons of run %s", change_id)
            _safe_rollback(conn)
    return total


def backfill_canonical_legacy(conn: Any) -> dict[str, int]:
    """Give every legacy result (``change_detection`` + ``feature_shapes``) its canonical run and polygons.

    Each legacy result is a ``core:<change_id>`` row in ``change_runs`` (with its polygons ``core:<shape_id>`` in ``change_features``). A few
    were never copied, so the trend analysis, the chatbot and the exports could not see them. Idempotent: only results without a ``core:`` run
    are written, and only the polygons of those new runs. Existing rows are never touched.
    """
    if not _has_table(conn, "change_detection") or not _has_table(conn, "feature_shapes"):
        return {"runs": 0, "refreshed": 0, "features": 0}
    before_runs = conn.execute("SELECT COUNT(*) FROM change_runs").fetchone()[0]
    before_feats = conn.execute("SELECT COUNT(*) FROM change_features").fetchone()[0]
    conn.execute(
        """INSERT INTO change_runs (change_id, location_id, before_date, after_date, before_mosaic_id, after_mosaic_id, status, model_name,
                                    changed_area_sq_m, feature_count, storage_pool, manifest_path, created_at)
           SELECT 'core:' || d.change_id, d.location_id, mb.acquisition_date, ma.acquisition_date, mb.mosaic_id, ma.mosaic_id, 'completed', 'historical',
                  COALESCE(sa.area, 0), COALESCE(sa.n, 0), 'historical', d.predict_file, COALESCE(d.created_at, CURRENT_TIMESTAMP)
             FROM change_detection d
             JOIN (SELECT location_id, mosaic_no, MIN(mosaic_id) AS mosaic_id, MIN(acquisition_date) AS acquisition_date FROM mosaics GROUP BY 1, 2) ma
               ON ma.location_id = d.location_id AND ma.mosaic_no = d.after_mosaic_no
             LEFT JOIN (SELECT location_id, mosaic_no, MIN(mosaic_id) AS mosaic_id, MIN(acquisition_date) AS acquisition_date FROM mosaics GROUP BY 1, 2) mb
               ON mb.location_id = d.location_id AND mb.mosaic_no = d.before_mosaic_no
             LEFT JOIN (SELECT change_id, SUM(area_sq_m) AS area, COUNT(*) AS n FROM feature_shapes WHERE source_type = 'change' GROUP BY 1) sa
               ON sa.change_id = d.change_id
            WHERE d.location_id IN (SELECT location_id FROM locations)
              AND NOT EXISTS (SELECT 1 FROM change_runs r WHERE r.change_id = 'core:' || d.change_id)"""
    )
    # A result whose legacy polygons were revised after its canonical copy was made (the 2026-10-12 annotation migration replaced them): rebuild its
    # canonical polygons and figures from the legacy ones, so the chatbot and the trend show the same numbers. Results with no legacy polygons are
    # never touched. The deletes are committed before the inserts: DuckDB refuses to re-insert a key deleted in the same transaction.
    agg = ("(SELECT change_id, SUM(area_sq_m) AS area, COUNT(*) AS n FROM feature_shapes "
           "WHERE source_type = 'change' AND geometry_wkt IS NOT NULL GROUP BY 1)")
    conn.execute(
        f"""CREATE OR REPLACE TEMP TABLE _stale_core AS
            SELECT 'core:' || d.change_id AS cid, d.change_id AS lid, sa.area AS area, sa.n AS n
              FROM change_detection d
              JOIN change_runs r ON r.change_id = 'core:' || d.change_id
              JOIN {agg} sa ON sa.change_id = d.change_id
             WHERE ABS(COALESCE(r.changed_area_sq_m, 0) - sa.area) > 1 AND COALESCE(r.storage_pool, '') = 'historical'""")
    refreshed = conn.execute("SELECT COUNT(*) FROM _stale_core").fetchone()[0]
    if refreshed:
        conn.execute("DELETE FROM change_features WHERE feature_type = 'change' AND change_id IN (SELECT cid FROM _stale_core)")
        conn.execute("UPDATE change_runs SET changed_area_sq_m = st.area, feature_count = st.n FROM _stale_core st WHERE change_runs.change_id = st.cid")
        conn.commit()
    # Polygons for the runs created above and the ones refreshed just now (a run that still has polygons keeps them).
    conn.execute(
        """INSERT INTO change_features (feature_id, change_id, location_id, feature_index, feature_type, feature_class, area_sq_m, geometry_wkt, created_at)
           SELECT 'core:' || s.shape_id, 'core:' || s.change_id, s.location_id, s.shape_id, 'change', s.feature_class, s.area_sq_m,
                  s.geometry_wkt, CURRENT_TIMESTAMP
             FROM feature_shapes s
             JOIN change_runs r ON r.change_id = 'core:' || s.change_id
            WHERE s.source_type = 'change' AND s.geometry_wkt IS NOT NULL AND r.feature_count > 0
              AND NOT EXISTS (SELECT 1 FROM change_features f WHERE f.change_id = r.change_id AND f.feature_type = 'change')
              AND NOT EXISTS (SELECT 1 FROM change_features f WHERE f.feature_id = 'core:' || s.shape_id)"""
    )
    conn.execute("DROP TABLE IF EXISTS _stale_core")
    return {"runs": conn.execute("SELECT COUNT(*) FROM change_runs").fetchone()[0] - before_runs,
            "refreshed": int(refreshed),
            "features": conn.execute("SELECT COUNT(*) FROM change_features").fetchone()[0] - before_feats}


def _has_table(conn: Any, name: str) -> bool:
    return conn.execute("SELECT 1 FROM information_schema.tables WHERE table_name = ?", [name]).fetchone() is not None


def repair_canonical_store(stop: Any = None) -> dict[str, Any]:
    """One start-up repair: bring every result into the canonical change store. Never raises.

    Every step takes the shared database lock only for itself (one run's polygons at a time), so the application keeps answering while it works.
    ``stop`` (a ``threading.Event``) is checked between steps, so a shutdown never has to cut it off inside the database.
    """
    from .database import get_shared_duckdb, locked_shared_duckdb

    path = master_db_path()

    def locked(work: Any) -> Any:
        with locked_shared_duckdb(path):
            conn = get_shared_duckdb(str(path), load_spatial=True, read_only=False).cursor()
            try:
                result = work(conn)
                conn.commit()
                return result
            except Exception:
                _safe_rollback(conn)
                raise
            finally:
                conn.close()

    report: dict[str, Any] = {}
    try:
        report.update(locked(backfill_canonical_legacy))
        pending = locked(lambda c: c.execute(
            """SELECT r.change_id, r.location_id FROM change_runs r
                WHERE r.change_geojson IS NOT NULL AND r.status = 'completed' AND COALESCE(r.model_name, '') <> 'preingested'
                  AND COALESCE(r.changed_area_sq_m, 0) > 0
                  AND NOT EXISTS (SELECT 1 FROM change_features f WHERE f.change_id = r.change_id AND f.feature_type = 'change')""").fetchall())
        stored = 0
        for change_id, location_id in pending:
            if stop is not None and stop.is_set():
                break
            try:
                stored += locked(lambda c, cid=str(change_id), lid=int(location_id): store_change_polygons(
                    c, cid, lid, (c.execute("SELECT change_geojson FROM change_runs WHERE change_id = ?", [cid]).fetchone() or [None])[0]))
            except Exception:  # noqa: BLE001 - one bad run must not stop the others
                logger.exception("Could not store the polygons of run %s", change_id)
        report["live_polygons"] = stored
        if report.get("runs") or report.get("refreshed") or report.get("features") or stored:
            logger.warning("Canonical change store repaired: %s", report)
        return report
    except Exception:  # noqa: BLE001 - a repair that fails must never stop the server from starting
        logger.exception("Could not repair the canonical change store")
        return {"error": True}


def backfill_canonical_cloud() -> dict[str, int]:
    """Backfill cloud JSON, paths, and polygons for all existing live runs."""
    from .database import get_shared_duckdb, locked_shared_duckdb

    path = master_db_path()
    with locked_shared_duckdb(path):
        conn = get_shared_duckdb(str(path), load_spatial=True, read_only=False).cursor()
        try:
            # Only runs with a persisted output root can have cloud products
            # to backfill. Older live rows without an output directory remain
            # valid metadata but cannot produce a cloud layer from thin air;
            # excluding them avoids repeatedly scanning thousands of empty
            # legacy rows and their child-feature index.
            ids = [str(row[0]) for row in conn.execute(
                """SELECT change_id FROM change_runs
                    WHERE storage_pool = 'live'
                      AND output_root LIKE '/%'
                      AND (cloud_before_geojson IS NULL OR cloud_after_geojson IS NULL)
                    ORDER BY created_at NULLS LAST"""
            ).fetchall()]
            updated = 0
            with_cloud = 0
            errors = 0
            for index, change_id in enumerate(ids, start=1):
                try:
                    if _sync_canonical_change_run_cursor(conn, change_id):
                        updated += 1
                        if conn.execute(
                            "SELECT cloud_before_geojson FROM change_runs WHERE change_id = ?",
                            [change_id],
                        ).fetchone()[0] is not None:
                            with_cloud += 1
                except Exception:
                    # One malformed legacy run must not discard the cloud
                    # products already repaired for every other run.
                    errors += 1
                    logger.exception("Could not backfill canonical cloud for %s", change_id)
                    _safe_rollback(conn)
                # Bound the DuckDB transaction so the feature index and JSON
                # payloads do not accumulate gigabytes of undo state.
                if index % 25 == 0:
                    conn.commit()
            conn.commit()
            return {"runs": len(ids), "updated": updated, "with_cloud": with_cloud, "errors": errors}
        finally:
            conn.close()
