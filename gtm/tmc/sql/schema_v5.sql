-- Schema v5 (additive). {schema} is substituted (validated identifier) by tmc/schema_v5.py. Idempotent.
--
-- Design rules
--   * article_label keeps its primary key and every index. It only gains three NULLABLE columns (catalog-only change).
--   * New labels for a changed input version go to article_label_revision (same columns + fingerprint), never over an
--     existing row. Every sidecar table is append-only (UPDATE/DELETE rejected by trigger).
--   * What is eligible downstream is decided by the views created in tmc/schema_v5.py (v_article_label_current,
--     v_article_scoped), not stored on any label.
--
-- Phase M1 (additive objects, one transaction)

CREATE OR REPLACE FUNCTION {schema}.forbid_sidecar_mutation() RETURNS trigger AS $$
BEGIN
    RAISE EXCEPTION '{schema}.% is append-only; % rejected', TG_TABLE_NAME, TG_OP;
END;
$$ LANGUAGE plpgsql;

ALTER TABLE {schema}.article_label
    ADD COLUMN IF NOT EXISTS classification_input_hash TEXT,
    ADD COLUMN IF NOT EXISTS inference_config_id       TEXT,
    ADD COLUMN IF NOT EXISTS embedding_provenance      JSONB;

-- ---------------------------------------------------------------- inference configuration registry
CREATE TABLE IF NOT EXISTS {schema}.inference_config (
    config_id     TEXT PRIMARY KEY,
    model_version TEXT        NOT NULL,
    spec          JSONB       NOT NULL,
    created_at    TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE TABLE IF NOT EXISTS {schema}.inference_config_state (
    seq           BIGSERIAL PRIMARY KEY,
    model_version TEXT        NOT NULL,
    config_id     TEXT        NOT NULL REFERENCES {schema}.inference_config (config_id),
    role          TEXT        NOT NULL CHECK (role IN ('active', 'compatible', 'retired')),
    decided_by    TEXT        NOT NULL,
    decided_at    TIMESTAMPTZ NOT NULL DEFAULT now(),
    note          TEXT
);
CREATE INDEX IF NOT EXISTS inference_config_state_idx ON {schema}.inference_config_state (model_version, config_id, seq DESC);

-- ---------------------------------------------------------------- versioned labels (sidecar of article_label)
CREATE TABLE IF NOT EXISTS {schema}.article_label_revision (LIKE {schema}.article_label INCLUDING DEFAULTS);
ALTER TABLE {schema}.article_label_revision
    ALTER COLUMN classification_input_hash SET NOT NULL,
    ALTER COLUMN inference_config_id       SET NOT NULL,
    ALTER COLUMN embedding_provenance      SET NOT NULL;
DO $$
BEGIN
    IF NOT EXISTS (SELECT 1 FROM pg_constraint WHERE conrelid = '{schema}.article_label_revision'::regclass AND contype = 'p') THEN
        ALTER TABLE {schema}.article_label_revision
            ADD CONSTRAINT article_label_revision_pkey
            PRIMARY KEY (source_table, article_id, model_version, classification_input_hash, inference_config_id);
        ALTER TABLE {schema}.article_label_revision
            ADD CONSTRAINT article_label_revision_run_fk FOREIGN KEY (run_id) REFERENCES {schema}.run_log (run_id);
        ALTER TABLE {schema}.article_label_revision
            ADD CONSTRAINT article_label_revision_gate_fk FOREIGN KEY (gate_version_at_run) REFERENCES {schema}.gate_config (gate_version);
        ALTER TABLE {schema}.article_label_revision
            ADD CONSTRAINT article_label_revision_embedding_source_check CHECK (embedding_source IN ('opensearch', '8192_fallback'));
    END IF;
END $$;
CREATE INDEX IF NOT EXISTS article_label_revision_run_idx ON {schema}.article_label_revision (run_id);
CREATE INDEX IF NOT EXISTS article_label_revision_key_idx ON {schema}.article_label_revision (source_table, article_id, model_version);
DROP TRIGGER IF EXISTS article_label_revision_immutable ON {schema}.article_label_revision;
CREATE TRIGGER article_label_revision_immutable BEFORE UPDATE OR DELETE ON {schema}.article_label_revision
    FOR EACH ROW EXECUTE FUNCTION {schema}.forbid_sidecar_mutation();

-- ---------------------------------------------------------------- observations of the SOURCE row (Postgres plane)
-- One row = "at snapshot S the source row of this article looked like this". The current observation of an article is the
-- one with the greatest snapshot_xmax (a monotone clock), so it never depends on commit order.
CREATE TABLE IF NOT EXISTS {schema}.article_content_version (
    obs_id                    BIGSERIAL PRIMARY KEY,
    source_table              TEXT        NOT NULL,
    article_id                BIGINT      NOT NULL,
    state                     TEXT        NOT NULL CHECK (state IN ('present', 'source_missing')),
    body_hash                 TEXT,
    title_hash                TEXT,
    classification_input_hash TEXT,
    src_version               TIMESTAMPTZ,
    src_xmin                  TEXT,
    src_ctid                  TEXT,
    snapshot                  TEXT        NOT NULL,
    snapshot_xmax             BIGINT      NOT NULL,
    source                    TEXT        NOT NULL,
    observed_by_run           BIGINT,
    observed_at               TIMESTAMPTZ NOT NULL DEFAULT now(),
    CONSTRAINT article_content_version_present_has_hashes CHECK
        (state <> 'present' OR (body_hash IS NOT NULL AND title_hash IS NOT NULL AND classification_input_hash IS NOT NULL))
);
CREATE UNIQUE INDEX IF NOT EXISTS article_content_version_uq ON {schema}.article_content_version
    (source_table, article_id, snapshot_xmax, state, coalesce(body_hash, ''), coalesce(title_hash, ''));
CREATE INDEX IF NOT EXISTS article_content_version_cur_idx ON {schema}.article_content_version
    (source_table, article_id, snapshot_xmax DESC, obs_id DESC);
DROP TRIGGER IF EXISTS article_content_version_immutable ON {schema}.article_content_version;
CREATE TRIGGER article_content_version_immutable BEFORE UPDATE OR DELETE ON {schema}.article_content_version
    FOR EACH ROW EXECUTE FUNCTION {schema}.forbid_sidecar_mutation();

-- ---------------------------------------------------------------- OpenSearch-vs-Postgres parity state (plane conflicts)
CREATE TABLE IF NOT EXISTS {schema}.article_plane_state (
    plane_id        BIGSERIAL PRIMARY KEY,
    source_table    TEXT        NOT NULL,
    article_id      BIGINT      NOT NULL,
    status          TEXT        NOT NULL CHECK (status IN ('ok', 'conflict')),
    pg_body_hash    TEXT,
    pg_title_hash   TEXT,
    os_content_hash TEXT,
    os_title_hash   TEXT,
    os_index        TEXT,
    os_ingested_at  TIMESTAMPTZ,
    os_ingest_version TEXT,
    checked_at      TIMESTAMPTZ NOT NULL,
    recorded_at     TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS article_plane_state_cur_idx ON {schema}.article_plane_state
    (source_table, article_id, checked_at DESC, plane_id DESC);
DROP TRIGGER IF EXISTS article_plane_state_immutable ON {schema}.article_plane_state;
CREATE TRIGGER article_plane_state_immutable BEFORE UPDATE OR DELETE ON {schema}.article_plane_state
    FOR EACH ROW EXECUTE FUNCTION {schema}.forbid_sidecar_mutation();

-- ---------------------------------------------------------------- legacy policy (decision recorded, evidence, fail-safes)
CREATE TABLE IF NOT EXISTS {schema}.legacy_flag (
    source_table   TEXT        NOT NULL,
    article_id     BIGINT      NOT NULL,
    model_version  TEXT        NOT NULL,
    version_signal TIMESTAMPTZ,
    classified_at  TIMESTAMPTZ NOT NULL,
    flagged_at     TIMESTAMPTZ NOT NULL DEFAULT now(),
    PRIMARY KEY (source_table, article_id, model_version)
);
DROP TRIGGER IF EXISTS legacy_flag_immutable ON {schema}.legacy_flag;
CREATE TRIGGER legacy_flag_immutable BEFORE UPDATE OR DELETE ON {schema}.legacy_flag
    FOR EACH ROW EXECUTE FUNCTION {schema}.forbid_sidecar_mutation();

CREATE TABLE IF NOT EXISTS {schema}.eligibility_policy (
    seq            BIGSERIAL PRIMARY KEY,
    policy_name    TEXT        NOT NULL,
    choice         TEXT        NOT NULL,
    status         TEXT        NOT NULL CHECK (status IN ('approved', 'reapproval_required')),
    approved_by    TEXT,
    approved_at    TIMESTAMPTZ,
    valid_until    TIMESTAMPTZ NOT NULL,
    evaluated_at   TIMESTAMPTZ NOT NULL,
    evidence       JSONB       NOT NULL DEFAULT '{}'::jsonb,
    trigger_values JSONB       NOT NULL DEFAULT '{}'::jsonb,
    reason         TEXT,
    decided_at     TIMESTAMPTZ NOT NULL DEFAULT now(),
    CONSTRAINT eligibility_policy_approved_has_approver CHECK (status <> 'approved' OR (approved_by IS NOT NULL AND approved_at IS NOT NULL))
);
CREATE INDEX IF NOT EXISTS eligibility_policy_idx ON {schema}.eligibility_policy (policy_name, seq DESC);
DROP TRIGGER IF EXISTS eligibility_policy_immutable ON {schema}.eligibility_policy;
CREATE TRIGGER eligibility_policy_immutable BEFORE UPDATE OR DELETE ON {schema}.eligibility_policy
    FOR EACH ROW EXECUTE FUNCTION {schema}.forbid_sidecar_mutation();

-- ---------------------------------------------------------------- freshness windows (the checkpoint of the source-plane pass)
CREATE TABLE IF NOT EXISTS {schema}.source_row_digest (
    source_table  TEXT        NOT NULL,
    window_id     BIGINT      NOT NULL,
    n_rows        INTEGER     NOT NULL,
    digest        TEXT        NOT NULL,
    snapshot      TEXT        NOT NULL,
    snapshot_xmax BIGINT      NOT NULL,
    verified_at   TIMESTAMPTZ NOT NULL DEFAULT now(),
    attempt       INTEGER     NOT NULL DEFAULT 1,
    PRIMARY KEY (source_table, window_id)
);

-- ---------------------------------------------------------------- publication protocol
CREATE TABLE IF NOT EXISTS {schema}.publication_version (
    version_id          BIGSERIAL PRIMARY KEY,
    build_id            TEXT        NOT NULL,
    status              TEXT        NOT NULL CHECK (status IN ('building', 'published', 'rolled_back')),
    snapshot            TEXT,
    snapshot_xmax       BIGINT,
    digest_vector_hash  TEXT,
    n_eligible          BIGINT,
    n_changed_during_build INTEGER,
    budget              INTEGER,
    detail              JSONB       NOT NULL DEFAULT '{}'::jsonb,
    created_at          TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS publication_version_build_idx ON {schema}.publication_version (build_id, version_id);
DROP TRIGGER IF EXISTS publication_version_immutable ON {schema}.publication_version;
CREATE TRIGGER publication_version_immutable BEFORE UPDATE OR DELETE ON {schema}.publication_version
    FOR EACH ROW EXECUTE FUNCTION {schema}.forbid_sidecar_mutation();
CREATE TABLE IF NOT EXISTS {schema}.publication_change (
    change_id    BIGSERIAL PRIMARY KEY,
    version_id   BIGINT      NOT NULL REFERENCES {schema}.publication_version (version_id),
    phase        TEXT        NOT NULL CHECK (phase IN ('during_build', 'post_publish')),
    source_table TEXT        NOT NULL,
    article_id   BIGINT      NOT NULL,
    detected_at  TIMESTAMPTZ NOT NULL DEFAULT now(),
    detail       JSONB       NOT NULL DEFAULT '{}'::jsonb
);
DROP TRIGGER IF EXISTS publication_change_immutable ON {schema}.publication_change;
CREATE TRIGGER publication_change_immutable BEFORE UPDATE OR DELETE ON {schema}.publication_change
    FOR EACH ROW EXECUTE FUNCTION {schema}.forbid_sidecar_mutation();

-- ---------------------------------------------------------------- rewrite-wave awareness events and recovery state machine
CREATE TABLE IF NOT EXISTS {schema}.rewrite_gate_event (
    seq    BIGSERIAL PRIMARY KEY,
    at     TIMESTAMPTZ NOT NULL DEFAULT now(),
    kind   TEXT        NOT NULL,
    detail JSONB       NOT NULL DEFAULT '{}'::jsonb
);
DROP TRIGGER IF EXISTS rewrite_gate_event_immutable ON {schema}.rewrite_gate_event;
CREATE TRIGGER rewrite_gate_event_immutable BEFORE UPDATE OR DELETE ON {schema}.rewrite_gate_event
    FOR EACH ROW EXECUTE FUNCTION {schema}.forbid_sidecar_mutation();

CREATE TABLE IF NOT EXISTS {schema}.recovery_event (
    seq          BIGSERIAL PRIMARY KEY,
    run_id       BIGINT      NOT NULL,
    from_state   TEXT,
    to_state     TEXT        NOT NULL CHECK (to_state IN ('HALTED', 'QA_VALIDATED', 'CONTENT_VERSIONS_RESOLVED', 'EVENTS_REFRESHED',
                                                         'MAPPING_VALIDATED', 'METRICS_BUILT', 'COMPLETE')),
    check_name   TEXT        NOT NULL,
    check_result JSONB       NOT NULL DEFAULT '{}'::jsonb,
    at           TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS recovery_event_run_idx ON {schema}.recovery_event (run_id, seq DESC);
DROP TRIGGER IF EXISTS recovery_event_immutable ON {schema}.recovery_event;
CREATE TRIGGER recovery_event_immutable BEFORE UPDATE OR DELETE ON {schema}.recovery_event
    FOR EACH ROW EXECUTE FUNCTION {schema}.forbid_sidecar_mutation();

INSERT INTO {schema}.schema_meta (key, value) VALUES ('schema_v5_objects', 'present')
ON CONFLICT (key) DO UPDATE SET value = EXCLUDED.value, updated_at = now();
