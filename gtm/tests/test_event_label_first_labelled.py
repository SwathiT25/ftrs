from datetime import datetime, timedelta, timezone

import psycopg
import pytest

from tmc import schema
from tmc.events import aggregate

MV = "A0r-test"
T0 = datetime(2026, 10, 1, 12, 0, tzinfo=timezone.utc)


def test_first_labelled_at_rule_is_earliest_in_scope_classification():
    a, b, c = T0, T0 + timedelta(hours=3), T0 + timedelta(days=1)
    assert aggregate.first_labelled_at([(True, b), (True, a), (True, c)]) == a
    assert aggregate.first_labelled_at([(False, a), (True, b)]) == b                  # an earlier OUT-of-scope article does not count
    assert aggregate.first_labelled_at([(False, a)]) is None and aggregate.first_labelled_at([]) is None
    assert aggregate.first_labelled_at([(True, None), (True, c)]) == c               # a missing timestamp is ignored, never treated as earliest


def test_upsert_sets_first_labelled_at_on_insert_and_never_overwrites_it():
    sql = aggregate.UPSERT_SQL
    assert "min(classified_at) FILTER (WHERE in_scope) AS first_labelled_at" in sql
    assert "n_articles, n_in_scope, agreement_share, label_entropy, first_labelled_at)" in sql
    import re
    set_clause = re.split(r"DO UPDATE\s+SET", sql)[1]
    assert "first_labelled_at" not in set_clause                                      # later re-votes cannot move it
    assert "computed_at = now()" in set_clause                                         # while computed_at is the last-recompute time


def _setup(conn, probe):
    schema.apply(conn, probe)
    with conn.cursor() as cur:
        cur.execute(f"INSERT INTO {probe}.run_log (stage, status) VALUES ('classify', 'ok') RETURNING run_id")
        return cur.fetchone()[0]


def _article(conn, probe, run, aid, category, conf, when):
    domain = category[:3]
    with conn.cursor() as cur:
        cur.execute(f"""INSERT INTO {probe}.article_label (source_table, article_id, model_version, url, run_id, category_id, topic_id, domain_id,
                        subtopic_id, category_confidence, category_margin, subtopic_confidence, top3, embedding_source, taxonomy_version,
                        gate_version_at_run, classified_at)
                        VALUES ('t', %s, %s, %s, %s, %s, %s, %s, %s, %s, 0.3, 0.5, '[]'::jsonb, 'opensearch', 'v4.1', 'g0-uncalibrated', %s)""",
                    (aid, MV, f"https://x/{aid}", run, category, category[:7], domain, category + ".S01", conf, when))
        cur.execute(f"INSERT INTO {probe}.article_event_map (source_table, article_id, globaleventid, mentionidentifier, link_kind) VALUES ('t', %s, 1, %s, 'mention')",
                    (aid, f"https://x/{aid}"))


def _label(conn, probe):
    with conn.cursor() as cur:
        cur.execute(f"SELECT category_id, n_articles, n_in_scope, first_labelled_at, computed_at FROM {probe}.event_label WHERE globaleventid = 1")
        return cur.fetchone()


@pytest.mark.live_db
def test_first_labelled_at_semantics_in_the_database(dsn, probe_schema):
    with psycopg.connect(dsn) as conn:
        try:
            run = _setup(conn, probe_schema)
            _article(conn, probe_schema, run, 1, "D00.T01.C01", 0.99, T0)                                 # earliest, but OUT of scope (D00)
            _article(conn, probe_schema, run, 2, "D01.T01.C01", 0.60, T0 + timedelta(hours=5))
            _article(conn, probe_schema, run, 3, "D01.T01.C01", 0.70, T0 + timedelta(hours=9))
            assert aggregate.upsert(conn, probe_schema, [run], MV) == 1
            cat, n_all, n_in, first, computed = _label(conn, probe_schema)
            assert (cat, n_all, n_in) == ("D01.T01.C01", 3, 2)
            assert first == T0 + timedelta(hours=5)                                                          # earliest IN-SCOPE classification

            _article(conn, probe_schema, run, 4, "D02.T04.C01", 0.95, T0 + timedelta(days=2))             # two later articles flip the vote: D02 weighs 0.95+0.95 = 1.90 > D01 1.30
            _article(conn, probe_schema, run, 5, "D02.T04.C01", 0.95, T0 + timedelta(days=2))
            aggregate.upsert(conn, probe_schema, [run], MV)
            cat2, _, n_in2, first2, computed2 = _label(conn, probe_schema)
            assert (cat2, n_in2) == ("D02.T04.C01", 4)                                                        # the label re-voted (1.90 beats 1.30) ...
            assert first2 == first                                                                           # ... but first_labelled_at did not move
            assert computed2 >= computed                                                                     # computed_at is the recompute time

            aggregate.upsert(conn, probe_schema, [run], MV)                                                   # a pure repeat changes nothing
            assert _label(conn, probe_schema)[:4] == (cat2, 5, n_in2, first2)
        finally:
            conn.rollback()


@pytest.mark.live_db
def test_column_is_not_null_with_a_default_after_schema_v4(dsn, probe_schema):
    with psycopg.connect(dsn) as conn:
        try:
            schema.apply(conn, probe_schema)
            with conn.cursor() as cur:
                cur.execute("SELECT is_nullable, column_default FROM information_schema.columns WHERE table_schema = %s AND table_name = 'event_label' AND column_name = 'first_labelled_at'", (probe_schema,))
                nullable, default = cur.fetchone()
                assert nullable == "NO" and "now()" in default                                                # fresh installs enforce it from the start
                cur.execute(f"SELECT value FROM {probe_schema}.schema_meta WHERE key = 'schema_version'")
                assert cur.fetchone()[0] == "4"
                schema.apply(conn, probe_schema)                                                              # idempotent re-apply
        finally:
            conn.rollback()
