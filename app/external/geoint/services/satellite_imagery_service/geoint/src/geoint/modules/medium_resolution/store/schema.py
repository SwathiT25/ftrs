"""Fortress operations database and short-lived write transactions.

Fortress deliberately does not add operational writers to the existing
``geoint_master.duckdb`` file. DuckDB allows one compatible writer per file;
the shared master connection plus an inter-process lock gives the scheduler
and API a bounded, auditable write path.
"""

from __future__ import annotations

import contextlib
import os
import threading
import time
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Iterator, TypeVar

import duckdb

from geoint.platform.database import get_shared_duckdb, locked_shared_duckdb
from geoint.platform.master_db import master_db_path, seed_scan_defaults  # noqa: F401  (re-exported)

T = TypeVar("T")
_SCHEMA_READY: set[Path] = set()


def ops_db_path() -> Path:
    return Path(os.environ.get("FORTRESS_OPS_DB_PATH", str(master_db_path()))).expanduser()


def _now() -> datetime:
    return datetime.now(timezone.utc).replace(tzinfo=None)


def utc_now() -> str:
    return _now().isoformat(timespec="seconds")


def new_id() -> str:
    return str(uuid.uuid4())


FORTRESS_DDL = """
CREATE TABLE IF NOT EXISTS monitoring_scan_config (
    config_id VARCHAR PRIMARY KEY,
    name VARCHAR NOT NULL,
    enabled BOOLEAN NOT NULL DEFAULT TRUE,
    frequency VARCHAR NOT NULL DEFAULT 'daily',
    local_time VARCHAR NOT NULL DEFAULT '10:00',
    timezone VARCHAR NOT NULL DEFAULT 'Asia/Kolkata',
    location_scope VARCHAR NOT NULL DEFAULT 'all_enabled',
    acquisition_policy VARCHAR NOT NULL DEFAULT 'latest_available',
    ingestion_mode VARCHAR NOT NULL DEFAULT 'auto',
    lookback_days INTEGER NOT NULL DEFAULT 0,
    max_scene_cloud_percent DOUBLE NOT NULL DEFAULT 30,
    min_tile_coverage_percent DOUBLE NOT NULL DEFAULT 50,
    planet_zoom_level INTEGER NOT NULL DEFAULT 15,
    change_model VARCHAR NOT NULL DEFAULT 'mccanet',
    change_threshold DOUBLE NOT NULL DEFAULT 0.5,
    max_cloud_percent DOUBLE NOT NULL DEFAULT 60,
    min_valid_pixel_percent DOUBLE NOT NULL DEFAULT 50,
    alert_enabled BOOLEAN NOT NULL DEFAULT TRUE,
    min_changed_area_percent DOUBLE NOT NULL DEFAULT 0,
    min_changed_area_sq_m DOUBLE NOT NULL DEFAULT 500,
    min_feature_count INTEGER NOT NULL DEFAULT 0,
    dry_run BOOLEAN NOT NULL DEFAULT FALSE,
    recipient_emails VARCHAR NOT NULL DEFAULT '',
    created_at TIMESTAMP NOT NULL,
    updated_at TIMESTAMP NOT NULL,
    updated_by VARCHAR
);

CREATE TABLE IF NOT EXISTS monitoring_scheduler_state (
    state_id INTEGER PRIMARY KEY,
    paused BOOLEAN NOT NULL DEFAULT FALSE,
    worker_id VARCHAR,
    lease_until_utc TIMESTAMP,
    last_heartbeat_utc TIMESTAMP,
    updated_at TIMESTAMP NOT NULL
);

CREATE TABLE IF NOT EXISTS monitoring_locations (
    location_id INTEGER PRIMARY KEY,
    location_key VARCHAR NOT NULL UNIQUE,
    location_name VARCHAR NOT NULL,
    active BOOLEAN NOT NULL DEFAULT TRUE,
    timezone VARCHAR,
    source VARCHAR,
    created_at TIMESTAMP NOT NULL,
    updated_at TIMESTAMP NOT NULL
);

ALTER TABLE monitoring_locations ADD COLUMN IF NOT EXISTS created_by VARCHAR;
ALTER TABLE monitoring_locations ADD COLUMN IF NOT EXISTS updated_by VARCHAR;
ALTER TABLE monitoring_scan_config ADD COLUMN IF NOT EXISTS weekdays VARCHAR DEFAULT '0,1,2,3,4,5,6';
ALTER TABLE monitoring_scan_config ADD COLUMN IF NOT EXISTS monthday INTEGER DEFAULT 1;

CREATE TABLE IF NOT EXISTS monitoring_location_aois (
    aoi_id VARCHAR PRIMARY KEY,
    location_id INTEGER NOT NULL,
    version INTEGER NOT NULL,
    center_lat DOUBLE NOT NULL,
    center_lon DOUBLE NOT NULL,
    radius_m DOUBLE,
    geometry_type VARCHAR NOT NULL,
    circle_geojson VARCHAR NOT NULL,
    square_geojson VARCHAR NOT NULL,
    aoi_geojson VARCHAR NOT NULL,
    square_mode VARCHAR NOT NULL DEFAULT 'bounding',
    source VARCHAR NOT NULL,
    effective_from_utc TIMESTAMP NOT NULL,
    effective_to_utc TIMESTAMP,
    active BOOLEAN NOT NULL DEFAULT TRUE,
    created_at TIMESTAMP NOT NULL,
    UNIQUE(location_id, version)
);

ALTER TABLE monitoring_location_aois ADD COLUMN IF NOT EXISTS created_by VARCHAR;

CREATE TABLE IF NOT EXISTS monitoring_uploads (
    upload_id VARCHAR PRIMARY KEY,
    owner VARCHAR,
    location_id INTEGER NOT NULL,
    imagery_run_id VARCHAR NOT NULL,
    mosaic_id BIGINT,
    acquisition_date DATE NOT NULL,
    filename VARCHAR NOT NULL,
    size_bytes BIGINT NOT NULL DEFAULT 0,
    georef_source VARCHAR,
    crs VARCHAR,
    gsd_m DOUBLE,
    zoom_level INTEGER,
    west DOUBLE,
    south DOUBLE,
    east DOUBLE,
    north DOUBLE,
    mosaic_path VARCHAR NOT NULL,
    original_path VARCHAR,
    created_at TIMESTAMP NOT NULL
);
CREATE TABLE IF NOT EXISTS monitoring_analyses (
    analysis_id VARCHAR PRIMARY KEY,
    owner VARCHAR,
    kind VARCHAR NOT NULL,
    label VARCHAR,
    status VARCHAR NOT NULL,
    model VARCHAR,
    threshold DOUBLE,
    file_id VARCHAR,
    stats_json VARCHAR,
    error_message VARCHAR,
    created_at TIMESTAMP NOT NULL,
    expires_at TIMESTAMP
);
CREATE TABLE IF NOT EXISTS monitoring_imports (
    import_id VARCHAR PRIMARY KEY,
    filename VARCHAR NOT NULL,
    payload_json VARCHAR NOT NULL,
    created_at TIMESTAMP NOT NULL,
    committed_at TIMESTAMP,
    created_by VARCHAR
);

CREATE TABLE IF NOT EXISTS monitoring_scan_runs (
    run_id VARCHAR PRIMARY KEY,
    config_id VARCHAR NOT NULL,
    logical_local_date DATE NOT NULL,
    compare_two_dates BOOLEAN NOT NULL DEFAULT FALSE,
    requested_before_date DATE,
    requested_after_date DATE,
    email_alerts BOOLEAN DEFAULT TRUE,
    scheduled_for_utc TIMESTAMP,
    started_at_utc TIMESTAMP,
    finished_at_utc TIMESTAMP,
    next_retry_at_utc TIMESTAMP,
    status VARCHAR NOT NULL,
    stage VARCHAR NOT NULL DEFAULT 'queued',
    progress_percent DOUBLE NOT NULL DEFAULT 0,
    current_item_id VARCHAR,
    current_location_name VARCHAR,
    current_message VARCHAR,
    worker_id VARCHAR,
    lease_until_utc TIMESTAMP,
    total_locations INTEGER DEFAULT 0,
    succeeded_locations INTEGER DEFAULT 0,
    failed_locations INTEGER DEFAULT 0,
    skipped_locations INTEGER DEFAULT 0,
    baseline_missing_locations INTEGER DEFAULT 0,
    alert_count INTEGER DEFAULT 0,
    error_summary VARCHAR,
    UNIQUE(config_id, logical_local_date)
);

CREATE TABLE IF NOT EXISTS monitoring_scan_items (
    item_id VARCHAR PRIMARY KEY,
    run_id VARCHAR NOT NULL,
    location_id INTEGER NOT NULL,
    aoi_id VARCHAR,
    status VARCHAR NOT NULL,
    stage VARCHAR NOT NULL DEFAULT 'queued',
    progress_percent DOUBLE NOT NULL DEFAULT 0,
    message VARCHAR,
    imagery_run_id VARCHAR,
    change_run_id VARCHAR,
    error_code VARCHAR,
    error_message VARCHAR,
    attempt_count INTEGER NOT NULL DEFAULT 0,
    started_at_utc TIMESTAMP,
    finished_at_utc TIMESTAMP,
    UNIQUE(run_id, location_id)
);

CREATE TABLE IF NOT EXISTS monitoring_imagery_runs (
    imagery_run_id VARCHAR PRIMARY KEY,
    scan_item_id VARCHAR,
    location_id INTEGER NOT NULL,
    aoi_id VARCHAR NOT NULL,
    provider VARCHAR NOT NULL DEFAULT 'planet',
    requested_date DATE NOT NULL,
    acquisition_date DATE,
    acquired_at_utc TIMESTAMP,
    status VARCHAR NOT NULL,
    zoom_level INTEGER NOT NULL,
    selected_scene_ids VARCHAR,
    tile_count INTEGER DEFAULT 0,
    completed_tile_count INTEGER DEFAULT 0,
    failed_tile_count INTEGER DEFAULT 0,
    cloud_percent DOUBLE,
    coverage_percent DOUBLE,
    mosaic_id BIGINT,                 -- 64-bit: live mosaic ids are signed 64-bit hashes (older databases were altered to this after creation)
    artifact_root VARCHAR NOT NULL,
    manifest_path VARCHAR NOT NULL,
    error_code VARCHAR,
    error_message VARCHAR,
    created_at TIMESTAMP NOT NULL,
    completed_at TIMESTAMP
);

CREATE TABLE IF NOT EXISTS monitoring_imagery_tiles (
    imagery_tile_id VARCHAR PRIMARY KEY,
    imagery_run_id VARCHAR NOT NULL,
    z INTEGER NOT NULL,
    x INTEGER NOT NULL,
    y INTEGER NOT NULL,
    scene_id VARCHAR,
    acquired_at_utc TIMESTAMP,
    cloud_percent DOUBLE,
    coverage_percent DOUBLE,
    status VARCHAR NOT NULL,
    file_path VARCHAR,
    sha256 VARCHAR,
    http_status INTEGER,
    error_message VARCHAR,
    UNIQUE(imagery_run_id, z, x, y)
);

CREATE TABLE IF NOT EXISTS monitoring_change_runs (
    change_run_id VARCHAR PRIMARY KEY,
    scan_item_id VARCHAR,
    location_id INTEGER NOT NULL,
    aoi_id VARCHAR NOT NULL,
    before_imagery_run_id VARCHAR,
    after_imagery_run_id VARCHAR NOT NULL,
    before_date DATE,
    after_date DATE NOT NULL,
    status VARCHAR NOT NULL,
    model VARCHAR NOT NULL,
    threshold DOUBLE,
    total_area_sq_m DOUBLE,
    valid_area_sq_m DOUBLE,
    changed_area_sq_m DOUBLE,
    changed_area_percent DOUBLE,
    changed_feature_count INTEGER,
    cloud_before_percent DOUBLE,
    cloud_after_percent DOUBLE,
    cloud_union_percent DOUBLE,
    output_root VARCHAR,
    manifest_path VARCHAR,
    geojson_path VARCHAR,
    shapefile_manifest_path VARCHAR,
    error_code VARCHAR,
    error_message VARCHAR,
    started_at_utc TIMESTAMP,
    finished_at_utc TIMESTAMP,
    UNIQUE(location_id, before_imagery_run_id, after_imagery_run_id, model, threshold)
);

CREATE TABLE IF NOT EXISTS monitoring_change_features (
    feature_id VARCHAR PRIMARY KEY,
    change_run_id VARCHAR NOT NULL,
    feature_index INTEGER NOT NULL,
    feature_class VARCHAR,
    area_sq_m DOUBLE,
    geometry_wkt VARCHAR,
    properties_json VARCHAR
);

CREATE TABLE IF NOT EXISTS monitoring_alerts (
    alert_id VARCHAR PRIMARY KEY,
    change_run_id VARCHAR NOT NULL,
    location_id INTEGER NOT NULL,
    severity VARCHAR NOT NULL,
    rule_version VARCHAR NOT NULL,
    deep_link VARCHAR NOT NULL,
    email_to VARCHAR,
    email_sent BOOLEAN NOT NULL DEFAULT FALSE,
    email_error VARCHAR,
    is_read BOOLEAN NOT NULL DEFAULT FALSE,
    created_at TIMESTAMP NOT NULL,
    UNIQUE(change_run_id, rule_version)
);

-- Aircraft detection (engine results, customer-neutral). Per-place switch, one run per place and picture, one row per detected aircraft, and the tunable settings.
CREATE TABLE IF NOT EXISTS monitoring_flight_places (
    location_id INTEGER PRIMARY KEY,
    enabled BOOLEAN NOT NULL DEFAULT TRUE,
    updated_by VARCHAR,
    updated_at TIMESTAMP NOT NULL
);

CREATE TABLE IF NOT EXISTS monitoring_flight_settings (
    setting_key VARCHAR PRIMARY KEY,
    setting_value VARCHAR NOT NULL
);

CREATE TABLE IF NOT EXISTS monitoring_flight_runs (
    flight_run_id VARCHAR PRIMARY KEY,
    location_id INTEGER NOT NULL,
    picture_date DATE NOT NULL,
    imagery_run_id VARCHAR,
    picture_path VARCHAR,
    source VARCHAR NOT NULL,
    scan_item_id VARCHAR,
    status VARCHAR NOT NULL,
    model VARCHAR,
    model_version VARCHAR,
    min_confidence DOUBLE,
    detected_count INTEGER NOT NULL DEFAULT 0,
    visible_percent DOUBLE,
    picture_width INTEGER,
    picture_height INTEGER,
    gaps_json VARCHAR,
    error_message VARCHAR,
    requested_by VARCHAR,
    created_at TIMESTAMP NOT NULL,
    finished_at TIMESTAMP
);

CREATE TABLE IF NOT EXISTS monitoring_flight_detections (
    detection_id VARCHAR PRIMARY KEY,
    flight_run_id VARCHAR NOT NULL,
    location_id INTEGER NOT NULL,
    picture_date DATE NOT NULL,
    label VARCHAR NOT NULL,
    confidence DOUBLE NOT NULL,
    lon DOUBLE,
    lat DOUBLE,
    box_json VARCHAR,
    polygon_json VARCHAR,
    in_cloud BOOLEAN NOT NULL DEFAULT FALSE,
    review VARCHAR NOT NULL DEFAULT '',
    reviewed_by VARCHAR,
    reviewed_at TIMESTAMP
);

-- Night light keeps its own database (see modules/nightlight/infrastructure/db.py). Only the per-person alert e-mail below is shared between workspaces.
-- Personal alert e-mail: a signed-in person gives their own address, confirms it with a code, and chooses which workspace's alerts they get (satellite imagery, night light).
CREATE TABLE IF NOT EXISTS monitoring_alert_subscribers (
    user_key VARCHAR PRIMARY KEY,
    email VARCHAR NOT NULL,
    verified BOOLEAN NOT NULL DEFAULT FALSE,
    code_hash VARCHAR,
    code_expires TIMESTAMP,
    attempts INTEGER NOT NULL DEFAULT 0,
    imagery BOOLEAN NOT NULL DEFAULT TRUE,
    nightlight BOOLEAN NOT NULL DEFAULT TRUE,
    unrestricted BOOLEAN NOT NULL DEFAULT TRUE,
    updated_at TIMESTAMP NOT NULL
);

CREATE TABLE IF NOT EXISTS monitoring_audit_log (
    audit_id VARCHAR PRIMARY KEY,
    action VARCHAR NOT NULL,
    actor VARCHAR,
    entity_type VARCHAR,
    entity_id VARCHAR,
    details_json VARCHAR,
    created_at TIMESTAMP NOT NULL
);

CREATE TABLE IF NOT EXISTS monitoring_catalog_sync_jobs (
    job_id VARCHAR PRIMARY KEY,
    status VARCHAR NOT NULL,
    stage VARCHAR NOT NULL DEFAULT 'queued',
    progress_percent DOUBLE NOT NULL DEFAULT 0,
    selected_location_count INTEGER,
    locations_count INTEGER NOT NULL DEFAULT 0,
    imagery_count INTEGER NOT NULL DEFAULT 0,
    changes_count INTEGER NOT NULL DEFAULT 0,
    features_count INTEGER NOT NULL DEFAULT 0,
    message VARCHAR,
    error_message VARCHAR,
    created_at TIMESTAMP NOT NULL,
    started_at TIMESTAMP,
    finished_at TIMESTAMP
);

CREATE TABLE IF NOT EXISTS monitoring_ingest_config (
    config_id VARCHAR PRIMARY KEY,
    enabled BOOLEAN NOT NULL DEFAULT FALSE,
    local_time VARCHAR NOT NULL DEFAULT '00:00',
    updated_at TIMESTAMP NOT NULL,
    updated_by VARCHAR
);

-- Cooperative per-run pause/cancel requests. Workers check this between places and at download/inference checkpoints.
-- One row each time a scan item enters a new stage: the time spent in a stage is the gap to the next row (or to the item's end).
CREATE TABLE IF NOT EXISTS monitoring_scan_stage_log (
    item_id VARCHAR NOT NULL,
    run_id VARCHAR NOT NULL,
    seq INTEGER NOT NULL,
    stage VARCHAR NOT NULL,
    message VARCHAR,
    entered_at_utc TIMESTAMP NOT NULL,
    PRIMARY KEY (item_id, seq)
);

CREATE TABLE IF NOT EXISTS monitoring_scan_control (
    run_id VARCHAR PRIMARY KEY,
    action VARCHAR NOT NULL,
    requested_at_utc TIMESTAMP NOT NULL,
    requested_by VARCHAR
);

-- The end-of-day report of places that never got imagery for a scan day. One row per run, written once (alert and e-mail).
CREATE TABLE IF NOT EXISTS monitoring_missing_reports (
    run_id VARCHAR PRIMARY KEY,
    logical_local_date DATE NOT NULL,
    created_at_utc TIMESTAMP NOT NULL,
    missing_count INTEGER NOT NULL DEFAULT 0,
    regions_json VARCHAR,
    alert_id INTEGER,
    email_sent BOOLEAN DEFAULT FALSE,
    email_detail VARCHAR
);

CREATE TABLE IF NOT EXISTS monitoring_ingest_checks (
    check_id VARCHAR PRIMARY KEY,
    checked_date DATE NOT NULL,
    trigger VARCHAR NOT NULL,
    status VARCHAR NOT NULL,
    started_at_utc TIMESTAMP,
    finished_at_utc TIMESTAMP,
    total_places INTEGER DEFAULT 0,
    missing_places INTEGER DEFAULT 0,
    ingested_places INTEGER DEFAULT 0,
    unavailable_places INTEGER DEFAULT 0,
    failed_places INTEGER DEFAULT 0,
    message VARCHAR,
    started_by VARCHAR
);
-- The cloud outlines of a border-corridor result (it has no copy in the shared master tables): kept here so the review can draw them after the
-- temporary output folder is gone.
ALTER TABLE monitoring_change_runs ADD COLUMN IF NOT EXISTS cloud_scenario VARCHAR;
ALTER TABLE monitoring_change_runs ADD COLUMN IF NOT EXISTS cloud_quality VARCHAR;
ALTER TABLE monitoring_change_runs ADD COLUMN IF NOT EXISTS cloud_before_geojson VARCHAR;
ALTER TABLE monitoring_change_runs ADD COLUMN IF NOT EXISTS cloud_after_geojson VARCHAR;
-- Snow (the second preprocess model, next to cloud): how much of each picture is snow and its outlines, kept the same way.
ALTER TABLE monitoring_change_runs ADD COLUMN IF NOT EXISTS snow_before_percent DOUBLE;
ALTER TABLE monitoring_change_runs ADD COLUMN IF NOT EXISTS snow_after_percent DOUBLE;
ALTER TABLE monitoring_change_runs ADD COLUMN IF NOT EXISTS snow_before_geojson VARCHAR;
ALTER TABLE monitoring_change_runs ADD COLUMN IF NOT EXISTS snow_after_geojson VARCHAR;
ALTER TABLE monitoring_ingest_checks ADD COLUMN IF NOT EXISTS scope VARCHAR;
ALTER TABLE monitoring_ingest_checks ADD COLUMN IF NOT EXISTS progress_percent INTEGER DEFAULT 0;
ALTER TABLE monitoring_ingest_checks ADD COLUMN IF NOT EXISTS stage VARCHAR;

CREATE TABLE IF NOT EXISTS monitoring_ingest_items (
    check_id VARCHAR NOT NULL,
    location_id INTEGER NOT NULL,
    location_name VARCHAR,
    status VARCHAR NOT NULL,
    message VARCHAR,
    PRIMARY KEY (check_id, location_id)
);

-- Corrected change results submitted from the review viewer. One row per submission (a "golden sample"), one row per polygon.
-- Everything needed to replay it later (e.g. for reinforcement learning or fine-tuning) is stored: who, what they were shown, what the model
-- drew, what they changed and the result.
CREATE TABLE IF NOT EXISTS monitoring_review_samples (
    sample_id VARCHAR PRIMARY KEY,
    idempotency_key VARCHAR,
    created_at TIMESTAMP NOT NULL,
    updated_at TIMESTAMP,
    user_id VARCHAR,
    username VARCHAR,
    source_kind VARCHAR,
    change_run_id VARCHAR,
    file_id VARCHAR,
    location_id INTEGER,
    location_name VARCHAR,
    before_date DATE,
    after_date DATE,
    model VARCHAR,
    threshold DOUBLE,
    before_mosaic_id VARCHAR,
    after_mosaic_id VARCHAR,
    decision VARCHAR NOT NULL,
    n_model INTEGER DEFAULT 0,
    n_kept INTEGER DEFAULT 0,
    n_edited INTEGER DEFAULT 0,
    n_deleted INTEGER DEFAULT 0,
    n_added INTEGER DEFAULT 0,
    model_area_sq_m DOUBLE,
    final_area_sq_m DOUBLE,
    iou_model_vs_final DOUBLE,
    note VARCHAR,
    ops_json VARCHAR,
    client_json VARCHAR,
    original_geojson VARCHAR,
    final_geojson VARCHAR,
    review_status VARCHAR DEFAULT 'submitted',
    reviewed_by VARCHAR,
    reviewed_at TIMESTAMP
);
CREATE UNIQUE INDEX IF NOT EXISTS idx_review_samples_key ON monitoring_review_samples(idempotency_key);
-- Change and cloud outlines share one review: which of the two a sample corrects, and for cloud which picture (before / after).
ALTER TABLE monitoring_review_samples ADD COLUMN IF NOT EXISTS kind VARCHAR DEFAULT 'change';
ALTER TABLE monitoring_review_samples ADD COLUMN IF NOT EXISTS side VARCHAR;
ALTER TABLE monitoring_review_samples ADD COLUMN IF NOT EXISTS updated_at TIMESTAMP;

CREATE TABLE IF NOT EXISTS monitoring_review_sample_features (
    sample_id VARCHAR NOT NULL,
    feature_id VARCHAR NOT NULL,
    origin VARCHAR NOT NULL,
    status VARCHAR NOT NULL,
    label VARCHAR,
    color VARCHAR,
    area_sq_m DOUBLE,
    geometry_geojson VARCHAR,
    original_geometry_geojson VARCHAR,
    properties_json VARCHAR,
    PRIMARY KEY (sample_id, feature_id)
);
-- Admin review flags are additive workflow metadata. Sample and source-result rows remain immutable.
CREATE TABLE IF NOT EXISTS monitoring_review_flags (
    flag_id VARCHAR PRIMARY KEY,
    sample_id VARCHAR NOT NULL,
    feature_id VARCHAR NOT NULL,
    reason VARCHAR NOT NULL,
    comment VARCHAR NOT NULL DEFAULT '',
    status VARCHAR NOT NULL DEFAULT 'flagged',
    flagged_by VARCHAR NOT NULL,
    flagged_at TIMESTAMP NOT NULL,
    updated_by VARCHAR,
    updated_at TIMESTAMP NOT NULL,
    UNIQUE(sample_id, feature_id)
);
-- Exclusive editing leases for feedback and validation tasks. Stale rows are
-- reclaimed after the review module's inactivity TTL.
CREATE TABLE IF NOT EXISTS monitoring_review_edit_locks (
    lock_key VARCHAR PRIMARY KEY,
    lock_token VARCHAR NOT NULL,
    owner_key VARCHAR NOT NULL,
    owner_name VARCHAR NOT NULL,
    acquired_at TIMESTAMP NOT NULL,
    heartbeat_at TIMESTAMP NOT NULL
);
-- Additive feedback metadata only. Original change and imagery tables are not
-- altered, with labels living alongside each separately stored correction polygon.
ALTER TABLE monitoring_review_sample_features ADD COLUMN IF NOT EXISTS label VARCHAR;
ALTER TABLE monitoring_review_sample_features ADD COLUMN IF NOT EXISTS color VARCHAR;

-- Approved human corrections are kept as a distinct product in this same
-- operations database. The original model/change tables are never updated.
CREATE TABLE IF NOT EXISTS monitoring_corrections (
    correction_id VARCHAR PRIMARY KEY,
    sample_id VARCHAR NOT NULL UNIQUE,
    change_run_id VARCHAR,
    file_id VARCHAR,
    location_id INTEGER,
    location_name VARCHAR,
    before_date DATE,
    after_date DATE,
    decision VARCHAR NOT NULL,
    feature_count INTEGER NOT NULL DEFAULT 0,
    area_sq_m DOUBLE,
    geojson VARCHAR NOT NULL,
    status VARCHAR NOT NULL,
    reviewed_by VARCHAR,
    reviewed_at TIMESTAMP,
    source_created_at TIMESTAMP
);
CREATE INDEX IF NOT EXISTS idx_monitoring_corrections_run ON monitoring_corrections(change_run_id);
CREATE INDEX IF NOT EXISTS idx_monitoring_corrections_file ON monitoring_corrections(file_id);
CREATE TABLE IF NOT EXISTS monitoring_correction_meta (
    key VARCHAR PRIMARY KEY,
    value VARCHAR NOT NULL
);

-- Versioned, admin-approved review products. A result is attached to its
-- original change run (and to the submitted sample that produced it), with its kind
-- and side distinguish change geometry from before/after cloud geometry.
-- Source/model tables stay immutable and each approved revision remains
-- available for audit.
CREATE TABLE IF NOT EXISTS monitoring_approved_results (
    approved_result_id VARCHAR PRIMARY KEY,
    sample_id VARCHAR NOT NULL UNIQUE REFERENCES monitoring_review_samples(sample_id),
    change_run_id VARCHAR REFERENCES monitoring_change_runs(change_run_id),
    file_id VARCHAR,
    location_id INTEGER,
    location_name VARCHAR,
    before_date DATE,
    after_date DATE,
    kind VARCHAR NOT NULL,
    side VARCHAR,
    decision VARCHAR NOT NULL,
    feature_count INTEGER NOT NULL DEFAULT 0,
    area_sq_m DOUBLE,
    geojson VARCHAR NOT NULL,
    status VARCHAR NOT NULL DEFAULT 'approved',
    approved_by VARCHAR,
    approved_at TIMESTAMP,
    source_created_at TIMESTAMP
);
CREATE INDEX IF NOT EXISTS idx_monitoring_approved_results_run
    ON monitoring_approved_results(change_run_id, kind, side);
CREATE INDEX IF NOT EXISTS idx_monitoring_approved_results_file
    ON monitoring_approved_results(file_id, kind, side);
CREATE TABLE IF NOT EXISTS monitoring_approved_result_features (
    -- DuckDB blocks parent status updates while a child FK exists. Keep this
    -- key indexed by the parent ID and manage both rows in one write txn.
    approved_result_id VARCHAR NOT NULL,
    feature_id VARCHAR NOT NULL,
    origin VARCHAR,
    status VARCHAR,
    label VARCHAR,
    color VARCHAR,
    area_sq_m DOUBLE,
    geometry_geojson VARCHAR NOT NULL,
    original_geometry_geojson VARCHAR,
    properties_json VARCHAR,
    PRIMARY KEY (approved_result_id, feature_id)
);

-- The assistant chat, one private history per signed-in user. A reply is saved while it is being made (status running, a live progress line
-- and the draft so far), so closing or minimising the panel never loses it and the answer is waiting when the user comes back.
-- No index holds a column that is updated later (DuckDB cannot update an indexed column reliably).
CREATE TABLE IF NOT EXISTS assistant_conversations (
    conversation_id VARCHAR PRIMARY KEY,
    owner VARCHAR NOT NULL,
    title VARCHAR,
    created_at TIMESTAMP NOT NULL,
    updated_at TIMESTAMP NOT NULL,
    deleted_at TIMESTAMP
);
CREATE INDEX IF NOT EXISTS idx_assistant_conversations_owner ON assistant_conversations(owner);

CREATE TABLE IF NOT EXISTS assistant_messages (
    message_id VARCHAR PRIMARY KEY,
    conversation_id VARCHAR NOT NULL,
    seq INTEGER NOT NULL,
    role VARCHAR NOT NULL,
    mode VARCHAR,
    text VARCHAR,
    context VARCHAR,
    status VARCHAR NOT NULL DEFAULT 'done',
    progress VARCHAR,
    draft VARCHAR,
    response_json VARCHAR,
    error VARCHAR,
    change_run_id VARCHAR,
    created_at TIMESTAMP NOT NULL,
    updated_at TIMESTAMP NOT NULL,
    UNIQUE(conversation_id, seq)
);
CREATE INDEX IF NOT EXISTS idx_assistant_messages_conversation ON assistant_messages(conversation_id);

-- One keyword-tagged store for change results and the fixes made to them.
-- ``keyword`` says what the item is (processing, region, scan, border, scn,
-- fix ...), not which table it lives in, so results, downloads and corrections
-- share one history. ``owner`` is the person who added it and ``parent_item_id``
-- links a fix back to the result it corrects.
CREATE TABLE IF NOT EXISTS monitoring_change_items (
    item_id VARCHAR PRIMARY KEY,
    keyword VARCHAR NOT NULL,
    owner VARCHAR,
    location_id INTEGER,
    location_name VARCHAR,
    title VARCHAR,
    summary VARCHAR,
    payload_json VARCHAR,
    geojson VARCHAR,
    artifact_path VARCHAR,
    parent_item_id VARCHAR,
    created_at TIMESTAMP NOT NULL,
    updated_at TIMESTAMP NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_monitoring_change_items_keyword ON monitoring_change_items(keyword, created_at);
CREATE INDEX IF NOT EXISTS idx_monitoring_change_items_owner ON monitoring_change_items(owner, created_at);
CREATE INDEX IF NOT EXISTS idx_monitoring_change_items_location ON monitoring_change_items(location_id, created_at);

-- Download limiter: one daily counter per person and one for everybody. A
-- missing row means the default (100/day), which makes the limiter active from
-- the first download without a seed migration.
CREATE TABLE IF NOT EXISTS monitoring_download_quota_config (
    scope_key VARCHAR PRIMARY KEY,
    daily_limit INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS monitoring_download_usage (
    usage_date DATE NOT NULL,
    scope_key VARCHAR NOT NULL,
    download_count INTEGER NOT NULL DEFAULT 0,
    PRIMARY KEY (usage_date, scope_key)
);
"""

