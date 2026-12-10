"""Render and apply tmc/sql/schema.sql."""

from pathlib import Path

from config.settings import schema_name

SCHEMA_SQL = Path(__file__).resolve().parent / "sql" / "schema.sql"

# Tables the DDL must produce (used by apply checks and tests).
EXPECTED_TABLES = (
    "schema_meta", "article_label", "gate_config", "article_event_map", "article_gkg_map",
    "event_label", "validation_label", "pipeline_watermark", "run_log", "taxonomy_node",
)
EXPECTED_VIEWS = ("v_article_scoped",)
# Added by schema v5 (tmc/schema_v5.py); apply() creates them after the base DDL.
V5_TABLES = ("inference_config", "inference_config_state", "article_label_revision", "article_content_version", "article_plane_state",
             "legacy_flag", "eligibility_policy", "source_row_digest", "publication_version", "publication_change",
             "rewrite_gate_event", "recovery_event")


def render(schema=None):
    return SCHEMA_SQL.read_text().replace("{schema}", schema or schema_name())


def apply(conn, schema=None, with_v5=True):
    """Run the DDL inside the caller's transaction (caller commits or rolls back). with_v5=False builds the pre-v5 shape (used only to
    rehearse scripts/migrate_v5.py on a staging schema that looks like production)."""
    with conn.cursor() as cur:
        cur.execute(render(schema))
    if with_v5:
        from tmc import schema_v5                                   # additive sidecar tables and eligibility views
        schema_v5.apply_v5(conn, schema or schema_name())


def inventory(conn, schema=None):
    s = schema or schema_name()
    with conn.cursor() as cur:
        cur.execute("""SELECT table_name, table_type FROM information_schema.tables
                       WHERE table_schema = %s ORDER BY 1""", (s,))
        rows = cur.fetchall()
    return {r["table_name"]: r["table_type"] for r in rows}
