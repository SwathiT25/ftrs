"""Schema v5: sidecar tables (tmc/sql/schema_v5.sql) and the views that decide which label is eligible downstream.

article_label's primary key and indexes are never touched. The views are generated (not static SQL) because
  * the physical column order of the live article_label differs from CREATE TABLE order (v1->v2 added columns at the end),
    and v_article_scoped must keep its existing columns first and in the same order, and
  * the in_scope expression is whatever the CURRENT live v_article_scoped uses (it changes when a gate rule is activated),
    so it is read from the live view definition instead of being copied.
"""

import re
from pathlib import Path

from config.settings import schema_name

V5_SQL = Path(__file__).resolve().parent / "sql" / "schema_v5.sql"
LEGACY_CONFIG_ID = "legacy-A0r-stored-v1"
FP_COLUMNS = ("classification_input_hash", "inference_config_id", "embedding_provenance")
NEW_TABLES = (
    "inference_config", "inference_config_state", "article_label_revision", "article_content_version", "article_plane_state",
    "legacy_flag", "eligibility_policy", "source_row_digest", "publication_version", "publication_change",
    "rewrite_gate_event", "recovery_event",
)
NEW_VIEWS = (
    "v_article_label_all", "v_article_current_input", "v_article_plane_current", "v_inference_config_current",
    "v_legacy_policy_ok", "v_article_label_base_judged", "v_article_label_revision_judged", "v_article_revision_eligible",
    "v_article_label_current", "v_article_label_validity", "v_recovery_state",
)
APPEND_ONLY = ("article_label_revision", "article_content_version", "article_plane_state", "legacy_flag", "eligibility_policy",
               "publication_version", "publication_change", "rewrite_gate_event", "recovery_event")
ELIGIBLE = ("verified_current", "legacy_heuristic")
TAIL_COLUMNS = FP_COLUMNS + ("label_source", "validity")          # appended after the original 29 columns of v_article_scoped


def _v(row, key):
    """first column of a row from either a dict_row or a tuple cursor"""
    return row[key] if isinstance(row, dict) else row[0]


def render_ddl(schema=None):
    return V5_SQL.read_text().replace("{schema}", schema or schema_name())


def label_columns(conn, schema):
    """article_label columns in PHYSICAL order, without the v5 fingerprint columns"""
    with conn.cursor() as cur:
        cur.execute("""SELECT a.attname FROM pg_attribute a WHERE a.attrelid = %s::regclass AND a.attnum > 0 AND NOT a.attisdropped
                       ORDER BY a.attnum""", (f"{schema}.article_label",))
        cols = [_v(r, "attname") for r in cur.fetchall()]
    return [c for c in cols if c not in FP_COLUMNS]


def scoped_view_columns(conn, schema):
    """names of the ORIGINAL v_article_scoped columns (up to and including in_scope), in order"""
    with conn.cursor() as cur:
        cur.execute("""SELECT a.attname FROM pg_attribute a WHERE a.attrelid = %s::regclass AND a.attnum > 0 AND NOT a.attisdropped
                       ORDER BY a.attnum""", (f"{schema}.v_article_scoped",))
        cols = [_v(r, "attname") for r in cur.fetchall()]
    if "in_scope" not in cols:
        raise RuntimeError("live v_article_scoped has no in_scope column")
    return cols[:cols.index("in_scope") + 1]


_IN_SCOPE = re.compile(r",\s*(\(.*\))\s+AS in_scope\b", re.S)


def in_scope_expression(conn, schema):
    """the in_scope expression of the live v_article_scoped (aliases l = label, g = gate_config); also saves the pre-v5
    view definition once, for rollback"""
    with conn.cursor() as cur:
        cur.execute("SELECT pg_get_viewdef(%s::regclass) AS d", (f"{schema}.v_article_scoped",))
        d = _v(cur.fetchone(), "d")
        if f"{schema}.article_label l" in d or "article_label l" in d:        # still the base (pre-v5) shape: keep a rollback copy
            cur.execute(f"INSERT INTO {schema}.schema_meta (key, value) VALUES ('v5_saved_view_def_v_article_scoped', %s) "
                        f"ON CONFLICT (key) DO NOTHING", (d,))
    m = _IN_SCOPE.search(d)
    if not m:
        raise RuntimeError("could not extract the in_scope expression from the live v_article_scoped definition")
    return m.group(1)


def _sel(alias, cols):
    return ", ".join(f"{alias}.{c}" for c in cols)


def scoped_target_columns(label_cols):
    return list(label_cols) + ["gate_version", "in_scope"] + list(TAIL_COLUMNS)


