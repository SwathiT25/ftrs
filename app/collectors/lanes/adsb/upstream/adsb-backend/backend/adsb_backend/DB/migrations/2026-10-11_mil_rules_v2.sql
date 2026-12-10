-- MIL-001/002/003 v2: provenance-gated, geographic. Additive; safe to re-run.
-- (The ingestor's run_migrations() also creates the two schema objects on start; the rules_config
--  UPDATEs below are only here.)
SET search_path = flight_tracking_adsb;

-- registry: who asserted the category (feed | user), and when it last changed
ALTER TABLE classification_master_aircraft_registry
    ADD COLUMN IF NOT EXISTS category_source TEXT,
    ADD COLUMN IF NOT EXISTS category_updated_at TIMESTAMP WITH TIME ZONE;

-- per-aircraft sortie state for the rule engine (survives ingestor restarts)
CREATE TABLE IF NOT EXISTS mil_track_state (
    hex        TEXT PRIMARY KEY,
    state      JSONB NOT NULL,
    updated_at TIMESTAMP WITH TIME ZONE NOT NULL DEFAULT NOW()
);

-- rule configuration: Afghanistan added, descriptions rewritten, tuning knobs exposed
UPDATE rules_config SET
    name = 'Foreign Military Entry / Landing in Monitored Country',
    description = 'Military aircraft of any other country enters or lands in the airspace (land + 12 nm) of a monitored country. Needs data-source/registry-confirmed military category and country.',
    monitored_countries = '["pakistan","china","nepal","bhutan","bangladesh","myanmar","sri lanka","iran","turkey","afghanistan"]'::jsonb,
    thresholds = '{"confirm_points": 2, "sortie_gap_minutes": 60, "realert_minutes": 30}'::jsonb
WHERE rule_code = 'MIL-001';

UPDATE rules_config SET
    name = 'Monitored Country Military Entry / Landing Abroad',
    description = 'Military aircraft belonging to a monitored country enters or lands in any non-monitored country (India included).',
    monitored_countries = '["pakistan","china","nepal","bhutan","bangladesh","myanmar","sri lanka","iran","turkey","afghanistan"]'::jsonb
WHERE rule_code = 'MIL-002';

UPDATE rules_config SET
    description = 'Military aircraft of a monitored country moves from one location to another (>= 50 km) within its own airspace.',
    monitored_countries = '["pakistan","china","nepal","bhutan","bangladesh","myanmar","sri lanka","iran","turkey","afghanistan"]'::jsonb,
    severity_level = 'high'
WHERE rule_code = 'MIL-003';
