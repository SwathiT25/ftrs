"""Six per-article tables folded into one `article` table: the old names still behave exactly as before, and an old database moves over losslessly."""
import sys
from pathlib import Path

import pandas as pd
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from lib import news_article as ART  # noqa: E402
from lib import news_store as S  # noqa: E402
from test_news_single_clustering import st  # noqa: E402,F401

OLD = list(ART.LEGACY)
T0 = pd.Timestamp("2026-11-01 00:00", tz="UTC")
ST = "scraped_articles"

LEGACY_DDL = """
CREATE TABLE article_fact (source_table text, article_id bigint, os_id text, os_index text, published_at timestamptz, day date, ingested_at timestamptz,
  lag_hours double precision, date_confidence text, date_source text, date_precision text, has_label boolean, domain_id text, topic_id text, category_id text,
  subtopic_id text, category_conf double precision, subtopic_conf double precision, taxonomy_version text, content_hash text, is_duplicate boolean, dup_of text,
  source_domain text, url text, title text, gdelt_event_id text, cluster_id text, cluster_sim double precision, cluster_note text, run_id text,
  processed_at timestamptz, PRIMARY KEY (source_table, article_id));
CREATE TABLE article_geo (source_table text, article_id bigint, ev_country_iso text, ev_adm1_code text, ev_place text, ev_lat double precision, ev_lon double precision,
  ev_precision text, geo_source text, geo_inconsistent boolean, geo_snapped boolean, loc_status text, country_code_unmapped boolean, mention_countries_iso text[],
  geo_scores text, PRIMARY KEY (source_table, article_id));
CREATE TABLE article_tone (source_table text, article_id bigint, tone double precision, positive double precision, negative double precision, goldstein double precision,
  quad_class integer, src text, fetched_at timestamptz, PRIMARY KEY (source_table, article_id));
CREATE TABLE window_cluster_member (source_table text, article_id bigint, cluster_id text, sim double precision, PRIMARY KEY (source_table, article_id));
CREATE TABLE pending_label (source_table text, article_id bigint, first_seen_at timestamptz, last_checked_at timestamptz, attempts integer, published_at timestamptz,
  PRIMARY KEY (source_table, article_id));
CREATE TABLE excluded_article (source_table text, article_id bigint, reason text, published_at timestamptz, run_id text, seen_at timestamptz,
  PRIMARY KEY (source_table, article_id));
CREATE INDEX article_fact_day ON article_fact (day);
CREATE INDEX article_fact_cluster ON article_fact (cluster_id);
CREATE INDEX article_fact_hash ON article_fact (content_hash) WHERE NOT is_duplicate;
CREATE INDEX article_fact_pub ON article_fact (published_at DESC);
CREATE INDEX article_fact_todo ON article_fact (published_at) WHERE cluster_id IS NULL AND cluster_note IS NULL;
CREATE INDEX article_geo_country ON article_geo (ev_country_iso);
CREATE INDEX article_geo_adm1 ON article_geo (ev_adm1_code);
CREATE INDEX article_geo_mention ON article_geo USING gin (mention_countries_iso);
CREATE INDEX window_cluster_member_cluster ON window_cluster_member (cluster_id);
"""
LEGACY_ROWS = """
INSERT INTO article_fact (source_table, article_id, os_id, published_at, day, ingested_at, lag_hours, has_label, domain_id, topic_id, is_duplicate, source_domain, url, title,
                          content_hash, cluster_id, cluster_sim, run_id, processed_at)
  SELECT CASE WHEN i % 5 = 0 THEN 'scraped_articles_trusted' ELSE 'scraped_articles' END, i, 'os' || i, timestamptz '2026-11-01 00:00+00' + i * interval '37 minutes',
         (timestamptz '2026-11-01 00:00+00' + i * interval '37 minutes')::date, timestamptz '2026-11-12 00:00+00', i / 3.0, i % 2 = 0, 'D0' || (i % 3), 'D0' || (i % 3) || '.T01',
         i % 7 = 0, 'p' || (i % 6) || '.example', 'https://x.example/' || i, 'Title ' || i, md5(i::text), CASE WHEN i % 3 = 0 THEN 'ev_' || i END,
         CASE WHEN i % 3 = 0 THEN i / 100.0 END, 'run1', timestamptz '2026-11-12 00:00+00'
  FROM generate_series(1, 60) i;
INSERT INTO article_geo (source_table, article_id, ev_country_iso, ev_lat, ev_lon, geo_source, geo_inconsistent, loc_status, mention_countries_iso, geo_scores)
  SELECT source_table, article_id, CASE WHEN article_id % 3 = 0 THEN NULL ELSE 'IN' END, CASE WHEN article_id % 2 = 0 THEN article_id / 7.0 END,
         CASE WHEN article_id % 2 = 0 THEN article_id / 11.0 END, CASE WHEN article_id % 4 = 0 THEN 'gdelt_v2' END, article_id % 9 = 0, 'located',
         CASE WHEN article_id % 3 = 0 THEN ARRAY['IN', 'US'] END, CASE WHEN article_id % 4 = 0 THEN 'IN:0.8|US:0.2' END
  FROM article_fact;
INSERT INTO article_tone SELECT source_table, article_id, article_id / 10.0, 0.2, 0.1, article_id / 20.0, article_id % 4, 'gdelt', timestamptz '2026-11-12 01:00+00'
  FROM article_fact WHERE article_id % 3 = 0;
INSERT INTO window_cluster_member SELECT source_table, article_id, 'wc_' || (article_id % 5), article_id / 100.0 FROM article_fact WHERE article_id % 4 = 0;
INSERT INTO pending_label SELECT source_table, article_id, timestamptz '2026-11-11 00:00+00', timestamptz '2026-11-12 00:00+00', 2, published_at FROM article_fact WHERE article_id % 10 = 0;
INSERT INTO excluded_article SELECT 'scraped_articles', 1000 + i, 'no_usable_date', NULL, 'run0', timestamptz '2026-11-12 02:00+00' FROM generate_series(1, 8) i;
"""