SYNC_JOB_TABLE_DDL = """
CREATE TABLE IF NOT EXISTS monitoring_catalog_sync_jobs (
    job_id VARCHAR PRIMARY KEY,
    status VARCHAR NOT NULL,
    stage VARCHAR NOT NULL DEFAULT 'queued',
    progress_percent DOUBLE NOT NULL DEFAULT 0,
    selected_location_count INTEGER,
    locations_count INTEGER NOT NULL DEFAULT 0,
    imagery_count INTEGER NOT NULL DEFAULT 0,
    changes_count INTEGER NOT NULL DEFAULT 0,
    features_count INTEGER NOT NULL DEFAULT 0,
    message VARCHAR,
    error_message VARCHAR,
    created_at TIMESTAMP NOT NULL,
    started_at TIMESTAMP,
    finished_at TIMESTAMP
)
"""


# DuckDB cannot reliably update a column that is part of an index: it fails with "Failed to delete all rows from index" and then invalidates
# the whole database until the backend restarts. The review tables are updated in place when a sample is approved, reopened or rejected, so
# their secondary indexes must not contain the columns that change (status and the review / approval time).
_REVIEW_INDEXES = {
    "idx_monitoring_corrections_run": ("monitoring_corrections", "change_run_id"),
    "idx_monitoring_corrections_file": ("monitoring_corrections", "file_id"),
    "idx_monitoring_approved_results_run": ("monitoring_approved_results", "change_run_id, kind, side"),
    "idx_monitoring_approved_results_file": ("monitoring_approved_results", "file_id, kind, side"),
}


