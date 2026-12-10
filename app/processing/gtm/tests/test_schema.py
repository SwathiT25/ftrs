import psycopg
import pytest

from tmc import db, schema

# ------------------------------------------------------------------ pure (no database)


def test_render_substitutes_schema():
    sql = schema.render("tmc_x")
    assert "{schema}" not in sql
    assert "CREATE SCHEMA IF NOT EXISTS tmc_x;" in sql


def test_ddl_only_touches_its_own_schema():
    sql = schema.render("tmc_x")
    for src in ("raw.", "hybrid_metrics", "filtered_", "alerts.", "mention_cache"):
        assert src not in sql


def test_validation_labels_not_referenced_by_production_objects():
    sql = schema.render("tmc_x")
    view_body = sql.split("CREATE VIEW tmc_x.v_article_scoped")[1].split(";")[0]
    assert "validation_label" not in view_body


# ------------------------------------------------------------------ live database (always rolled back)
pytestmark_live = pytest.mark.live_db


@pytest.mark.live_db
def test_apply_creates_all_objects_and_is_idempotent(dsn, probe_schema):
    with db.connect(dsn) as conn:
        try:
            schema.apply(conn, probe_schema)
            schema.apply(conn, probe_schema)             # second run must be a no-op, not an error
            inv = schema.inventory(conn, probe_schema)
            for t in schema.EXPECTED_TABLES:
                assert inv.get(t) == "BASE TABLE", t
            for v in schema.EXPECTED_VIEWS:
                assert inv.get(v) == "VIEW", v
            with conn.cursor() as cur:
                cur.execute(f"SELECT count(*) AS n FROM {probe_schema}.gate_config")
                assert cur.fetchone()["n"] == 1          # placeholder gate seeded once only
        finally:
            conn.rollback()


def _insert_label(cur, s, **over):
    cur.execute(f"INSERT INTO {s}.run_log (stage) VALUES ('test') RETURNING run_id")
    row = dict(source_table="scraped_articles", article_id=1, model_version="m", url="http://x/1",
               run_id=cur.fetchone()["run_id"], category_id="D01.T01.C01", topic_id="D01.T01", domain_id="D01",
               subtopic_id="D01.T01.C01.S01", category_confidence=0.9, category_margin=0.5,
               subtopic_confidence=0.8, top3='[{"id":"D01.T01.C01","p":0.9}]', embedding_source="opensearch",
               taxonomy_version="v4.1", gate_version_at_run="g0-uncalibrated")
    row.update(over)
    cols = ",".join(row)
    cur.execute(f"INSERT INTO {s}.article_label ({cols}) VALUES ({','.join(['%s'] * len(row))})", list(row.values()))


@pytest.mark.live_db
def test_predictions_are_immutable(dsn, probe_schema):
    with db.connect(dsn) as conn:
        try:
            schema.apply(conn, probe_schema)
            with conn.cursor() as cur:
                _insert_label(cur, probe_schema)
            for stmt in (f"UPDATE {probe_schema}.article_label SET category_id = 'D02.T01.C01'",
                         f"DELETE FROM {probe_schema}.article_label"):
                with pytest.raises(psycopg.errors.RaiseException, match="append-only"):
                    with conn.transaction(), conn.cursor() as cur:   # savepoint so the txn survives
                        cur.execute(stmt)
            with conn.cursor() as cur:
                cur.execute(f"SELECT count(*) AS n FROM {probe_schema}.article_label")
                assert cur.fetchone()["n"] == 1
        finally:
            conn.rollback()


@pytest.mark.live_db
def test_gate_flag_is_a_view_over_unmodified_predictions(dsn, probe_schema):
    with db.connect(dsn) as conn:
        try:
            schema.apply(conn, probe_schema)
            with conn.cursor() as cur:
                _insert_label(cur, probe_schema, article_id=1)                                   # real category
                _insert_label(cur, probe_schema, article_id=2, category_id="D00.T01.C01",
                              topic_id="D00.T01", domain_id="D00")                               # D00
                _insert_label(cur, probe_schema, article_id=3, category_confidence=0.4,
                              category_margin=0.05)                                              # weak
                cur.execute(f"SELECT article_id, in_scope FROM {probe_schema}.v_article_scoped ORDER BY 1")
                placeholder = {r["article_id"]: r["in_scope"] for r in cur.fetchall()}
                assert placeholder == {1: True, 2: False, 3: True}      # D00 only, no floor yet

                cur.execute(f"UPDATE {probe_schema}.gate_config SET is_active = FALSE")
                cur.execute(f"""INSERT INTO {probe_schema}.gate_config
                                (gate_version, min_confidence, min_margin, is_active)
                                VALUES ('g1', 0.6, 0.2, TRUE)""")
                cur.execute(f"SELECT article_id, in_scope FROM {probe_schema}.v_article_scoped ORDER BY 1")
                tuned = {r["article_id"]: r["in_scope"] for r in cur.fetchall()}
                assert tuned == {1: True, 2: False, 3: False}           # floor now drops the weak one

                cur.execute(f"SELECT count(*) AS n FROM {probe_schema}.article_label")
                assert cur.fetchone()["n"] == 3                         # every prediction still stored
        finally:
            conn.rollback()


def test_view_applies_the_head_d00_rule():
    view_body = schema.render("tmc_x").split("CREATE VIEW tmc_x.v_article_scoped")[1].split(";")[0]
    assert "head_d00_exclude_conf" in view_body


