"""CR-*: the Chaisvr lanes keep the landing DB fresh. Thresholds are relative to now; a failure names the stale source."""
import pytest


def _age_h(db, sql):
    r = db("landing_news", sql)[0][0]
    return None if r is None else float(r)


def test_CR1_gdelt_events_fresh(db):
    h = _age_h(db, "select extract(epoch from now()-max(_collected_at))/3600 from raw.gdelt_events")
    assert h is not None and h < 2, f"newest raw.gdelt_events row is {h} h old"


def test_CR2_scraped_articles_flow_with_content(db):
    n, ok = db("landing_news", "select count(*), count(*) filter (where length(coalesce(article_content,''))>200) from raw.scraped_articles where scraped_at > now()-interval '3 hours'")[0]
    assert n > 0, "no GDELT articles scraped in 3 h"
    assert ok / n >= 0.5, f"only {ok}/{n} have content"


def test_CR3_trusted_sites_crawled(db):
    n = db("landing_news", "select count(*) from raw.scraped_articles_trusted where scraped_at > now()-interval '9 hours'")[0][0]
    assert n > 0, "no trusted-source articles in the last 9 h (KeywordScout stalled?)"


def test_CR4_satp_recent(db):
    h = _age_h(db, "select extract(epoch from now()-max(_collected_at))/3600 from raw.satp_incidents")
    assert h is not None and h < 36, f"newest SATP incident row is {h} h old"


def test_CR4b_satp_runs_recorded(db):
    """News Monitoring builds SATP only from raw.pipeline_runs. Rows are written by the crawler's audit_trail.start_run(),
    which fails silently (returns -1, logs get run_id NULL) when collector_news lacks USAGE on raw.pipeline_runs_run_id_seq1.
    Fix: infra/db/satp_pipeline_runs_grants.sql, run as `landing` on landing_news."""
    runs = db("landing_news", "select count(*) from raw.pipeline_runs where pipeline_source='SATP' and started_at > now()-interval '36 hours'")[0][0]
    orphan, total = db("landing_news", "select count(*) filter (where run_id is null), count(*) from raw.pipeline_logs where pipeline_source='SATP' and logged_at > now()-interval '36 hours'")[0]
    assert runs > 0, f"no SATP run rows in 36 h ({orphan}/{total} SATP log rows have run_id NULL): collector_news lacks USAGE on raw.pipeline_runs_run_id_seq1"


def test_CR4c_satp_crawler_records_its_own_runs(db):
    """CR-4b passes with the bridge's rows (run_id < 0, processing/enrich/satp_run_bridge.py). This one stays red until the crawler itself
    writes runs (run_id > 0), i.e. until the DBA applies infra/db/satp_pipeline_runs_grants.sql; then the bridge goes quiet and can be disabled."""
    real = db("landing_news", "select count(*) from raw.pipeline_runs where pipeline_source='SATP' and run_id>0 and started_at > now()-interval '36 hours'")[0][0]
    assert real > 0, "SATP runs exist only as bridge rows (run_id<0): apply infra/db/satp_pipeline_runs_grants.sql so the crawler records its own"


@pytest.mark.parametrize("tbl,col", [("twitter_posts", "scraped_at"), ("telegram_posts", "scraped_at"), ("reddit_posts", "scraped_at"), ("youtube_comments", "scraped_at"),
                                     ("facebook_posts", "scraped_at"), ("mastodon_posts", "collected_at"), ("tiktok_posts", "collected_at")])
def test_CR5_social_platform_recent(db, tbl, col):
    n = db("landing_social", f"select count(*) from public.{tbl} where {col} > now()-interval '24 hours'")[0][0]
    if n == 0:
        why = db("landing_social", "select count(*) from public.scraper_runs where started_at > now()-interval '24 hours'")[0][0] if False else None
    assert n > 0, f"{tbl}: no rows in 24 h"


def test_CR6_no_duplicate_hashes_in_recent_gdelt_articles(db):
    d = db("landing_news", "select count(*) from (select _content_hash from raw.scraped_articles where scraped_at > now()-interval '24 hours' group by 1 having count(*)>1) x")[0][0]
    assert d == 0, f"{d} duplicated content hashes"
