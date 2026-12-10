-- Pipeline schema. {schema} is substituted (validated identifier) by tmc/schema.py. Idempotent.
--
-- Design rules
--   * article_label holds EVERY frozen-model prediction, immutable (UPDATE/DELETE are rejected by trigger).
--     The scope gate is NOT stored on the prediction: it lives in gate_config + v_article_scoped, so
--     re-tuning the gate never rewrites or drops a prediction.
--   * validation_label (ChatGPT/human labels used for validation or retraining) is a separate table and is
--     never referenced by any production view, mapping or metric.

CREATE SCHEMA IF NOT EXISTS {schema};

CREATE TABLE IF NOT EXISTS {schema}.schema_meta (
    key         TEXT PRIMARY KEY,
    value       TEXT NOT NULL,
    updated_at  TIMESTAMPTZ NOT NULL DEFAULT now()
);

-- ---------------------------------------------------------------- run provenance
CREATE TABLE IF NOT EXISTS {schema}.run_log (
    run_id      BIGSERIAL PRIMARY KEY,
    stage       TEXT NOT NULL,
    started_at  TIMESTAMPTZ NOT NULL DEFAULT now(),
    finished_at TIMESTAMPTZ,
    status      TEXT NOT NULL DEFAULT 'running' CHECK (status IN ('running', 'ok', 'failed')),
    counts      JSONB,
    note        TEXT,
    config      JSONB                    -- versions, checksums, gate, population: enough to reproduce the run
);
ALTER TABLE {schema}.run_log ADD COLUMN IF NOT EXISTS config JSONB;   -- v1 -> v2