def views_sql(schema, label_cols, in_scope_expr):
    s = schema
    base_cols = _sel("b", label_cols) + ", " + _sel("b", FP_COLUMNS)
    rev_cols = _sel("r", label_cols) + ", " + _sel("r", FP_COLUMNS)
    plain = ", ".join(list(label_cols) + list(FP_COLUMNS) + ["label_source", "validity"])
    plain_b = ", ".join("b." + c for c in list(label_cols) + list(FP_COLUMNS) + ["label_source", "validity"])
    legacy = LEGACY_CONFIG_ID

    def judged(alias, table, kind):
        cols = base_cols if alias == "b" else rev_cols
        # a base label with no observation is unchanged since classification; a revision exists only for an observed changed input,
        # so a revision with no matching observation is never current (fail closed)
        fp_stale = (f"cur.state IS NOT NULL AND cur.classification_input_hash IS DISTINCT FROM {alias}.classification_input_hash" if alias == "b"
                    else f"cur.state IS NULL OR cur.classification_input_hash IS DISTINCT FROM {alias}.classification_input_hash")
        fingerprinted = f"""
        CASE WHEN {fp_stale} THEN 'stale'
             WHEN NOT EXISTS (SELECT 1 FROM {s}.v_inference_config_current c WHERE c.model_version = {alias}.model_version
                                AND c.config_id = {alias}.inference_config_id AND c.role IN ('active', 'compatible')) THEN 'config_stale'
             ELSE 'verified_current' END"""
        legacy_case = f"""
        CASE WHEN cur.state IS NOT NULL AND cur.body_hash IS DISTINCT FROM {alias}.content_hash THEN 'stale'
             WHEN EXISTS (SELECT 1 FROM {s}.v_inference_config_current c WHERE c.model_version = {alias}.model_version
                            AND c.config_id = '{legacy}' AND c.role = 'retired') THEN 'config_stale'
             WHEN f.article_id IS NOT NULL AND NOT (SELECT ok FROM {s}.v_legacy_policy_ok) THEN 'legacy_policy_excluded'
             ELSE 'legacy_heuristic' END"""
        validity = f"""CASE WHEN pl.status = 'conflict' THEN 'plane_conflict'
                    WHEN cur.state = 'source_missing' THEN 'source_missing'
                    WHEN {alias}.classification_input_hash IS NOT NULL THEN {fingerprinted}
                    ELSE {legacy_case} END"""
        return f"""
CREATE OR REPLACE VIEW {s}.{kind} AS
SELECT {cols}, '{'base' if alias == 'b' else 'revision'}'::text AS label_source, {validity} AS validity
  FROM {s}.{table} {alias}
  LEFT JOIN {s}.v_article_current_input cur ON cur.source_table = {alias}.source_table AND cur.article_id = {alias}.article_id
  LEFT JOIN {s}.v_article_plane_current pl ON pl.source_table = {alias}.source_table AND pl.article_id = {alias}.article_id
  LEFT JOIN {s}.legacy_flag f ON f.source_table = {alias}.source_table AND f.article_id = {alias}.article_id
                              AND f.model_version = {alias}.model_version;"""

    scoped_select = ", ".join([f"l.{c}" for c in label_cols] + ["g.gate_version", f"{in_scope_expr} AS in_scope"]
                              + [f"l.{c}" for c in TAIL_COLUMNS])
    return f"""
CREATE OR REPLACE VIEW {s}.v_article_label_all AS
SELECT {base_cols}, 'base'::text AS label_source FROM {s}.article_label b
UNION ALL
SELECT {rev_cols}, 'revision'::text AS label_source FROM {s}.article_label_revision r;

CREATE OR REPLACE VIEW {s}.v_article_current_input AS
SELECT DISTINCT ON (source_table, article_id) *
  FROM {s}.article_content_version
 ORDER BY source_table, article_id, snapshot_xmax DESC, obs_id DESC;

CREATE OR REPLACE VIEW {s}.v_article_plane_current AS
SELECT DISTINCT ON (source_table, article_id) *
  FROM {s}.article_plane_state
 ORDER BY source_table, article_id, checked_at DESC, plane_id DESC;

CREATE OR REPLACE VIEW {s}.v_inference_config_current AS
SELECT DISTINCT ON (model_version, config_id) model_version, config_id, role
  FROM {s}.inference_config_state
 ORDER BY model_version, config_id, seq DESC;

CREATE OR REPLACE VIEW {s}.v_legacy_policy_ok AS
SELECT coalesce((SELECT p.status = 'approved' AND p.choice = 'A' AND p.valid_until > now()
                        AND p.evaluated_at > now() - interval '8 days'
                   FROM {s}.eligibility_policy p WHERE p.policy_name = 'legacy_same_body_flagged'
                  ORDER BY p.seq DESC LIMIT 1), FALSE) AS ok;
{judged('b', 'article_label', 'v_article_label_base_judged')}
{judged('r', 'article_label_revision', 'v_article_label_revision_judged')}

CREATE OR REPLACE VIEW {s}.v_article_revision_eligible AS
SELECT {plain} FROM (
    SELECT j.*, row_number() OVER (PARTITION BY j.source_table, j.article_id, j.model_version
                                   ORDER BY (c.role = 'active') DESC, j.classified_at DESC, j.inference_config_id) AS rn
      FROM {s}.v_article_label_revision_judged j
      JOIN {s}.v_inference_config_current c ON c.model_version = j.model_version AND c.config_id = j.inference_config_id
     WHERE j.validity = 'verified_current') x
 WHERE rn = 1;

-- an anti-join written as LEFT JOIN ... IS NULL: the revision view is evaluated ONCE (hash anti join). The earlier NOT EXISTS was planned as a per-row
-- sub-plan over every base label: 199 s at production scale instead of about 25 s.
CREATE OR REPLACE VIEW {s}.v_article_label_current AS
SELECT {plain_b} FROM {s}.v_article_label_base_judged b
  LEFT JOIN (SELECT DISTINCT source_table, article_id, model_version FROM {s}.v_article_revision_eligible) r
         ON r.source_table = b.source_table AND r.article_id = b.article_id AND r.model_version = b.model_version
 WHERE b.validity IN ('verified_current', 'legacy_heuristic') AND r.article_id IS NULL
UNION ALL
SELECT {plain} FROM {s}.v_article_revision_eligible;

CREATE OR REPLACE VIEW {s}.v_article_label_validity AS
SELECT {plain} FROM {s}.v_article_label_base_judged
UNION ALL
SELECT {plain} FROM {s}.v_article_label_revision_judged;

CREATE OR REPLACE VIEW {s}.v_recovery_state AS
SELECT DISTINCT ON (run_id) run_id, to_state AS state, check_name, check_result, at
  FROM {s}.recovery_event ORDER BY run_id, seq DESC;

CREATE OR REPLACE VIEW {s}.v_article_scoped AS
SELECT {scoped_select}
  FROM {s}.v_article_label_current l
 CROSS JOIN {s}.gate_config g
 WHERE g.is_active;
"""