def _slim_review_indexes(conn: Any) -> None:
    """Rebuild the review indexes of an older database without the columns that are updated (see above)."""
    for name, (table, columns) in _REVIEW_INDEXES.items():
        row = conn.execute("SELECT sql FROM duckdb_indexes() WHERE index_name = ?", [name]).fetchone()
        if row and ("status" in str(row[0]) or "_at" in str(row[0])):
            conn.execute(f"DROP INDEX IF EXISTS {name}")
            conn.execute(f"CREATE INDEX IF NOT EXISTS {name} ON {table}({columns})")


def ensure_schema(path: Path | None = None) -> Path:
    target = (path or ops_db_path()).resolve()
    target.parent.mkdir(parents=True, exist_ok=True)
    if target == master_db_path().resolve():
        # The master bootstrap owns the complete schema.  Do not reopen the
        # DuckDB file for every API read: concurrent artifact requests used to
        # run this DDL path in parallel and collide with the process-wide
        # shared connection, producing intermittent HTTP 500s.  Lifespan
        # startup already bootstraps the master; this fallback is only for a
        # standalone worker and is guarded once per process.
        if target not in _SCHEMA_READY:
            from geoint.platform.master_db import ensure_master_runtime
            ensure_master_runtime(target)
            with _write_lock(target):
                conn = duckdb.connect(str(target))
                try:
                    _backfill_approved_results(conn)
                    conn.commit()
                finally:
                    conn.close()
            _SCHEMA_READY.add(target)
        return target
    # Never run DDL against a live persistent operations database during a
    # normal read. DuckDB's single-writer/WAL semantics make repeated startup
    # schema opens unsafe while the scheduler or API is using the file. Fresh
    # deployments still receive the complete schema below; existing databases
    # are already migrated by the deployment/startup path and are returned as
    # an immutable handle target here.
    if target.exists() and target.stat().st_size > 0:
        # Existing deployments need the 64-bit live mosaic-id migration too.
        # Run it once per backend process, under the same short write lock used
        # by normal operations writes; never reopen the DB for this on every
        # read transaction.
        if target not in _SCHEMA_READY:
            with _write_lock(target):
                conn = duckdb.connect(str(target))
                try:
                    legacy = {r[0] for r in conn.execute("SELECT table_name FROM information_schema.tables WHERE table_schema = 'main'").fetchall()}
                    if any(name.startswith("fortress_") and "monitoring_" + name[len("fortress_"):] in FORTRESS_DDL for name in legacy):
                        # a database made by an older build: create the monitoring_* tables, then copy the fortress_* ones over (verified, once)
                        from geoint.platform.master_db import migrate_monitoring_tables
                        for statement in FORTRESS_DDL.split(";"):
                            if statement.strip():
                                conn.execute(statement)
                        migrate_monitoring_tables(conn)
                    column = conn.execute(
                        """SELECT data_type FROM information_schema.columns
                           WHERE table_name = 'monitoring_imagery_runs'
                             AND column_name = 'mosaic_id'"""
                    ).fetchone()
                    if column and str(column[0]).upper() != "BIGINT":
                        conn.execute("ALTER TABLE monitoring_imagery_runs ALTER COLUMN mosaic_id TYPE BIGINT")
                    conn.execute("ALTER TABLE monitoring_scan_runs ADD COLUMN IF NOT EXISTS next_retry_at_utc TIMESTAMP")
                    conn.execute("ALTER TABLE monitoring_scan_runs ADD COLUMN IF NOT EXISTS email_alerts BOOLEAN")
                    conn.execute(SYNC_JOB_TABLE_DDL)
                    # Add only the correction product to an existing dedicated
                    # operations DB; do not replay unrelated schema migrations.
                    for statement in FORTRESS_DDL.split(";"):
                        if any(marker in statement for marker in (
                            "ALTER TABLE monitoring_review_samples ADD COLUMN IF NOT EXISTS updated_at",
                            "CREATE TABLE IF NOT EXISTS monitoring_review_flags",
                            "CREATE TABLE IF NOT EXISTS monitoring_review_edit_locks",
                            "CREATE TABLE IF NOT EXISTS monitoring_corrections",
                            "CREATE INDEX IF NOT EXISTS idx_monitoring_corrections_",
                            "CREATE TABLE IF NOT EXISTS monitoring_correction_meta",
                            "CREATE TABLE IF NOT EXISTS monitoring_approved_results",
                            "CREATE INDEX IF NOT EXISTS idx_monitoring_approved_results_",
                            "CREATE TABLE IF NOT EXISTS monitoring_approved_result_features",
                            "CREATE TABLE IF NOT EXISTS monitoring_change_items",
                            "CREATE INDEX IF NOT EXISTS idx_monitoring_change_items_",
                            "CREATE TABLE IF NOT EXISTS monitoring_download_quota_config",
                            "CREATE TABLE IF NOT EXISTS monitoring_download_usage",
                        )):
                            conn.execute(statement)
                    conn.execute("UPDATE monitoring_review_samples SET updated_at = created_at WHERE updated_at IS NULL")
                    _slim_review_indexes(conn)
                    _backfill_approved_results(conn)
                    conn.commit()
                finally:
                    conn.close()
            _SCHEMA_READY.add(target)
        return target
    conn = duckdb.connect(str(target))
    try:
        for statement in FORTRESS_DDL.split(";"):
            if statement.strip():
                conn.execute(statement)
        # The operations database is persistent across deployments. Keep
        # additive migrations here so an existing production DB gains the
        # progress columns without requiring a destructive rebuild.
        for table, column, definition in (
            # DuckDB cannot add a constrained column with ALTER TABLE. The
            # CREATE TABLE definition above has the strict defaults for new
            # databases; existing databases receive nullable additive columns
            # and the worker treats NULL as the initial value.
            ("monitoring_scan_runs", "stage", "VARCHAR"),
            ("monitoring_scan_runs", "progress_percent", "DOUBLE"),
            ("monitoring_scan_runs", "current_item_id", "VARCHAR"),
            ("monitoring_scan_runs", "current_location_name", "VARCHAR"),
            ("monitoring_scan_runs", "current_message", "VARCHAR"),
            ("monitoring_scan_items", "stage", "VARCHAR"),
            ("monitoring_scan_items", "progress_percent", "DOUBLE"),
            ("monitoring_scan_items", "message", "VARCHAR"),
            ("monitoring_scan_runs", "compare_two_dates", "BOOLEAN"),
            ("monitoring_scan_runs", "requested_before_date", "DATE"),
            ("monitoring_scan_runs", "requested_after_date", "DATE"),
            ("monitoring_scan_runs", "email_alerts", "BOOLEAN"),            # NULL / TRUE = e-mail the alerts of this run; FALSE = in-app alerts only
            ("monitoring_scan_runs", "next_retry_at_utc", "TIMESTAMP"),
            ("monitoring_review_samples", "updated_at", "TIMESTAMP"),
        ):
            conn.execute(f"ALTER TABLE {table} ADD COLUMN IF NOT EXISTS {column} {definition}")
        conn.execute("UPDATE monitoring_review_samples SET updated_at = created_at WHERE updated_at IS NULL")
        _slim_review_indexes(conn)
        _backfill_approved_results(conn)
        # Live mosaic IDs are deterministic negative 64-bit hashes. Older
        # deployments created this operations column as DuckDB INTEGER
        # (32-bit), which let Planet ingestion finish but failed when the ID
        # was written and left change detection without a registered mosaic.
        conn.execute("ALTER TABLE monitoring_imagery_runs ALTER COLUMN mosaic_id TYPE BIGINT")
        seed_scan_defaults(conn)
        # Normalize persistent settings created by older Fortress builds to
        # the current daily policy. These fields are no longer user-editable
        # quality gates, so old values must not change runtime behavior.
        conn.execute("UPDATE monitoring_scan_config SET lookback_days = 0, min_feature_count = 0, min_changed_area_sq_m = 500 WHERE config_id = 'default'")
    finally:
        conn.close()
    _SCHEMA_READY.add(target)
    return target