def snapshot(s):
    return {t: s.con.execute(f"SELECT * FROM {t} ORDER BY source_table, article_id").fetchall() for t in OLD}


def to_legacy(s):
    """Turn the fresh (one-table) schema back into the old layout, with rows in it."""
    for v in ("article_chain", "article_cluster"):
        s.con.execute(f"DROP VIEW IF EXISTS {v}")
    for t in OLD:
        s.con.execute(f"DROP VIEW IF EXISTS {t}")
    s.con.execute("DROP TABLE article")
    for stmt in LEGACY_DDL.strip().split(";\n"):
        s.con.execute(stmt)
    for stmt in LEGACY_ROWS.strip().split(";\n"):
        s.con.execute(stmt)
    s.con.execute(ART.CHAIN_VIEW)
    s.con.execute(ART.CLUSTER_VIEW)


def fact(i, **kw):
    r = {"source_table": ST, "article_id": i, "published_at": T0, "day": T0.date(), "title": f"t{i}", "has_label": True, "is_duplicate": False, "run_id": "r1"}
    r.update(kw)
    return r


def test_fresh_schema_has_one_article_table_and_the_old_names_as_views(st):
    tables = {r[0] for r in st.con.execute("SELECT table_name FROM information_schema.tables WHERE table_schema = ? AND table_type = 'BASE TABLE'", [st.schema]).fetchall()}
    views = {r[0] for r in st.con.execute("SELECT table_name FROM information_schema.views WHERE table_schema = ?", [st.schema]).fetchall()}
    assert "article" in tables and not (set(OLD) & tables) and set(OLD) <= views and {"article_chain", "article_cluster"} <= views
    assert st.columns("article_fact")[:5] == ["source_table", "article_id", "os_id", "os_index", "published_at"] and st.columns("article_fact")[-1] == "processed_at"
    assert st.columns("article_geo")[-1] == "geo_scores" and st.columns("article_tone")[-2:] == ["src", "fetched_at"]
    assert st.columns("window_cluster_member") == ["source_table", "article_id", "cluster_id", "sim"]
    assert st.columns("pending_label") == ["source_table", "article_id", "first_seen_at", "last_checked_at", "attempts", "published_at"]
    assert st.columns("excluded_article") == ["source_table", "article_id", "reason", "published_at", "run_id", "seen_at"]


