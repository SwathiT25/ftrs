-- Central pipeline runs + monthly logs.  Idempotent: safe to re-run.
-- Compatible with the pre-existing hand-made scraper_runs table used by
-- BaiduTiebaPipelineRunLogger (superset: adds columns, never drops data).
-- BACK UP shaktidb_social FIRST.

CREATE TABLE IF NOT EXISTS scraper_runs (
    run_id            UUID PRIMARY KEY,
    platform          VARCHAR(80)  NOT NULL,
    scraper_name      VARCHAR(160) NOT NULL,
    target_type       VARCHAR(40),
    started_at        TIMESTAMPTZ  NOT NULL DEFAULT now(),
    finished_at       TIMESTAMPTZ,
    status            VARCHAR(16)  NOT NULL DEFAULT 'RUNNING',
    targets_loaded    INTEGER NOT NULL DEFAULT 0,
    targets_processed INTEGER NOT NULL DEFAULT 0,
    items_processed   BIGINT  NOT NULL DEFAULT 0,
    items_saved       BIGINT  NOT NULL DEFAULT 0,
    duplicates        BIGINT  NOT NULL DEFAULT 0,
    errors            INTEGER NOT NULL DEFAULT 0,
    error_summary     JSONB,
    status_message    TEXT,
    log_file          TEXT,
    created_at        TIMESTAMPTZ NOT NULL DEFAULT now()
);

-- Legacy-table upgrades (no-ops on a fresh DB).
ALTER TABLE scraper_runs ADD COLUMN IF NOT EXISTS target_type    VARCHAR(40);
ALTER TABLE scraper_runs ADD COLUMN IF NOT EXISTS status_message TEXT;
ALTER TABLE scraper_runs ADD COLUMN IF NOT EXISTS log_file       TEXT;
ALTER TABLE scraper_runs ADD COLUMN IF NOT EXISTS created_at     TIMESTAMPTZ NOT NULL DEFAULT now();
ALTER TABLE scraper_runs ADD COLUMN IF NOT EXISTS duplicates     BIGINT NOT NULL DEFAULT 0;
DO $$
BEGIN
  -- error_summary must be JSONB (Tieba logger CASTs to jsonb).
  IF (SELECT data_type FROM information_schema.columns
       WHERE table_name='scraper_runs' AND column_name='error_summary'
         AND table_schema = current_schema()) IN ('text','character varying') THEN
    ALTER TABLE scraper_runs ALTER COLUMN error_summary TYPE JSONB
      USING CASE WHEN error_summary IS NULL OR error_summary = '' THEN NULL
                 WHEN left(ltrim(error_summary),1) IN ('{','[') THEN error_summary::jsonb
                 ELSE to_jsonb(error_summary) END;
  END IF;
END $$;
-- Drop any older status CHECK (legacy values may differ); re-add a tolerant one.
DO $$
DECLARE c TEXT;
BEGIN
  FOR c IN SELECT conname FROM pg_constraint
           WHERE conrelid='scraper_runs'::regclass AND contype='c'
             AND pg_get_constraintdef(oid) ILIKE '%status%' LOOP
    EXECUTE format('ALTER TABLE scraper_runs DROP CONSTRAINT %I', c);
  END LOOP;
END $$;
ALTER TABLE scraper_runs ADD CONSTRAINT scraper_runs_status_chk
  CHECK (status IN ('RUNNING','SUCCESS','PARTIAL','FAILED','SKIPPED')) NOT VALID;
-- NOT VALID: new/updated rows are checked, old rows are not rescanned.

CREATE INDEX IF NOT EXISTS ix_scraper_runs_platform_started ON scraper_runs(platform, started_at DESC);
CREATE INDEX IF NOT EXISTS ix_scraper_runs_status_started   ON scraper_runs(status, started_at DESC);

CREATE TABLE IF NOT EXISTS scraper_run_targets (
    id            BIGSERIAL PRIMARY KEY,
    run_id        UUID NOT NULL REFERENCES scraper_runs(run_id) ON DELETE CASCADE,
    target        TEXT NOT NULL,
    status        VARCHAR(16) NOT NULL DEFAULT 'RUNNING'
                  CHECK (status IN ('RUNNING','SUCCESS','PARTIAL','FAILED','SKIPPED')),
    started_at    TIMESTAMPTZ NOT NULL DEFAULT now(),
    finished_at   TIMESTAMPTZ,
    items_found   BIGINT NOT NULL DEFAULT 0,
    items_saved   BIGINT NOT NULL DEFAULT 0,
    duplicates    BIGINT NOT NULL DEFAULT 0,
    error_details TEXT
);
CREATE INDEX IF NOT EXISTS ix_scraper_run_targets_run    ON scraper_run_targets(run_id);
CREATE INDEX IF NOT EXISTS ix_scraper_run_targets_status ON scraper_run_targets(status);

