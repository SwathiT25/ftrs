import psycopg
import pytest

from tmc import schema
from tmc.metrics import taxonomy

MV = "A0r-test"


def test_sql_carries_the_new_fields_and_the_honest_label_names():
    sql = taxonomy.event_base_sql()
    for frag in ("b.observation_hours", "b.is_censored_24h", "b.cas_doc", "el.first_labelled_at AS labelled_at",
                 "b.label_agreement,", "AS label_support_articles", "AS label_confidence", "AS n_articles"):
        assert frag in sql, frag
    assert "el.gate_version = (SELECT gate_version FROM tmc.gate_config WHERE is_active)" in sql and "'A0r-frozen-bge-m3-linear-5seed'" in sql
    assert "%" not in sql                                                         # psycopg would read a literal percent sign as a placeholder
    # the legacy names must be documented as vote statistics, never as classifier output
    assert "NOT a classifier probability" in sql and "LEGACY NAME of label_agreement" in sql and "NOT classifier provenance" in sql


def test_index_names_follow_the_table_so_the_swap_rename_still_works():
    sql = taxonomy.event_base_sql(target="x.m_event_base__build")
    names = [l.split()[2] for l in sql.splitlines() if l.startswith("CREATE INDEX")]
    assert names and all("__build" in n for n in names)
    assert [n.replace("__build", "") for n in names] == ["m_event_base_country_idx", "m_event_base_category_idx", "m_event_base_hour_idx"]


STORY_COLS = """globaleventid bigint primary key, dateadded_ts timestamptz, hour_bucket timestamptz, event_day date, countrycode text, adm1code text, loc_key text,
 featureid text, fullname text, lat real, lon real, is_point_location boolean, geo_type text, actor1code text, actor2code text, eventcode text,
 eventrootcode text, quadclass smallint, goldsteinscale real, domain_id text, topic_id text, category_id text, label_agreement real,
 label_in_scope_articles integer, n_mentions integer, n_sources integer, tone_mean real, primary_doc text, observation_hours real,
 is_censored_24h boolean, cas_doc text, cas_kill integer, cas_wound integer, cas_arrest integer, cas_affect integer,
 story_ok_country boolean, story_ok_adm1 boolean, story_ok_loc boolean"""
METRIC_COLS = "globaleventid bigint primary key, w_pre_dedup real, severity_tier text, severity_band text, half_life_hours real, decay_state text"


def _story(gid, hours, cas=None, doc=None, agree=0.8, support=3):
    kill, wound = cas if cas else (None, None)
    return (gid, "2026-10-09 10:00+00", "2026-10-09 10:00+00", "2026-10-09", "IN", "INA1", f"3|{gid}", str(gid), "Delhi", 28.6, 77.2, True, "3",
            "A1", "A2", "190", "19", 4, -8.0, "D01", "D01.T06", "D01.T06.C02", agree, support, 12, 5, -2.5, f"https://doc/{gid}", hours, hours < 24, doc,
            kill, wound, None, None, True, True, True)


def _fixture(conn, probe):
    schema.apply(conn, probe)
    with conn.cursor() as cur:
        cur.execute(f"CREATE TABLE {probe}.st ({STORY_COLS})")
        cur.execute(f"CREATE TABLE {probe}.mt ({METRIC_COLS})")
        marks = ",".join(["%s"] * 38)
        rows = [_story(1, 5.5, cas=(3, 7), doc="https://gkg/1"),     # casualty reading + its document
                _story(2, 100.0),                                    # no casualty reading -> cas_doc NULL
                _story(3, 23.9, agree=1.0, support=1)]               # censored (< 24 h), no event_metrics row, event_label row present
        for r in rows:
            cur.execute(f"INSERT INTO {probe}.st VALUES ({marks})", r)
        cur.execute(f"INSERT INTO {probe}.mt VALUES (1, 0.7, 'A', 'red', 6.0, 'decaying'), (2, 0.2, 'B', 'green', NULL, NULL)")
        for gid, t in ((1, "2026-10-09 11:00+00"), (2, "2026-10-09 12:00+00"), (3, "2026-10-09 13:00+00")):
            cur.execute(f"""INSERT INTO {probe}.event_label (globaleventid, model_version, gate_version, category_id, topic_id, domain_id, n_articles, n_in_scope,
                            agreement_share, label_entropy, first_labelled_at) VALUES (%s, %s, 'g0-uncalibrated', 'D01.T06.C02', 'D01.T06', 'D01', 4, 3, 0.8, 0.4, %s)""",
                        (gid, MV, t))


def _sql(probe, target):
    return taxonomy.event_base_sql(target=f"{probe}.{target}", story=f"{probe}.st", metrics=f"{probe}.mt", schema=probe, model_version=MV)