def test_each_part_is_written_and_read_through_its_old_name_without_touching_the_others(st):
    st.upsert("article_fact", pd.DataFrame([fact(1), fact(2)]))
    st.upsert("article_geo", pd.DataFrame([{"source_table": ST, "article_id": 1, "ev_country_iso": "IN", "mention_countries_iso": ["IN", "US"], "geo_scores": "IN:1.00"}]))
    st.upsert("article_tone", pd.DataFrame([{"source_table": ST, "article_id": 1, "tone": -2.5, "positive": 1.0, "negative": 3.5, "goldstein": -4.0, "quad_class": 4, "src": "gdelt", "fetched_at": T0}]))
    st.upsert("window_cluster_member", pd.DataFrame([{"source_table": ST, "article_id": 1, "cluster_id": "wc_9", "sim": 0.91}]))
    st.upsert("pending_label", pd.DataFrame([{"source_table": ST, "article_id": 2, "first_seen_at": T0, "last_checked_at": T0, "attempts": 1, "published_at": T0}]))
    assert st.scalar("SELECT count(*) FROM article_fact") == 2 and st.scalar("SELECT count(*) FROM article_geo") == 1
    g = st.df("SELECT * FROM article_geo").iloc[0]
    assert (g["ev_country_iso"], list(g["mention_countries_iso"]), g["geo_scores"]) == ("IN", ["IN", "US"], "IN:1.00") and pd.isna(g["ev_place"])
    t = st.df("SELECT * FROM article_tone").iloc[0]
    assert (t["tone"], t["quad_class"], t["src"]) == (-2.5, 4, "gdelt")
    m = st.df("SELECT * FROM window_cluster_member").iloc[0]
    assert (m["article_id"], m["cluster_id"], m["sim"]) == (1, "wc_9", 0.91)
    p = st.df("SELECT * FROM pending_label").iloc[0]
    assert (p["article_id"], p["attempts"]) == (2, 1) and pd.Timestamp(p["published_at"]) == T0
    # a second write to one part leaves every other part alone
    st.upsert("article_fact", pd.DataFrame([fact(1, title="changed")]))
    assert st.scalar("SELECT title FROM article_fact WHERE article_id = 1") == "changed" and st.scalar("SELECT count(*) FROM article_geo") == 1
    assert st.scalar("SELECT tone FROM article_tone") == -2.5 and st.scalar("SELECT cluster_id FROM window_cluster_member") == "wc_9"


def test_replace_all_nulls_the_parts_other_columns_and_partial_update_does_not(st):
    st.upsert("article_fact", pd.DataFrame([fact(1, url="u", domain_id="D01")]))
    st.upsert("article_fact", pd.DataFrame([fact(1, title="only")]), replace_all=False)
    r = st.df("SELECT url, domain_id, title FROM article_fact").iloc[0]
    assert (r["url"], r["domain_id"], r["title"]) == ("u", "D01", "only")
    st.upsert("article_fact", pd.DataFrame([fact(1, title="again")]))                 # full replace: url / domain_id are set to NULL
    r = st.df("SELECT url, domain_id, title, run_id FROM article_fact").iloc[0]
    assert pd.isna(r["url"]) and pd.isna(r["domain_id"]) and r["title"] == "again" and r["run_id"] == "r1"
    st.upsert("article_geo", pd.DataFrame([{"source_table": ST, "article_id": 1, "ev_country_iso": "IN", "ev_place": "Delhi"}]))
    st.upsert("article_geo", pd.DataFrame([{"source_table": ST, "article_id": 1, "ev_country_iso": "NP"}]), replace_all=False)
    g = st.df("SELECT ev_country_iso, ev_place FROM article_geo").iloc[0]
    assert (g["ev_country_iso"], g["ev_place"]) == ("NP", "Delhi")
    with pytest.raises(KeyError):
        st.upsert("article_geo", pd.DataFrame([{"source_table": ST, "article_id": 1, "nope": 1}]))
    with pytest.raises(ValueError):
        st.upsert("article_tone", pd.DataFrame([{"source_table": ST, "article_id": 1, "tone": 1.0}] * 2))


def test_a_part_that_arrives_before_the_fact_row_is_invisible_in_article_fact_until_the_fact_is_written(st):
    st.upsert("pending_label", pd.DataFrame([{"source_table": ST, "article_id": 5, "first_seen_at": T0, "last_checked_at": T0, "attempts": 0, "published_at": T0}]))
    st.upsert("article_geo", pd.DataFrame([{"source_table": ST, "article_id": 5, "ev_country_iso": "IN"}]))
    assert st.scalar("SELECT count(*) FROM article_fact") == 0 and st.scalar("SELECT count(*) FROM pending_label") == 1 and st.scalar("SELECT count(*) FROM article_geo") == 1
    st.upsert("article_fact", pd.DataFrame([fact(5)]))
    assert st.scalar("SELECT count(*) FROM article_fact") == 1 and st.scalar("SELECT ev_country_iso FROM article_geo") == "IN"
    assert pd.Timestamp(st.scalar("SELECT published_at FROM pending_label")) == T0


