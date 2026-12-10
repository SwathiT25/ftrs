"""PR-*: preprocessing outputs exist, are fresh and have the shape the app reads."""
import pytest


def test_PR1_news_translation(db):
    n = db("landing_news", "select count(*) from raw.gdelt_translated where translated_at > now()-interval '48 hours'")[0][0]
    assert n > 0, "raw.gdelt_translated has no rows from the last 48 h"
    bad = db("landing_news", "select count(*) filter (where translation_status not in ('translated','not_required')) , count(*) from raw.gdelt_translated where translated_at > now()-interval '48 hours'")[0]
    assert bad[1] == 0 or bad[0] / bad[1] < 0.10, f"{bad[0]}/{bad[1]} failed"


@pytest.mark.parametrize("tbl,col", [("twitter_posts", "scraped_at"), ("telegram_posts", "scraped_at"), ("reddit_posts", "scraped_at"), ("youtube_comments", "scraped_at"), ("facebook_posts", "scraped_at")])
def test_PR2_social_language_detected(db, tbl, col):
    n, d = db("landing_social", f"select count(*), count(detected_language) from public.{tbl} where {col} > now()-interval '6 hours'")[0]
    assert n == 0 or d / n >= 0.9, f"{tbl}: detected_language on {d}/{n} recent rows"


@pytest.mark.parametrize("tbl,col", [("twitter_posts", "scraped_at"), ("telegram_posts", "scraped_at")])
def test_PR3_social_embedding(db, tbl, col):
    n, e = db("landing_social", f"select count(*), count(embedding) from public.{tbl} where {col} > now()-interval '6 hours'")[0]
    assert n == 0 or e / n >= 0.9, f"{tbl}: embedding on {e}/{n} recent rows"


def test_PR4_full_articles_current(os_get, db):
    c = os_get("/full-articles/_count")["count"]
    sa = db("landing_news", "select count(*) from raw.scraped_articles where scraped_at > now()-interval '72 hours' and length(coalesce(article_content,''))>200")[0][0]
    assert c >= 0.9 * sa, f"full-articles {c} docs vs {sa} eligible scraped in 72 h"
    r = os_get("/full-articles/_search?size=1&sort=published_at:desc&_source=article_id,source_table,url,title,content_hash,published_at")
    h = r["hits"]["hits"][0]["_source"]
    for k in ("article_id", "source_table", "url", "title", "content_hash", "published_at"):
        assert h.get(k), k


def test_PR5_satp_and_social_indexed(os_get, db):
    assert os_get("/satp-v1/_count")["count"] > 0
    assert os_get("/social-posts/_count")["count"] > 0


def test_PR6_evg_run_fresh(db):
    st, age = db("landing_news", "select status, extract(epoch from now()-ended_at)/60 from evg_implementation_testing.pipeline_run where status<>'running' order by run_id desc limit 1")[0]
    assert st == "ok" and age < 90, f"last EVG run {st}, {age:.0f} min ago"
    sev = db("landing_news", "select count(*) from evg_implementation_testing.events where sev_level not in ('1','2','3','4','5')")[0][0]
    assert sev == 0


def test_PR7_gtm_cycle_fresh(db):
    age = db("landing_news", "select extract(epoch from now()-max(finished_at))/60 from tmc.run_log where status='ok'")[0][0]
    assert age < 70, f"last ok GTM stage {age:.0f} min ago"
    assert db("landing_news", "select extract(epoch from now()-max(built_at))/3600 from tmc.m_build_log")[0][0] < 3


def test_PR8_trending_engine(db):
    n = db("landing_news", "select count(*) from news_engine.chain")[0][0]
    assert n > 0, "news_engine.chain empty"


@pytest.mark.parametrize("tbl,txt", [("twitter_posts", "text"), ("telegram_posts", "text"), ("reddit_posts", "title"), ("facebook_posts", "post_text")])
def test_PR9_social_ner_entities(db, tbl, txt):
    """Social NER (appside/vendor/social_ner, feed ner-social): rows scraped 2-20 h ago that have text carry `entities` (rows without entities get {"entities": []},
    so NULL means not processed). The worker's own audit rule: pending + text + older than 2 h should be 0."""
    ts = "ingested_at" if tbl == "facebook_posts" else "scraped_at"
    n, e = db("landing_social", f"select count(*), count(entities) from public.{tbl} where {ts} between now()-interval '20 hours' and now()-interval '2 hours' and nullif(trim({txt}),'') is not null")[0]
    assert n == 0 or e / n >= 0.9, f"{tbl}: entities on {e}/{n} rows from the last 2-20 h"
