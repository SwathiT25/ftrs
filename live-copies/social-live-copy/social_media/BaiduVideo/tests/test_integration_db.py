"""Integration tests -- need a real Postgres.  Skipped unless TEST_DATABASE_URL is set:

    TEST_DATABASE_URL=postgresql+psycopg2://user:pw@localhost:5432/scratch pytest

WARNING: drops and recreates baidu_video_posts / baidu_video_pipeline_run in
that database.  Use a scratch DB, never production.
"""
import json
import os
from pathlib import Path

import pytest
from sqlalchemy import text

TEST_URL = os.getenv("TEST_DATABASE_URL")
pytestmark = pytest.mark.skipif(not TEST_URL, reason="TEST_DATABASE_URL not set")

ROOT = Path(__file__).resolve().parent.parent
SEARCH_TS = "2026-10-01T07:41:43.688Z"


@pytest.fixture()
def db(monkeypatch):
    monkeypatch.setenv("DATABASE_URL", TEST_URL)
    from utils import db as dbmod
    dbmod.reset_engine()
    engine = dbmod.get_engine()
    with engine.begin() as c:
        c.execute(text("DROP TABLE IF EXISTS baidu_video_posts, baidu_video_pipeline_run"))
        c.execute(text((ROOT / "sql" / "baidu_video_tables.sql").read_text(encoding="utf-8")))
    yield engine
    dbmod.reset_engine()


def post(i, **kw):
    d = {"url": f"http://www.baidu.com/link?url=u{i}", "title": f"t{i}", "publishedDate": "1个月前",
         "searchTimestamp": SEARCH_TS, "duration": "30:28", "keyword_used": "k1", "category": "c1",
         "Platform": "Baidu Video"}
    d.update(kw)
    return d


def q(engine, sql):
    with engine.connect() as c:
        return c.execute(text(sql)).fetchall()


def test_poisoned_row_does_not_lose_the_batch(db):
    from utils.baidu_video_db_insert import upsert_posts
    # position overflows INTEGER -> a genuine DB-level failure for that row only
    posts = [post(1), post(2, position=10 ** 12), post(3), post(4)]
    res = upsert_posts(posts)
    assert res["upserted"] == 3 and res["errors"] == 1
    assert [p["url"] for p in res["failed_posts"]] == [posts[1]["url"]]
    assert len(q(db, "select 1 from baidu_video_posts")) == 3


def test_nul_bytes_and_long_strings_are_sanitised_not_fatal(db):
    from utils.baidu_video_db_insert import upsert_posts
    res = upsert_posts([post(1, title="a\x00b", author="x" * 400)])
    assert res["errors"] == 0
    row = q(db, "select title, length(author) from baidu_video_posts")[0]
    assert row == ("ab", 255)


def test_missing_metrics_are_null_zero_stays_zero(db):
    from utils.baidu_video_db_insert import upsert_posts
    upsert_posts([post(1), post(2, viewCount=0), post(3, viewCount="1.2万", likes="88")])
    rows = dict((r[0][-2:], r[1:]) for r in q(db, "select video_url, view_count, likes from baidu_video_posts"))
    assert rows["u1"] == (None, None)
    assert rows["u2"] == (0, None)
    assert rows["u3"] == (12000, 88)


def test_posted_time_parsed_and_backfilled(db):
    from utils.baidu_video_db_insert import upsert_posts
    upsert_posts([post(1, publishedDate="5小时前")])
    t, prec = q(db, "select posted_time, posted_time_precision from baidu_video_posts")[0]
    assert str(t) == "2026-10-01 02:41:43" and prec == "hour"
    # author arrives later -> back-filled; existing posted_time is kept
    upsert_posts([post(1, author="Bob", publishedDate="1天前")])
    a, t2 = q(db, "select author, posted_time from baidu_video_posts")[0]
    assert a == "Bob" and str(t2) == "2026-10-01 02:41:43"


def test_multi_keyword_hits_are_merged(db):
    from utils.baidu_video_db_insert import upsert_posts
    upsert_posts([post(1, keyword_used="a", category="x")])
    upsert_posts([post(1, keyword_used="b", category="y"), post(1, keyword_used="c", category="y")])
    kws, cats, first_kw = q(db, "select keywords_matched, categories_matched, keyword_used from baidu_video_posts")[0]
    assert kws == ["a", "b", "c"] and cats == ["x", "y"] and first_kw == "a"


def test_existing_urls(db):
    from utils.baidu_video_db_insert import existing_urls, upsert_posts
    upsert_posts([post(1)])
    assert existing_urls([post(1)["url"], "nope"]) == {post(1)["url"]}


def test_run_logger_records_failure_even_if_start_never_ran(db):
    from utils.BaiduVideoPipelineRunLogger import BaiduVideoPipelineRunLogger
    lg = BaiduVideoPipelineRunLogger()
    lg.log_error(RuntimeError("bad config"), "RuntimeError")
    lg.finish_failed("config exploded")           # no start() before this
    rows = q(db, "select status, errors, status_message from baidu_video_pipeline_run")
    assert rows == [("failed", 1, "config exploded")]


# ---------------------------------------------------------------- end to end


# ---------------------------------------------------------------------------
# End-to-end main() with the browser replaced by a fake run_workers()
# ---------------------------------------------------------------------------