@pytest.mark.live_db
def test_head_d00_rule_is_off_by_default_and_excludes_when_set(dsn, probe_schema):
    with db.connect(dsn) as conn:
        try:
            schema.apply(conn, probe_schema)
            with conn.cursor() as cur:
                _insert_label(cur, probe_schema, article_id=1)                                    # no head recorded
                _insert_label(cur, probe_schema, article_id=2, category_confidence=0.40, category_margin=0.10,
                              head_domain_id="D00", head_domain_conf=0.79)                        # chosen D01, head says D00
                _insert_label(cur, probe_schema, article_id=3, head_domain_id="D00", head_domain_conf=0.50)
                _insert_label(cur, probe_schema, article_id=4, head_domain_id="D01", head_domain_conf=0.95)
                cur.execute(f"SELECT head_d00_exclude_conf FROM {probe_schema}.gate_config WHERE is_active")
                assert cur.fetchone()["head_d00_exclude_conf"] is None      # seeded placeholder keeps old behaviour
                cur.execute(f"SELECT article_id, in_scope FROM {probe_schema}.v_article_scoped ORDER BY 1")
                assert {r["article_id"]: r["in_scope"] for r in cur.fetchall()} == {1: True, 2: True, 3: True, 4: True}

                cur.execute(f"UPDATE {probe_schema}.gate_config SET is_active = FALSE")
                cur.execute(f"""INSERT INTO {probe_schema}.gate_config
                                (gate_version, min_confidence, min_margin, head_d00_exclude_conf, is_active)
                                VALUES ('g1', 0, 0, 0.7, TRUE)""")
                cur.execute(f"SELECT article_id, in_scope FROM {probe_schema}.v_article_scoped ORDER BY 1")
                assert {r["article_id"]: r["in_scope"] for r in cur.fetchall()} == {1: True, 2: False, 3: True, 4: True}

                cur.execute(f"SELECT count(*) AS n FROM {probe_schema}.article_label")
                assert cur.fetchone()["n"] == 4                         # no prediction was changed or dropped
        finally:
            conn.rollback()


@pytest.mark.live_db
def test_only_one_active_gate(dsn, probe_schema):
    with db.connect(dsn) as conn:
        try:
            schema.apply(conn, probe_schema)
            with pytest.raises(psycopg.errors.UniqueViolation):
                with conn.transaction(), conn.cursor() as cur:
                    cur.execute(f"""INSERT INTO {probe_schema}.gate_config
                                    (gate_version, min_confidence, min_margin, is_active)
                                    VALUES ('g2', 0.5, 0.1, TRUE)""")
        finally:
            conn.rollback()


@pytest.mark.live_db
def test_validation_label_is_separate_and_unreferenced(dsn, probe_schema):
    with db.connect(dsn) as conn:
        try:
            schema.apply(conn, probe_schema)
            with conn.cursor() as cur:
                cur.execute("""
                    SELECT count(*) AS n FROM pg_depend d
                    JOIN pg_rewrite r ON r.oid = d.objid
                    WHERE d.refobjid = to_regclass(%s)""", (f"{probe_schema}.validation_label",))
                assert cur.fetchone()["n"] == 0      # no view/rule depends on the validation labels
                cur.execute("""
                    SELECT count(*) AS n FROM pg_constraint
                    WHERE contype = 'f' AND (conrelid = to_regclass(%s) OR confrelid = to_regclass(%s))""",
                            (f"{probe_schema}.validation_label",) * 2)
                assert cur.fetchone()["n"] == 0      # no foreign keys either direction
        finally:
            conn.rollback()


@pytest.mark.live_db
def test_nothing_left_behind(dsn, probe_schema):
    with db.connect(dsn) as conn:
        schema.apply(conn, probe_schema)
        conn.rollback()
    row = db.fetch_one(dsn, "SELECT to_regnamespace(%s) IS NOT NULL AS e", (probe_schema,))
    assert row["e"] is False


@pytest.mark.live_db
@pytest.mark.parametrize("src,ok", [("opensearch", True), ("8192_fallback", True), ("fresh", False),
                                    ("index", False), ("remote", False)])
def test_embedding_source_values(dsn, probe_schema, src, ok):
    with db.connect(dsn) as conn:
        try:
            schema.apply(conn, probe_schema)
            with conn.cursor() as cur:
                if ok:
                    _insert_label(cur, probe_schema, embedding_source=src)
                else:
                    with pytest.raises(psycopg.errors.CheckViolation), conn.transaction():
                        _insert_label(cur, probe_schema, embedding_source=src)
        finally:
            conn.rollback()


@pytest.mark.live_db
def test_prediction_needs_a_logged_run_and_known_gate(dsn, probe_schema):
    with db.connect(dsn) as conn:
        try:
            schema.apply(conn, probe_schema)
            with conn.cursor() as cur:
                for over in (dict(gate_version_at_run="g-unknown"),):
                    with pytest.raises(psycopg.errors.ForeignKeyViolation), conn.transaction():
                        _insert_label(cur, probe_schema, **over)
                with pytest.raises(psycopg.errors.ForeignKeyViolation), conn.transaction():
                    cur.execute(f"""INSERT INTO {probe_schema}.article_label (source_table, article_id, model_version,
                        url, run_id, category_id, topic_id, domain_id, subtopic_id, category_confidence,
                        category_margin, subtopic_confidence, top3, embedding_source, taxonomy_version,
                        gate_version_at_run) VALUES ('s', 9, 'm', 'u', 999999999, 'D01.T01.C01', 'D01.T01', 'D01',
                        'D01.T01.C01.S01', 0.9, 0.5, 0.8, '[]', 'opensearch', 'v4.1', 'g0-uncalibrated')""")
        finally:
            conn.rollback()