def _backfill_approved_results(conn: Any) -> None:
    """Additive/idempotent migration of already-approved review snapshots.

    Originals are read only. Rows without a matching Fortress run keep their
    file_id/location/date association and a NULL run link, which is valid for
    assistant-only output reviews.
    """
    conn.execute(
        """INSERT INTO monitoring_approved_results
           (approved_result_id, sample_id, change_run_id, file_id, location_id,
            location_name, before_date, after_date, kind, side, decision,
            feature_count, area_sq_m, geojson, status, approved_by, approved_at,
            source_created_at)
           SELECT s.sample_id, s.sample_id,
                  CASE WHEN s.change_run_id IS NOT NULL AND EXISTS (
                           SELECT 1 FROM monitoring_change_runs r
                           WHERE r.change_run_id = s.change_run_id
                       ) THEN s.change_run_id ELSE NULL END,
                  s.file_id, s.location_id, s.location_name, s.before_date,
                  s.after_date, COALESCE(s.kind, 'change'), s.side, s.decision,
                  (SELECT COUNT(*) FROM monitoring_review_sample_features f
                    WHERE f.sample_id = s.sample_id AND f.status <> 'deleted'
                      AND f.geometry_geojson IS NOT NULL),
                  s.final_area_sq_m,
                  COALESCE(s.final_geojson, '{"type":"FeatureCollection","features":[]}'),
                  'approved', s.reviewed_by,
                  COALESCE(s.reviewed_at, s.updated_at, s.created_at), s.created_at
             FROM monitoring_review_samples s
            WHERE s.review_status = 'approved'
              AND NOT EXISTS (
                  SELECT 1 FROM monitoring_approved_results a WHERE a.sample_id = s.sample_id
              )"""
    )
    conn.execute(
        """INSERT INTO monitoring_approved_result_features
           (approved_result_id, feature_id, origin, status, label, color,
            area_sq_m, geometry_geojson, original_geometry_geojson, properties_json)
           SELECT f.sample_id, f.feature_id, f.origin, f.status, f.label, f.color,
                  f.area_sq_m, f.geometry_geojson, f.original_geometry_geojson,
                  f.properties_json
             FROM monitoring_review_sample_features f
             JOIN monitoring_review_samples s ON s.sample_id = f.sample_id
             JOIN monitoring_approved_results a ON a.sample_id = s.sample_id
            WHERE s.review_status = 'approved'
              AND a.status = 'approved'
              AND f.status <> 'deleted' AND f.geometry_geojson IS NOT NULL
              AND NOT EXISTS (
                  SELECT 1 FROM monitoring_approved_result_features af
                   WHERE af.approved_result_id = f.sample_id
                     AND af.feature_id = f.feature_id
              )"""
    )