def test_excluded_articles_are_their_own_kind_and_become_facts_when_they_get_a_date(st):
    st.upsert("excluded_article", pd.DataFrame([{"source_table": ST, "article_id": 7, "reason": "no_date", "published_at": None, "run_id": "r0", "seen_at": T0}]))
    assert st.scalar("SELECT count(*) FROM excluded_article") == 1 and st.scalar("SELECT count(*) FROM article_fact") == 0
    e = st.df("SELECT * FROM excluded_article").iloc[0]
    assert (e["reason"], e["run_id"]) == ("no_date", "r0")
    st.upsert("article_fact", pd.DataFrame([fact(7)]))                                   # now it has a date
    assert st.scalar("SELECT count(*) FROM article_fact") == 1 and st.scalar("SELECT count(*) FROM excluded_article") == 0
    st.con.execute("DELETE FROM excluded_article WHERE article_id = 7")                  # the ingest's clean-up statement: nothing left to delete
    assert st.scalar("SELECT count(*) FROM article_fact") == 1


def test_deleting_a_part_clears_only_that_part(st):
    st.upsert("article_fact", pd.DataFrame([fact(1), fact(2)]))
    for i in (1, 2):
        st.upsert("article_geo", pd.DataFrame([{"source_table": ST, "article_id": i, "ev_country_iso": "IN"}]))
        st.upsert("article_tone", pd.DataFrame([{"source_table": ST, "article_id": i, "tone": 1.0, "src": "g"}]))
        st.upsert("window_cluster_member", pd.DataFrame([{"source_table": ST, "article_id": i, "cluster_id": f"wc_{i}", "sim": 0.9}]))
        st.upsert("pending_label", pd.DataFrame([{"source_table": ST, "article_id": i, "first_seen_at": T0, "last_checked_at": T0, "attempts": 1, "published_at": T0}]))
    st.delete_where("window_cluster_member", "cluster_id = ?", ["wc_1"])                  # the v2 build's set-based delete
    st.con.execute("DELETE FROM article_tone WHERE article_id = 2")                      # a raw DELETE on a view goes through the trigger
    st.con.execute("DELETE FROM pending_label WHERE attempts >= 1")
    st.delete_where("article_geo", "article_id = 1")
    assert st.scalar("SELECT count(*) FROM window_cluster_member") == 1 and st.scalar("SELECT article_id FROM window_cluster_member") == 2
    assert st.scalar("SELECT count(*) FROM article_tone") == 1 and st.scalar("SELECT article_id FROM article_tone") == 1
    assert st.scalar("SELECT count(*) FROM pending_label") == 0 and st.scalar("SELECT count(*) FROM article_geo") == 1
    assert st.scalar("SELECT count(*) FROM article_fact") == 2                           # the articles themselves are untouched
    # a provisional row (no fact) disappears with its last part
    st.upsert("pending_label", pd.DataFrame([{"source_table": ST, "article_id": 9, "first_seen_at": T0, "last_checked_at": T0, "attempts": 0, "published_at": T0}]))
    st.con.execute("DELETE FROM pending_label WHERE article_id = 9")
    assert st.scalar("SELECT count(*) FROM article WHERE article_id = 9") == 0


def test_the_engines_raw_updates_on_the_old_names_still_work(st):
    st.upsert("article_fact", pd.DataFrame([fact(1, has_label=False), fact(2, has_label=False)]))
    st.upsert("pending_label", pd.DataFrame([{"source_table": ST, "article_id": 1, "first_seen_at": T0, "last_checked_at": T0, "attempts": 1, "published_at": T0}]))
    st.con.execute("UPDATE pending_label SET last_checked_at = ?, attempts = attempts + 1", [T0 + pd.Timedelta(hours=1)])
    assert st.scalar("SELECT attempts FROM pending_label") == 2
    st.con.execute("UPDATE article_fact SET has_label = TRUE, domain_id = 'D01' WHERE article_id = 2")
    assert st.scalar("SELECT domain_id FROM article_fact WHERE article_id = 2") == "D01" and st.scalar("SELECT count(*) FROM article_fact WHERE has_label") == 1
    st.con.execute("UPDATE article_fact SET is_duplicate = TRUE WHERE article_id = 1")
    assert st.scalar("SELECT is_duplicate FROM article_fact WHERE article_id = 1")