-- ---------------------------------------------------------------- scope gate (versioned, mutable config)
CREATE TABLE IF NOT EXISTS {schema}.gate_config (
    gate_version     TEXT PRIMARY KEY,
    min_confidence   REAL    NOT NULL CHECK (min_confidence BETWEEN 0 AND 1),
    min_margin       REAL    NOT NULL CHECK (min_margin BETWEEN 0 AND 1),
    excluded_domains TEXT[]  NOT NULL DEFAULT ARRAY['D00'],
    is_active        BOOLEAN NOT NULL DEFAULT FALSE,
    note             TEXT,
    created_at       TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE UNIQUE INDEX IF NOT EXISTS gate_config_one_active ON {schema}.gate_config ((TRUE)) WHERE is_active;

-- v2 -> v3: use the model's own D00 (non-relevant) head. An article is OUT of scope when its independent domain head
-- says D00 with confidence >= head_d00_exclude_conf, even if the chosen category sits in another domain.
-- NULL = rule off, so every existing gate version (g0-uncalibrated) keeps its exact behaviour.
ALTER TABLE {schema}.gate_config
    ADD COLUMN IF NOT EXISTS head_d00_exclude_conf REAL CHECK (head_d00_exclude_conf BETWEEN 0 AND 1);

-- Placeholder so the view works before calibration: D00 exclusion only, no confidence floor.
INSERT INTO {schema}.gate_config (gate_version, min_confidence, min_margin, excluded_domains, is_active, note)
SELECT 'g0-uncalibrated', 0, 0, ARRAY['D00'], TRUE,
       'PLACEHOLDER: D00 exclusion only. Replace with a calibrated gate (analysis/calibrate_gate.py).'
WHERE NOT EXISTS (SELECT 1 FROM {schema}.gate_config);

-- ---------------------------------------------------------------- production predictions (immutable)
CREATE TABLE IF NOT EXISTS {schema}.article_label (
    source_table        TEXT        NOT NULL,           -- scraped_articles | scraped_articles_trusted | ...
    article_id          BIGINT      NOT NULL,
    model_version       TEXT        NOT NULL,
    url                 TEXT        NOT NULL,
    content_hash        TEXT,
    published_at        TIMESTAMPTZ,
    os_ingested_at      TIMESTAMPTZ,
    run_id              BIGINT      NOT NULL REFERENCES {schema}.run_log (run_id),
    category_id         TEXT        NOT NULL,           -- predicted category (headline)
    topic_id            TEXT        NOT NULL,           -- parent of category
    domain_id           TEXT        NOT NULL,           -- parent of topic
    subtopic_id         TEXT        NOT NULL,           -- subtopic-head argmax among children of category
    category_confidence REAL        NOT NULL,           -- mean 5-seed softmax of chosen class
    category_margin     REAL        NOT NULL,           -- top1 - top2
    subtopic_confidence REAL        NOT NULL,           -- mean 5-seed softmax of chosen subtopic
    top3                JSONB       NOT NULL,           -- [{id, p}, ...]
    head_domain_id      TEXT,                           -- independent tier heads, kept for audit only
    head_domain_conf    REAL,
    head_topic_id       TEXT,
    head_topic_conf     REAL,
    head_subtopic_id    TEXT,
    head_subtopic_conf  REAL,
    embedding_source    TEXT        NOT NULL
        CONSTRAINT article_label_embedding_source_check CHECK (embedding_source IN ('opensearch', '8192_fallback')),
    tau_adjusted        BOOLEAN     NOT NULL DEFAULT FALSE,
    taxonomy_version    TEXT        NOT NULL,
    gate_version_at_run TEXT        NOT NULL REFERENCES {schema}.gate_config (gate_version),  -- provenance only;
                                                    -- in_scope always comes from v_article_scoped
    classified_at       TIMESTAMPTZ NOT NULL DEFAULT now(),
    PRIMARY KEY (source_table, article_id, model_version)
);
CREATE INDEX IF NOT EXISTS article_label_url_idx       ON {schema}.article_label (url);
CREATE INDEX IF NOT EXISTS article_label_published_idx ON {schema}.article_label (published_at);
CREATE INDEX IF NOT EXISTS article_label_hash_idx      ON {schema}.article_label (content_hash);

-- v1 -> v2 (the v1 table never held rows): run provenance, full cascade, embedding policy sources.
ALTER TABLE {schema}.article_label
    ADD COLUMN IF NOT EXISTS run_id              BIGINT NOT NULL REFERENCES {schema}.run_log (run_id),
    ADD COLUMN IF NOT EXISTS subtopic_id         TEXT   NOT NULL,
    ADD COLUMN IF NOT EXISTS subtopic_confidence REAL   NOT NULL,
    ADD COLUMN IF NOT EXISTS gate_version_at_run TEXT   NOT NULL REFERENCES {schema}.gate_config (gate_version);
DO $$
BEGIN
    IF NOT EXISTS (SELECT 1 FROM pg_constraint
                   WHERE conrelid = '{schema}.article_label'::regclass
                     AND conname = 'article_label_embedding_source_check'
                     AND pg_get_constraintdef(oid) LIKE '%8192_fallback%') THEN
        ALTER TABLE {schema}.article_label DROP CONSTRAINT IF EXISTS article_label_embedding_source_check;
        ALTER TABLE {schema}.article_label ADD CONSTRAINT article_label_embedding_source_check
            CHECK (embedding_source IN ('opensearch', '8192_fallback'));
    END IF;
END $$;
CREATE INDEX IF NOT EXISTS article_label_run_idx ON {schema}.article_label (run_id);

CREATE OR REPLACE FUNCTION {schema}.forbid_prediction_mutation() RETURNS trigger AS $$
BEGIN
    RAISE EXCEPTION '{schema}.article_label is append-only (predictions are preserved); % rejected', TG_OP;
END;
$$ LANGUAGE plpgsql;

DROP TRIGGER IF EXISTS article_label_immutable ON {schema}.article_label;
CREATE TRIGGER article_label_immutable
    BEFORE UPDATE OR DELETE ON {schema}.article_label
    FOR EACH ROW EXECUTE FUNCTION {schema}.forbid_prediction_mutation();

DROP VIEW IF EXISTS {schema}.v_article_scoped;
CREATE VIEW {schema}.v_article_scoped AS
SELECT l.*, g.gate_version,
       (l.domain_id <> ALL (g.excluded_domains)
        AND l.category_confidence >= g.min_confidence
        AND l.category_margin     >= g.min_margin
        AND NOT coalesce(g.head_d00_exclude_conf IS NOT NULL
                         AND l.head_domain_id = 'D00'
                         AND l.head_domain_conf >= g.head_d00_exclude_conf, FALSE)) AS in_scope
FROM {schema}.article_label l
CROSS JOIN {schema}.gate_config g
WHERE g.is_active;

-- ---------------------------------------------------------------- article -> GDELT mapping (derived)
CREATE TABLE IF NOT EXISTS {schema}.article_event_map (
    source_table      TEXT        NOT NULL,
    article_id        BIGINT      NOT NULL,
    globaleventid     BIGINT      NOT NULL,
    mentionidentifier TEXT        NOT NULL DEFAULT '',   -- '' when linked only via the OpenSearch doc field
    link_kind         TEXT        NOT NULL CHECK (link_kind IN ('mention', 'os_globaleventid')),
    gkgrecordid       TEXT,
    mentiondoctone    REAL,
    mentiontimedate   TIMESTAMPTZ,
    eventtimedate     TIMESTAMPTZ,
    mapped_at         TIMESTAMPTZ NOT NULL DEFAULT now(),
    PRIMARY KEY (source_table, article_id, globaleventid, mentionidentifier)
);
CREATE INDEX IF NOT EXISTS article_event_map_event_idx ON {schema}.article_event_map (globaleventid);

-- ---------------------------------------------------------------- article -> GKG document (derived)
-- GKG links cover ~99% of articles (event links ~45%): the location / tone source for articles GDELT tied to no event.
CREATE TABLE IF NOT EXISTS {schema}.article_gkg_map (
    source_table TEXT        NOT NULL,
    article_id   BIGINT      NOT NULL,
    gkgrecordid  TEXT        NOT NULL,
    gkg_date     TIMESTAMPTZ,                -- the GKG record's v2_1date (UTC)
    mapped_at    TIMESTAMPTZ NOT NULL DEFAULT now(),
    PRIMARY KEY (source_table, article_id, gkgrecordid)
);
CREATE INDEX IF NOT EXISTS article_gkg_map_gkg_idx ON {schema}.article_gkg_map (gkgrecordid);

-- ---------------------------------------------------------------- event label (derived, recomputable)
CREATE TABLE IF NOT EXISTS {schema}.event_label (
    globaleventid   BIGINT  NOT NULL,
    model_version   TEXT    NOT NULL,
    gate_version    TEXT    NOT NULL,
    category_id     TEXT    NOT NULL,
    topic_id        TEXT    NOT NULL,
    domain_id       TEXT    NOT NULL,
    n_articles      INTEGER NOT NULL,        -- classified articles linked to the event
    n_in_scope      INTEGER NOT NULL,        -- of those, passing the gate
    agreement_share REAL    NOT NULL,        -- weight share of the winning category
    label_entropy   REAL    NOT NULL,
    computed_at     TIMESTAMPTZ NOT NULL DEFAULT now(),   -- last recompute; overwritten on every upsert (NOT the first-label time)
    first_labelled_at TIMESTAMPTZ NOT NULL DEFAULT now(), -- see below
    PRIMARY KEY (globaleventid, model_version, gate_version)
);
CREATE INDEX IF NOT EXISTS event_label_category_idx ON {schema}.event_label (category_id);
-- v3 -> v4 on an existing table: added NULLABLE here; scripts/migrate_v4.py backfills it and then makes it NOT NULL.
ALTER TABLE {schema}.event_label ADD COLUMN IF NOT EXISTS first_labelled_at TIMESTAMPTZ;
COMMENT ON COLUMN {schema}.event_label.first_labelled_at IS
    'When the event first had a taxonomy label: the earliest classified_at (processing time, UTC) among its in-scope linked articles. '
    'Deterministic from immutable article labels, set on insert and never updated by later re-votes. It is NOT the time of the event: '
    'backfilled old articles get the time they were classified.';
COMMENT ON COLUMN {schema}.event_label.agreement_share IS
    'Share of the in-scope confidence weight that went to the winning category (a vote agreement measure, not a model probability).';
COMMENT ON COLUMN {schema}.event_label.n_in_scope IS 'Number of in-scope linked articles that voted for this event label.';

-- ---------------------------------------------------------------- taxonomy nodes (reference data, not swapped)
-- One row per node of taxonomy v4.1 (domain > topic > category > sub-topic), loaded from assets/taxonomy_v41.json by
-- scripts/migrate_v4.py / scripts/apply_schema.py. Hierarchy integrity is enforced by constraints and a trigger.
CREATE TABLE IF NOT EXISTS {schema}.taxonomy_node (
    code             TEXT PRIMARY KEY,
    tier             TEXT    NOT NULL CHECK (tier IN ('domain', 'topic', 'category', 'subtopic')),
    name             TEXT    NOT NULL CHECK (btrim(name) <> ''),
    parent           TEXT    REFERENCES {schema}.taxonomy_node (code),
    sort_order       INTEGER NOT NULL,
    is_catch_all     BOOLEAN NOT NULL DEFAULT FALSE,
    in_scope         BOOLEAN NOT NULL,                 -- FALSE for the D00 'out of scope' branch
    taxonomy_version TEXT    NOT NULL,
    loaded_at        TIMESTAMPTZ NOT NULL DEFAULT now(),
    CONSTRAINT taxonomy_node_code_matches_tier CHECK (
        (tier = 'domain'   AND code ~ '^D[0-9]{2}$'                       AND parent IS NULL)
     OR (tier = 'topic'    AND code ~ '^D[0-9]{2}[.]T[0-9]{2}$'           AND parent IS NOT NULL AND code LIKE parent || '.%')
     OR (tier = 'category' AND code ~ '^D[0-9]{2}[.]T[0-9]{2}[.]C[0-9]{2}$' AND parent IS NOT NULL AND code LIKE parent || '.%')
     OR (tier = 'subtopic' AND code ~ '^D[0-9]{2}[.]T[0-9]{2}[.]C[0-9]{2}[.]S[0-9]{2}$' AND parent IS NOT NULL AND code LIKE parent || '.%')),
    CONSTRAINT taxonomy_node_in_scope_matches_d00 CHECK (in_scope = (code NOT LIKE 'D00%'))
);
CREATE INDEX IF NOT EXISTS taxonomy_node_parent_idx ON {schema}.taxonomy_node (parent);

CREATE OR REPLACE FUNCTION {schema}.taxonomy_node_check_parent_tier() RETURNS trigger AS $$
DECLARE
    ptier TEXT;
BEGIN
    IF NEW.parent IS NOT NULL THEN
        SELECT tier INTO ptier FROM {schema}.taxonomy_node WHERE code = NEW.parent;
        IF ptier IS DISTINCT FROM (CASE NEW.tier WHEN 'topic' THEN 'domain' WHEN 'category' THEN 'topic' WHEN 'subtopic' THEN 'category' END) THEN
            RAISE EXCEPTION 'taxonomy_node %: a % must hang under the tier above it, but parent % is a %', NEW.code, NEW.tier, NEW.parent, ptier;
        END IF;
    END IF;
    RETURN NEW;
END;
$$ LANGUAGE plpgsql;
DROP TRIGGER IF EXISTS taxonomy_node_parent_tier ON {schema}.taxonomy_node;
CREATE TRIGGER taxonomy_node_parent_tier BEFORE INSERT OR UPDATE ON {schema}.taxonomy_node
    FOR EACH ROW EXECUTE FUNCTION {schema}.taxonomy_node_check_parent_tier();

-- ---------------------------------------------------------------- validation / retraining labels (SEPARATE)
-- Never joined into production predictions, mappings or metrics.
CREATE TABLE IF NOT EXISTS {schema}.validation_label (
    source_table  TEXT        NOT NULL,
    article_id    BIGINT      NOT NULL,
    label_source  TEXT        NOT NULL,      -- e.g. chatgpt_v3, human_qa
    label_version TEXT        NOT NULL,
    domain_id     TEXT,
    topic_id      TEXT,
    category_id   TEXT,
    subtopic_id   TEXT,
    annotator     TEXT,
    notes         TEXT,
    labeled_at    TIMESTAMPTZ NOT NULL DEFAULT now(),
    PRIMARY KEY (source_table, article_id, label_source, label_version)
);

-- ---------------------------------------------------------------- orchestration state
CREATE TABLE IF NOT EXISTS {schema}.pipeline_watermark (
    stage      TEXT PRIMARY KEY,
    value      TEXT NOT NULL,
    updated_at TIMESTAMPTZ NOT NULL DEFAULT now()
);

INSERT INTO {schema}.schema_meta (key, value) VALUES ('schema_version', '4')
ON CONFLICT (key) DO UPDATE SET value = EXCLUDED.value, updated_at = now();