_HELD = threading.local()


@contextlib.contextmanager
def _write_lock(path: Path, *, timeout_seconds: float | None = None) -> Iterator[None]:
    """Serialize writes across the API and an optional worker container. Re-entrant for the thread that already holds it."""
    lock_root = Path(
        os.environ.get("FORTRESS_LOCK_DIR", "/tmp/geoint-fortress-locks")
    ).expanduser()
    lock_path = lock_root / f"{path.name}.lock"
    held: dict[str, int] = _HELD.__dict__.setdefault("counts", {})
    key = str(lock_path)
    if held.get(key, 0) > 0:                       # this thread already holds the file lock (a long job reporting its own progress)
        held[key] += 1
        try:
            yield
        finally:
            held[key] -= 1
        return
    lock_path.parent.mkdir(parents=True, exist_ok=True)
    handle = lock_path.open("a+")
    try:
        try:
            import fcntl
            flags = fcntl.LOCK_EX
            deadline = time.monotonic() + timeout_seconds if timeout_seconds is not None else None
            while True:
                try:
                    fcntl.flock(handle.fileno(), flags | (fcntl.LOCK_NB if deadline is not None else 0))
                    break
                except BlockingIOError:
                    if deadline is not None and time.monotonic() >= deadline:
                        raise TimeoutError(f"Timed out waiting for operations database lock: {path}")
                    time.sleep(0.05)
        except ImportError:  # pragma: no cover - Windows development fallback
            pass
        held[key] = 1
        try:
            yield
        finally:
            held[key] = 0
    finally:
        try:
            import fcntl
            fcntl.flock(handle.fileno(), fcntl.LOCK_UN)
        except ImportError:  # pragma: no cover
            pass
        handle.close()


