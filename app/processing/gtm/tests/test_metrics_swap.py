import psycopg
import pytest

from tmc.metrics import swap
from tmc.metrics.hybrid.hsettings import BUILD_SUFFIX
from tmc.metrics.hybrid.story_key import STORY_FLAGS_SQL


def test_story_key_partitions_by_taxonomy_category_not_cameo_root():
    assert STORY_FLAGS_SQL.count("primary_doc, category_id") == 3 and "eventrootcode" not in STORY_FLAGS_SQL


def test_swap_set_covers_every_metrics_table():
    assert swap.swap_names() == ["m_story_base", "m_geo_hour", "m_event_metrics", "m_geo_metrics", "m_situation_metrics",
                                 "m_event_base", "m_geo_taxonomy_metrics", "m_event_map"]


@pytest.mark.live_db
def test_swap_in_replaces_live_tables_and_renames_indexes(dsn, probe_schema):
    with psycopg.connect(dsn) as conn:
        try:
            with conn.cursor() as cur:
                cur.execute(f"CREATE SCHEMA {probe_schema}")
                for t in swap.swap_names():
                    cur.execute(f"CREATE TABLE {probe_schema}.{t} (id int PRIMARY KEY, v text)")             # previous live build
                    cur.execute(f"INSERT INTO {probe_schema}.{t} VALUES (1, 'old')")
                    cur.execute(f"CREATE TABLE {probe_schema}.{t}{BUILD_SUFFIX} (id int PRIMARY KEY, v text)")
                    cur.execute(f"CREATE INDEX {t}_v_idx{BUILD_SUFFIX} ON {probe_schema}.{t}{BUILD_SUFFIX} (v)")
                    cur.execute(f"INSERT INTO {probe_schema}.{t}{BUILD_SUFFIX} VALUES (2, 'new')")
            done = swap.swap_in(conn, probe_schema)
            assert done == swap.swap_names()
            with conn.cursor() as cur:
                for t in done:
                    cur.execute(f"SELECT v FROM {probe_schema}.{t}")
                    assert cur.fetchall() == [("new",)]
                    cur.execute("SELECT to_regclass(%s)", (f"{probe_schema}.{t}{BUILD_SUFFIX}",))
                    assert cur.fetchone()[0] is None
                cur.execute("SELECT indexname FROM pg_indexes WHERE schemaname = %s", (probe_schema,))
                names = {r[0] for r in cur.fetchall()}
                assert not any(BUILD_SUFFIX in n for n in names) and "m_event_base_v_idx" in names and "m_event_base_pkey" in names
        finally:
            conn.rollback()


@pytest.mark.live_db
def test_swap_refuses_when_a_build_table_is_missing(dsn, probe_schema):
    with psycopg.connect(dsn) as conn:
        try:
            with conn.cursor() as cur:
                cur.execute(f"CREATE SCHEMA {probe_schema}")
                cur.execute(f"CREATE TABLE {probe_schema}.m_story_base{BUILD_SUFFIX} (id int)")
            with pytest.raises(RuntimeError, match="refusing a partial swap"):
                swap.swap_in(conn, probe_schema)
        finally:
            conn.rollback()


def test_event_map_sql_places_each_article_once_per_place():
    from tmc.metrics import event_map
    sql = event_map.build_sql("tmc.m_event_base__build")
    assert "DISTINCT ON (primary_doc, geo_type, featureid)" in sql                       # one row per article and place
    assert "ORDER BY primary_doc, w DESC NULLS LAST, n_mentions DESC NULLS LAST, globaleventid" in sql   # most severe event represents the article
    assert "ADD PRIMARY KEY (primary_doc, loc_key)" in sql
    assert all(f"ON {event_map.EVENT_MAP}" in sql or "__build" in sql for _ in [0]) and sql.count("CREATE INDEX m_event_map_") == 4
    assert "r.actor1geo_type IN ('3', '4')" in sql and "r.actor2geo_type IN ('3', '4')" in sql   # point places only
    assert "%" not in sql                                                                  # psycopg treats a literal % as a placeholder
