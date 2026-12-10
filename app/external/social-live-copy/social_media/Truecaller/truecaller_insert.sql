-- Truecaller: add columns, insert pipeline run + numbers. Safe to re-run.

BEGIN;

-- 1) Extra columns for caller name / location
ALTER TABLE truecaller_numbers
  ADD COLUMN IF NOT EXISTS caller_name TEXT,
  ADD COLUMN IF NOT EXISTS location    TEXT;

-- 2) Remove duplicate run rows from the earlier backfill (same run, random id)
DELETE FROM scraper_runs
WHERE platform = 'truecaller'
  AND scraper_name = 'truecaller_phone_scraper'
  AND started_at = '2026-11-30 00:27:52+05:30'
  AND run_id <> 'ec9290dc-0000-4000-8000-000000000001';

-- 3) Pipeline run (fixed id so re-running does nothing new)
INSERT INTO scraper_runs
  (run_id, platform, scraper_name, target_type, started_at, finished_at, status,
   targets_loaded, targets_processed, items_processed, items_saved, duplicates,
   errors, error_summary, status_message)
VALUES
  ('ec9290dc-0000-4000-8000-000000000001', 'truecaller',
   'truecaller_phone_scraper', 'PHONE_NUMBER',
   '2026-11-30 00:27:52+05:30', '2026-11-30 00:27:55+05:30', 'SUCCESS',
   2, 2, 2, 2, 0, 0, '{}'::jsonb,
   'Run finished: SUCCESS - 2 new, 0 duplicate, 0 error(s) from 2 number(s).')
ON CONFLICT (run_id) DO NOTHING;

-- 4) Numbers
INSERT INTO truecaller_numbers
  (e164, input_number, country_code, country_iso, country_name, region_geo,
   carrier, line_type, valid, possible, category, source_run_id,
   caller_name, location, collected_time, last_seen_time)
VALUES
  ('+919876543210', '9876543210', '91', 'IN', 'India', NULL,
   'Airtel', 'Mobile', true, true, 'general',
   'ec9290dc-0000-4000-8000-000000000001',
   NULL, NULL, '2026-11-30 00:27:53+05:30', '2026-11-30 00:27:53+05:30'),

  ('+14155552671', '4155552671', '1', 'US', 'United States', 'California',
   'Unknown', 'Fixed line or mobile', true, true, 'business',
   'ec9290dc-0000-4000-8000-000000000001',
   'Apple Customer Support', 'California, United States',
   '2026-11-30 00:27:54+05:30', '2026-11-30 00:27:54+05:30')
ON CONFLICT (e164) DO UPDATE SET
  source_run_id  = EXCLUDED.source_run_id,
  caller_name    = COALESCE(EXCLUDED.caller_name, truecaller_numbers.caller_name),
  location       = COALESCE(EXCLUDED.location, truecaller_numbers.location),
  category       = EXCLUDED.category,
  region_geo     = COALESCE(EXCLUDED.region_geo, truecaller_numbers.region_geo);

COMMIT;

-- 5) Verify
SELECT e164, country_name, carrier, line_type, category, caller_name FROM truecaller_numbers ORDER BY collected_time DESC;
SELECT run_id, status, items_saved, duplicates, errors, started_at FROM scraper_runs WHERE platform = 'truecaller' ORDER BY started_at DESC;