def test_existing_database_moves_over_without_losing_a_row_or_a_column(st, tmp_path):
    to_legacy(st)
    before = snapshot(st)
    assert [len(before[t]) for t in OLD] == [60, 60, 20, 15, 6, 8]
    logs = []
    out = ART.migrate(st, tmp_path / "rb", batch=7, vacuum_every=2, log=logs.append)
    assert out["migrated"] and Path(out["rollback"]).exists()
    assert snapshot(st) == before                                                         # every row, every column, through the six old names
    tables = {r[0] for r in st.con.execute("SELECT table_name FROM information_schema.tables WHERE table_schema = ? AND table_type = 'BASE TABLE'", [st.schema]).fetchall()}
    assert "article" in tables and not (set(OLD) & tables) and not any(t.startswith("_art_old_") for t in tables)
    assert st.scalar("SELECT count(*) FROM article") == 68 and st.scalar("SELECT count(*) FROM article WHERE kind = 'excluded'") == 8
    assert st.scalar("SELECT count(*) FROM article_cluster") == 60 and st.scalar("SELECT count(*) FROM article_chain") == 0     # re-pointed views still work
    idx = {r[0] for r in st.con.execute("SELECT indexname FROM pg_indexes WHERE schemaname = ? AND tablename = 'article'", [st.schema]).fetchall()}
    assert {"article_pkey", "article_day", "article_cluster_id", "article_hash", "article_pub", "article_todo", "article_ev_country", "article_mention_iso", "article_wc"} <= idx
    assert any("hash equal" in m for m in logs)
    # idempotent, and the new write path works on the migrated table
    assert ART.migrate(st, tmp_path / "rb", log=lambda m: None) == {"migrated": False}
    st.upsert("article_tone", pd.DataFrame([{"source_table": ST, "article_id": 1, "tone": 9.0, "src": "x"}]))
    assert st.scalar("SELECT tone FROM article_tone WHERE article_id = 1") == 9.0 and st.scalar("SELECT count(*) FROM article_tone") == 21


def test_an_interrupted_migration_resumes_where_it_stopped(st, tmp_path):
    to_legacy(st)
    before = snapshot(st)
    first = ART.migrate(st, None, batch=7, vacuum_every=2, log=lambda m: None, stop_after_batches=3)
    assert first.get("paused") and st._is_table("article_fact")                           # nothing swapped yet; the old tables are all still there
    assert st.scalar("SELECT count(*) FROM article_fact WHERE has_geo") == 21
    now = snapshot(st)                                                                    # (the old fact table has gained the new, still empty-or-filling columns)
    assert {t: now[t] for t in OLD if t != "article_fact"} == {t: before[t] for t in OLD if t != "article_fact"}
    assert st.con.execute(f"SELECT {', '.join(['source_table', 'article_id'] + ART.FACT)} FROM article_fact ORDER BY 1, 2").fetchall() == before["article_fact"]
    ART.migrate(st, None, batch=7, vacuum_every=2, log=lambda m: None)
    assert not st._is_table("article_fact") and snapshot(st) == before


def test_a_difference_stops_the_migration_before_anything_is_swapped(st, tmp_path):
    to_legacy(st)
    before = snapshot(st)
    st.con.execute("ALTER TABLE article_tone ADD COLUMN extra int")                       # sanity: extra old columns are simply not carried; the check is on carried columns
    st.con.execute("ALTER TABLE article_tone DROP COLUMN extra")
    real = ART._fp

    def lying(s, rel, cols, where=""):
        r = real(s, rel, cols, where)
        return (r[0], "0") if rel == "article_fact" and "tone" in cols else r
    ART._fp = lying
    try:
        with pytest.raises(RuntimeError, match="check failed"):
            ART.migrate(st, None, batch=20, log=lambda m: None)
    finally:
        ART._fp = real
    now = snapshot(st)
    assert all(st._is_table(t) for t in OLD) and {t: now[t] for t in OLD if t != "article_fact"} == {t: before[t] for t in OLD if t != "article_fact"}
    assert st.con.execute(f"SELECT {', '.join(['source_table', 'article_id'] + ART.FACT)} FROM article_fact WHERE kind = 'fact' ORDER BY 1, 2").fetchall() == before["article_fact"]


def test_the_engine_refuses_to_start_on_the_old_layout_until_it_is_migrated(st, tmp_path):
    to_legacy(st)
    S._ENSURED.clear()
    with pytest.raises(RuntimeError, match="news_inplace.py article"):
        S.Store(st.path)