def ops_lock(path: Path | str):
    """The operations file lock for a database, for a long job that holds the connection for its whole run: take it BEFORE the connection
    so its progress reports (which write through ``with_ops_write``) do not wait on themselves or on another thread holding the pair."""
    return _write_lock(Path(path).expanduser().resolve())


def with_ops_write(callback: Callable[[duckdb.DuckDBPyConnection], T], path: Path | None = None) -> T:
    target = ensure_schema(path)
    try:
        # Writes may briefly queue behind another worker's metadata commit.
        # They need a separate, bounded budget from the deliberately short
        # read timeout; using the read budget here caused real multi-worker
        # scans to fail while merely updating progress.
        timeout = float(os.environ.get("FORTRESS_WRITE_LOCK_TIMEOUT_SECONDS", "120"))
    except ValueError:
        timeout = 120.0
    # One lock order everywhere: the file lock first, then the in-process connection lock (the alerts store takes them the same way). A NAS
    # scan therefore takes the file lock BEFORE it holds the connection (see ``ops_lock``), and the lock is re-entrant for the thread that
    # holds it, so its own progress reports go straight through.
    with _write_lock(target, timeout_seconds=max(0.1, timeout)), locked_shared_duckdb(target):
        # The lock is held only for the short metadata transaction.  Network
        # downloads and inference must happen outside this function.
        if target == master_db_path().resolve():
            conn = get_shared_duckdb(str(target), load_spatial=True, read_only=False).cursor()
        else:
            conn = duckdb.connect(str(target))
        try:
            result = callback(conn)
            conn.commit()
            return result
        finally:
            conn.close()


def with_ops_read(callback: Callable[[duckdb.DuckDBPyConnection], T], path: Path | None = None) -> T:
    target = ensure_schema(path)
    # DuckDB does not allow read-only and normal handles for the same file in
    # one process. Serialize this short-lived normal handle with writers so a
    # reader never observes a half-committed WAL transition.
    with _write_lock(target), locked_shared_duckdb(target):
        if target == master_db_path().resolve():
            conn = get_shared_duckdb(str(target), load_spatial=True, read_only=False).cursor()
        else:
            conn = duckdb.connect(str(target))
        try:
            return callback(conn)
        finally:
            conn.close()


def retry_after_lock(callback: Callable[[], T], attempts: int = 5) -> T:
    last: Exception | None = None
    for index in range(attempts):
        try:
            return callback()
        except Exception as exc:  # DuckDB's lock exception is version-dependent.
            last = exc
            if index + 1 == attempts:
                break
            time.sleep(0.15 * (index + 1))
    assert last is not None
    raise last