@pytest.mark.live_db
def test_fields_propagate_and_missing_values_stay_missing(dsn, probe_schema):
    with psycopg.connect(dsn) as conn:
        try:
            _fixture(conn, probe_schema)
            with conn.cursor() as cur:
                cur.execute(_sql(probe_schema, "eb"))
                cur.execute(f"""SELECT globaleventid, observation_hours, is_censored_24h, cas_doc, labelled_at::text, label_agreement, label_support_articles,
                                       label_confidence, n_articles, w FROM {probe_schema}.eb ORDER BY 1""")
                got = {r[0]: r for r in cur.fetchall()}
                assert got[1][1:4] == (5.5, True, "https://gkg/1")                       # all three fields propagated from story_base
                assert got[2][1:4] == (100.0, False, None)                               # cas_doc stays NULL: no reading, no document
                assert got[3][2] is True and got[3][9] is None                            # censored flag kept; missing event_metrics row -> w NULL, event kept
                assert got[1][4].startswith("2026-10-09 11:00") and got[3][4].startswith("2026-10-09 13:00")   # labelled_at = event_label.first_labelled_at
                assert got[1][5:9] == (pytest.approx(0.8), 3, pytest.approx(0.8), 3)      # accurate names carry the same values as the legacy names
                assert got[3][5:7] == (pytest.approx(1.0), 1)
                cur.execute(f"SELECT col_description('{probe_schema}.eb'::regclass, ordinal_position) FROM information_schema.columns "
                            f"WHERE table_schema = %s AND table_name = 'eb' AND column_name = 'label_confidence'", (probe_schema,))
                assert "LEGACY" in cur.fetchone()[0]
                r = taxonomy.validate(conn, event_base=f"{probe_schema}.eb", story=f"{probe_schema}.st")
                assert r["eb"] == r["sb"] == 3 and not any(v for k, v in r.items() if k not in ("eb", "sb"))
        finally:
            conn.rollback()


@pytest.mark.live_db
@pytest.mark.parametrize("break_it,needle", [
    ("DELETE FROM {p}.event_label WHERE globaleventid = 2", "labelled_at_null = 1"),                                    # event without a label row
    ("UPDATE {p}.eb SET cas_doc = NULL WHERE globaleventid = 1", "cas_doc_inconsistent = 1"),                          # reading without its document
    ("UPDATE {p}.eb SET cas_doc = 'x' WHERE globaleventid = 2", "cas_doc_inconsistent = 1"),                           # document without a reading
    ("UPDATE {p}.eb SET observation_hours = NULL WHERE globaleventid = 1", "obs_null = 1"),
    ("UPDATE {p}.eb SET is_censored_24h = NOT is_censored_24h WHERE globaleventid = 2", "censored_inconsistent = 1"),
    ("UPDATE {p}.eb SET observation_hours = 7 WHERE globaleventid = 2", "propagation_mismatch = 1"),                     # drifted from story_base
    ("UPDATE {p}.eb SET label_agreement = 1.5 WHERE globaleventid = 2", "label_fields_invalid"),
    ("DELETE FROM {p}.eb WHERE globaleventid = 3", "m_event_base has 2 rows but story_base 3"),
])
def test_validation_fails_the_build_on_inconsistent_data(dsn, probe_schema, break_it, needle):
    with psycopg.connect(dsn) as conn:
        try:
            _fixture(conn, probe_schema)
            with conn.cursor() as cur:
                if break_it.startswith("DELETE FROM {p}.event_label"):
                    cur.execute(break_it.format(p=probe_schema))
                    cur.execute(_sql(probe_schema, "eb"))
                else:
                    cur.execute(_sql(probe_schema, "eb"))
                    cur.execute(break_it.format(p=probe_schema))
            with pytest.raises(RuntimeError, match="validation failed") as e:
                taxonomy.validate(conn, event_base=f"{probe_schema}.eb", story=f"{probe_schema}.st")
            assert needle in str(e.value)
        finally:
            conn.rollback()


@pytest.mark.live_db
def test_rebuild_is_repeatable(dsn, probe_schema):
    with psycopg.connect(dsn) as conn:
        try:
            _fixture(conn, probe_schema)
            with conn.cursor() as cur:
                cur.execute(_sql(probe_schema, "eb1"))
                cur.execute(_sql(probe_schema, "eb2"))
                cur.execute(_sql(probe_schema, "eb1"))                                    # same target again: DROP + recreate works, no index-name clash
                for a, b in (("eb1", "eb2"), ("eb2", "eb1")):
                    cur.execute(f"SELECT count(*) FROM (SELECT * FROM {probe_schema}.{a} EXCEPT SELECT * FROM {probe_schema}.{b}) d")
                    assert cur.fetchone()[0] == 0                                         # identical rows from identical inputs
        finally:
            conn.rollback()