-- One row per platform per month = the logical monthly log file.
CREATE TABLE IF NOT EXISTS platform_log_files (
    id             BIGSERIAL PRIMARY KEY,
    platform       VARCHAR(80) NOT NULL,
    log_month      DATE NOT NULL,
    file_name      VARCHAR(255) NOT NULL,
    file_path      TEXT,
    first_entry_at TIMESTAMPTZ,
    last_entry_at  TIMESTAMPTZ,
    entry_count    BIGINT NOT NULL DEFAULT 0,
    UNIQUE(platform, log_month)
);

-- Entries are individual rows (never an ever-growing TEXT value), partitioned by month.
-- No DEFAULT partition on purpose: a default partition blocks creating a later
-- month's partition once stray rows land in it. The logger creates partitions.
CREATE TABLE IF NOT EXISTS platform_log_entries (
    id           BIGSERIAL,
    logged_at    TIMESTAMPTZ NOT NULL DEFAULT now(),
    platform     VARCHAR(80) NOT NULL,
    scraper_name VARCHAR(160),
    run_id       UUID,
    level        VARCHAR(12) NOT NULL DEFAULT 'INFO',
    message      TEXT NOT NULL,
    logger_name  TEXT,
    details      JSONB NOT NULL DEFAULT '{}'::jsonb,
    PRIMARY KEY (logged_at, id)
) PARTITION BY RANGE (logged_at);
CREATE INDEX IF NOT EXISTS ix_ple_platform_time ON platform_log_entries(platform, logged_at DESC);
CREATE INDEX IF NOT EXISTS ix_ple_run_time      ON platform_log_entries(run_id, logged_at DESC);
CREATE INDEX IF NOT EXISTS ix_ple_level_time    ON platform_log_entries(level, logged_at DESC);

-- Creates the partition for the month containing p_month (idempotent, lock-safe).
CREATE OR REPLACE FUNCTION ensure_log_partition(p_month DATE) RETURNS VOID
LANGUAGE plpgsql AS $$
DECLARE m DATE := date_trunc('month', p_month)::date; nm DATE; pname TEXT;
BEGIN
  nm := (m + INTERVAL '1 month')::date;
  pname := 'platform_log_entries_' || to_char(m, 'YYYY_MM');
  PERFORM pg_advisory_xact_lock(hashtext('platform_log_entries_partition'));
  IF to_regclass(pname) IS NULL THEN
    EXECUTE format('CREATE TABLE %I PARTITION OF platform_log_entries FOR VALUES FROM (%L) TO (%L)',
                   pname, m::timestamptz, nm::timestamptz);
  END IF;
END $$;

-- Retention: drop whole monthly partitions older than the window (instant, no bloat),
-- delete the remainder row-wise, and trim run history/targets/file metadata.
CREATE OR REPLACE FUNCTION prune_central_pipeline_logs(retention_days INTEGER DEFAULT 180)
RETURNS BIGINT LANGUAGE plpgsql AS $$
DECLARE cutoff TIMESTAMPTZ := now() - make_interval(days => GREATEST(retention_days, 1));
        removed BIGINT := 0; part RECORD; part_end TIMESTAMPTZ; n BIGINT;
BEGIN
  IF NOT pg_try_advisory_xact_lock(hashtext('prune_central_pipeline_logs')) THEN RETURN 0; END IF;
  FOR part IN SELECT c.relname FROM pg_inherits i JOIN pg_class c ON c.oid=i.inhrelid
              WHERE i.inhparent='platform_log_entries'::regclass
                AND c.relname ~ '^platform_log_entries_[0-9]{4}_[0-9]{2}$' LOOP
    part_end := (to_date(right(part.relname,7),'YYYY_MM') + INTERVAL '1 month')::timestamptz;
    IF part_end <= cutoff THEN
      EXECUTE format('SELECT count(*) FROM %I', part.relname) INTO n;
      EXECUTE format('DROP TABLE %I', part.relname);
      removed := removed + n;
    END IF;
  END LOOP;
  DELETE FROM platform_log_entries WHERE logged_at < cutoff;
  GET DIAGNOSTICS n = ROW_COUNT; removed := removed + n;
  DELETE FROM platform_log_files WHERE log_month < date_trunc('month', cutoff)::date;
  DELETE FROM scraper_runs WHERE started_at < cutoff AND status <> 'RUNNING';  -- targets cascade
  RETURN removed;
END $$;

-- Runs left RUNNING by a crashed process (kill -9, power loss) get closed out.
CREATE OR REPLACE FUNCTION close_stale_scraper_runs(stale_hours INTEGER DEFAULT 12)
RETURNS BIGINT LANGUAGE plpgsql AS $$
DECLARE n BIGINT;
BEGIN
  UPDATE scraper_runs SET status='FAILED', finished_at=now(),
         status_message=COALESCE(status_message,'Run abandoned (process died before finishing)')
   WHERE status='RUNNING' AND started_at < now() - make_interval(hours => stale_hours);
  GET DIAGNOSTICS n = ROW_COUNT; RETURN n;
END $$;

SELECT ensure_log_partition((date_trunc('month', now()) - INTERVAL '1 month')::date);
SELECT ensure_log_partition(date_trunc('month', now())::date);
SELECT ensure_log_partition((date_trunc('month', now()) + INTERVAL '1 month')::date);