def _view_columns(conn, schema, view):
    with conn.cursor() as cur:
        cur.execute("""SELECT a.attname FROM pg_attribute a WHERE a.attrelid = %s::regclass AND a.attnum > 0 AND NOT a.attisdropped
                       ORDER BY a.attnum""", (f"{schema}.{view}",))
        return [_v(r, "attname") for r in cur.fetchall()]


def apply_v5(conn, schema=None, with_views=True, allow_drop_scoped_view=True):
    """Additive DDL + views in the caller's transaction (caller commits or rolls back). Idempotent.

    v_article_scoped keeps its existing columns first. If the existing view's columns are a prefix of the target list
    (the production case) it is replaced in place with CREATE OR REPLACE. Otherwise (a fresh or probe schema whose base DDL
    just recreated the view with l.*) it is dropped and recreated; migrate_v5 passes allow_drop_scoped_view=False so a live
    schema can never be dropped by accident."""
    s = schema or schema_name()
    with conn.cursor() as cur:
        cur.execute("SET LOCAL lock_timeout = '20s'")
    expr = in_scope_expression(conn, s)
    with conn.cursor() as cur:
        cur.execute(render_ddl(s))
    info = dict(view_replaced="skipped")
    if with_views:
        label_cols = label_columns(conn, s)
        target = scoped_target_columns(label_cols)
        existing = _view_columns(conn, s, "v_article_scoped")
        in_place = existing == target[:len(existing)]
        with conn.cursor() as cur:
            if not in_place:
                if not allow_drop_scoped_view:
                    raise RuntimeError(f"v_article_scoped columns {existing} are not a prefix of {target}; refusing to drop a live view")
                cur.execute(f"DROP VIEW IF EXISTS {s}.v_article_scoped")
            cur.execute(views_sql(s, label_cols, expr))
        info = dict(view_replaced="in_place" if in_place else "dropped_and_recreated", label_columns=len(label_cols),
                    target_columns=len(target))
    return info


def seed_legacy_config(conn, schema, model_version, decided_by="migrate_v5"):
    """the pseudo-config every legacy (fingerprint-less) label is judged against; compatible while the model version is active"""
    with conn.cursor() as cur:
        cur.execute(f"""INSERT INTO {schema}.inference_config (config_id, model_version, spec)
                        VALUES (%s, %s, '{{"kind": "legacy", "note": "stored OpenSearch vector, frozen A0r heads, pre-v5 labels"}}'::jsonb)
                        ON CONFLICT (config_id) DO NOTHING""", (LEGACY_CONFIG_ID, model_version))
        cur.execute(f"""INSERT INTO {schema}.inference_config_state (model_version, config_id, role, decided_by, note)
                        SELECT %s, %s, 'compatible', %s, 'legacy labels are judged against this pseudo-config'
                         WHERE NOT EXISTS (SELECT 1 FROM {schema}.inference_config_state WHERE model_version = %s AND config_id = %s)""",
                    (model_version, LEGACY_CONFIG_ID, decided_by, model_version, LEGACY_CONFIG_ID))
