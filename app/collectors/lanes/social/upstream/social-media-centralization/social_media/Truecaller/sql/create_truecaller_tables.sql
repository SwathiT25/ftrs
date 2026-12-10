-- Truecaller phone-number module. The scraper also runs this automatically
-- (CREATE ... IF NOT EXISTS), so applying it by hand is optional.

CREATE TABLE IF NOT EXISTS truecaller_numbers (
    id               BIGSERIAL PRIMARY KEY,
    e164             TEXT        NOT NULL,          -- dedup key
    input_number     TEXT,
    country_code     TEXT,
    country_iso      TEXT,
    country_name     TEXT,
    region_geo       TEXT,
    carrier          TEXT,
    line_type        TEXT,
    valid            BOOLEAN,
    possible         BOOLEAN,
    timezones        TEXT,
    category         TEXT,
    source_run_id    UUID,
    collected_time   TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    last_seen_time   TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    lookup_count     INTEGER     NOT NULL DEFAULT 1
);

CREATE UNIQUE INDEX IF NOT EXISTS ux_truecaller_numbers_e164
    ON truecaller_numbers (e164);
CREATE INDEX IF NOT EXISTS ix_truecaller_numbers_collected
    ON truecaller_numbers (collected_time DESC);
CREATE INDEX IF NOT EXISTS ix_truecaller_numbers_country
    ON truecaller_numbers (country_iso);
