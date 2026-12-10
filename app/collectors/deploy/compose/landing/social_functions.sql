-- Helper function the social insert triggers call (trg_clean_* -> clean_text_content). tools/shadow_schema.py exported
-- only the trigger functions, so landing/app copies lacked it and EVERY social insert failed. Source: the social team's
-- own db_scripts/auto_clean_triggers.sql (function only; the triggers come from the catalog DDL). Idempotent.
SET search_path = public;
CREATE OR REPLACE FUNCTION clean_text_content(input text)
RETURNS text
LANGUAGE plpgsql
IMMUTABLE
AS $$
DECLARE
    t text := input;
BEGIN
    IF t IS NULL THEN
        RETURN NULL;
    END IF;

    t := replace(t, '&amp;', '&');
    t := replace(t, '&lt;', '<');
    t := replace(t, '&gt;', '>');
    t := replace(t, '&quot;', '"');
    t := replace(t, '&#39;', '''');
    t := replace(t, '&apos;', '''');
    t := replace(t, '&nbsp;', ' ');

    -- <a href="URL">TEXT</a>  ->  TEXT (URL)
    t := regexp_replace(t, '<a\s+[^>]*href\s*=\s*["'']([^"'']*)["''][^>]*>(.*?)</a>', '\2 (\1)', 'gi');
    -- strip all remaining HTML tags, keep inner text
    t := regexp_replace(t, '<[^>]+>', '', 'g');

    -- markdown bold/italic double/single asterisk wrappers
    t := regexp_replace(t, '\*\*+', '', 'g');
    t := replace(t, '*', '');

    -- underscore-emphasis pairs only (_word_), not standalone underscores
    -- inside @handles / #hashtags / file_names
    t := regexp_replace(t, '(?<![\w])_([^_\n]+)_(?![\w])', '\1', 'g');

    -- leading markdown headers at start of a line
    t := regexp_replace(t, '^#{1,6}\s+', '', 'gn');

    -- collapse repeated horizontal whitespace
    t := regexp_replace(t, '[ \t]{2,}', ' ', 'g');

    t := btrim(t);

    -- leading bullet dash at the very start of content only
    -- (e.g. "- NEW: ..." or "— NEW: ..." -> "NEW: ..."), covers plain
    -- hyphen plus en-dash/em-dash/other unicode dash variants;
    -- dashes elsewhere mid-text are left untouched
    t := regexp_replace(t, '^[-‐‑‒–—―]+\s*', '');
    t := btrim(t);

    IF t = '' THEN
        RETURN NULL;
    END IF;

    RETURN t;
EXCEPTION WHEN OTHERS THEN
    -- Safety net: if cleaning ever fails on an unexpected input, keep the
    -- original text unchanged and let the insert/update succeed, rather
    -- than losing or blocking the write.
    RETURN input;
END;
$$;

-- ---------------------------------------------------------------------------------------------------------------------
-- Central pipeline/log helpers (social team's sql/migrations/001_central_pipeline_and_logs.sql, lines 110-157).
-- Missing here since the landing DB was built, so every scraper's central logger failed with
-- "function ensure_log_partition(date) does not exist": platform_log_entries / scraper_runs stayed empty and the Social
-- Monitoring Logs pages were blank. The tables are owned by social_crawl_owner and the scraper role (collector_social) may not
-- create partitions or delete runs itself, so each function is SECURITY DEFINER, owned by the table owner, with a pinned
-- search_path, and only EXECUTE is granted. Idempotent.
-- ---------------------------------------------------------------------------------------------------------------------
SET search_path = public;

CREATE OR REPLACE FUNCTION ensure_log_partition(p_month DATE) RETURNS VOID
LANGUAGE plpgsql SECURITY DEFINER SET search_path = public, pg_temp AS $$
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

CREATE OR REPLACE FUNCTION prune_central_pipeline_logs(retention_days INTEGER DEFAULT 180)
RETURNS BIGINT LANGUAGE plpgsql SECURITY DEFINER SET search_path = public, pg_temp AS $$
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

CREATE OR REPLACE FUNCTION close_stale_scraper_runs(stale_hours INTEGER DEFAULT 12)
RETURNS BIGINT LANGUAGE plpgsql SECURITY DEFINER SET search_path = public, pg_temp AS $$
DECLARE n BIGINT;
BEGIN
  UPDATE scraper_runs SET status='FAILED', finished_at=now(),
         status_message=COALESCE(status_message,'Run abandoned (process died before finishing)')
   WHERE status='RUNNING' AND started_at < now() - make_interval(hours => stale_hours);
  GET DIAGNOSTICS n = ROW_COUNT; RETURN n;
END $$;

DO $$
BEGIN
  IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'social_crawl_owner') THEN
    ALTER FUNCTION ensure_log_partition(date)            OWNER TO social_crawl_owner;
    ALTER FUNCTION prune_central_pipeline_logs(integer)  OWNER TO social_crawl_owner;
    ALTER FUNCTION close_stale_scraper_runs(integer)     OWNER TO social_crawl_owner;
  END IF;
  REVOKE ALL ON FUNCTION ensure_log_partition(date), prune_central_pipeline_logs(integer), close_stale_scraper_runs(integer) FROM PUBLIC;
  IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'collector_social') THEN
    GRANT EXECUTE ON FUNCTION ensure_log_partition(date), prune_central_pipeline_logs(integer), close_stale_scraper_runs(integer) TO collector_social;
  END IF;
END $$;

-- next month's partition ahead of time (the logger also creates it on demand)
SELECT ensure_log_partition((date_trunc('month', now()) + INTERVAL '1 month')::date);