def _spool_post(kw, i, **extra):
    d = {"url": f"https://haokan.baidu.com/v?vid={kw}{i:04d}xyz", "title": f"{kw} video number {i}",
         "publishedDate": "3小时前", "posted_time": "2026-10-01 05:00:00", "posted_time_precision": "hour",
         "duration": "01:00", "source": "好看视频", "searchTimestamp": SEARCH_TS,
         "keyword_used": kw, "category": f"cat-{kw}", "keywords_matched": [kw],
         "categories_matched": [f"cat-{kw}"], "Platform": "Baidu Video"}
    d.update(extra)
    return d


@pytest.fixture()
def run_env(db, monkeypatch, tmp_path):
    import baidu_video_data as bv
    from scraper import settings as S
    import scraper.keywords as K
    rows = [{"value": v, "group_name": g} for g, vs in (("g1", ["kw1", "kw2"]), ("g2", ["kw3"])) for v in vs]
    monkeypatch.setattr(K, "_target_rows", lambda: rows)   # keywords come from monitor_targets now
    monkeypatch.setattr(bv, "LOG_DIR", tmp_path / "logs")
    monkeypatch.setattr(bv, "DATA_DIR", tmp_path / "data")
    monkeypatch.setattr(bv, "PENDING_DIR", tmp_path / "data" / "pending")
    monkeypatch.setattr(bv, "FAILED_QUEUE_PATH", tmp_path / "data" / "db_failed.jsonl")
    monkeypatch.setattr("sys.argv", ["baidu_video_data.py", "--workers", "1"])
    return bv, tmp_path


def fake_workers(bv, posts, **stats):
    def _run(kws, a, n):
        bv.PENDING_DIR.mkdir(parents=True, exist_ok=True)
        bv.append_jsonl(bv.PENDING_DIR / f"{a['run_id']}_w0.jsonl", posts)
        base = dict.fromkeys(bv.WORKER_STAT_KEYS, 0)
        base.update(queries=len(kws), keywords_done=len(kws), found=len(posts) + 2, kept=len(posts), stale=2)
        base.update(stats)
        return [base]
    return _run


def test_e2e_success_dedupes_and_records_run(run_env, db, monkeypatch):
    bv, tmp = run_env
    posts = [_spool_post("kw1", 1), _spool_post("kw2", 2),
             _spool_post("kw3", 1, url="https://haokan.baidu.com/v?vid=kw10001xyz",
                         keywords_matched=["kw3"], categories_matched=["cat-kw3"])]   # same video, other keyword
    monkeypatch.setattr(bv, "run_workers", fake_workers(bv, posts))
    assert bv.main() == bv.EXIT_OK
    assert q(db, "select count(*) from baidu_video_posts")[0][0] == 2
    assert q(db, "select keywords_matched from baidu_video_posts where video_url like '%kw10001xyz'")[0][0] == ["kw1", "kw3"]
    run = q(db, "select status, items_loaded, items_processed, rows_collected, rows_inserted, rows_filtered "
                "from baidu_video_pipeline_run")[0]
    assert run == ("success", 3, 3, 5, 2, 2)
    assert not list(bv.PENDING_DIR.glob("*.jsonl"))            # spool cleaned up


def test_e2e_second_run_dedupes_against_db(run_env, db, monkeypatch):
    bv, tmp = run_env
    posts = [_spool_post("kw1", 1)]
    monkeypatch.setattr(bv, "run_workers", fake_workers(bv, posts))
    bv.main()
    (tmp / "data" / "baidu_video_posts.jsonl").unlink()         # archive gone: DB must still dedupe
    bv.main()
    assert q(db, "select count(*) from baidu_video_posts")[0][0] == 1


def test_e2e_captcha_stop_is_partial_not_success(run_env, db, monkeypatch):
    bv, tmp = run_env
    monkeypatch.setattr(bv, "run_workers", fake_workers(bv, [_spool_post("kw1", 1)],
                                                        keywords_done=1, captcha_stops=1, errors=3))
    assert bv.main() == bv.EXIT_PARTIAL
    status, limit = q(db, "select status, api_limit_hit from baidu_video_pipeline_run")[0]
    assert status == "partial_success" and limit is True
    assert q(db, "select count(*) from baidu_video_posts")[0][0] == 1      # partial data still kept


def test_e2e_nothing_found_is_failed(run_env, db, monkeypatch):
    bv, tmp = run_env
    monkeypatch.setattr(bv, "run_workers", fake_workers(bv, [], found=0, stale=0))
    assert bv.main() == bv.EXIT_FAILED
    assert q(db, "select status from baidu_video_pipeline_run")[0][0] == "failed"


def test_e2e_crashed_run_spool_is_picked_up_next_run(run_env, db, monkeypatch):
    bv, tmp = run_env
    bv.PENDING_DIR.mkdir(parents=True, exist_ok=True)
    bv.append_jsonl(bv.PENDING_DIR / "crashed-run_w0.jsonl", [_spool_post("kw1", 9)])
    monkeypatch.setattr(bv, "run_workers", fake_workers(bv, [_spool_post("kw2", 1)]))
    assert bv.main() == bv.EXIT_OK
    assert q(db, "select count(*) from baidu_video_posts")[0][0] == 2


def test_e2e_config_error_still_leaves_a_run_row(run_env, db, monkeypatch):
    bv, tmp = run_env
    from scraper import settings as S
    bad = tmp / "bad.json"
    bad.write_text('{"BAIDU_VIDEO": {"UNPARSEABLE_DATE_POLICY": "maybe"}}', encoding="utf-8")
    monkeypatch.setattr(S, "CONFIG_PATH", bad)
    assert bv.main() == bv.EXIT_FAILED
    status, msg = q(db, "select status, status_message from baidu_video_pipeline_run")[0]
    assert status == "failed" and "UNPARSEABLE_DATE_POLICY" in msg
