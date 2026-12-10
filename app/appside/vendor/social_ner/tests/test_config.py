import sys, pathlib
sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))
import pytest
from ner_pipeline import config as C


def test_all_tables_valid_and_unique():
    C.validate()
    names = [t.table for t in C.TABLES]
    assert len(names) == len(set(names))


def test_identifier_injection_rejected():
    with pytest.raises(ValueError):
        C.qi('x"; drop table users; --')


def test_select_waits_for_translation_and_is_forward_only():
    q = C.build_select(C.BY_NAME["twitter_posts"])
    assert "entities IS NULL" in q
    assert "LOWER(COALESCE(\"language\", '')) = 'en' OR NULLIF(TRIM(\"translated_text\"), '') IS NOT NULL" in q
    assert "make_interval(mins => %(grace)s)" in q          # grace fallback
    assert '"scraped_at" >= %(since)s' in q                   # forward-only
    assert "FOR UPDATE SKIP LOCKED" in q and "LIMIT %(limit)s" in q


def test_no_grace_no_since():
    q = C.build_select(C.BY_NAME["twitter_posts"], use_since=False, use_grace=False)
    assert "%(since)s" not in q and "%(grace)s" not in q


def test_title_and_body_are_joined():
    q = C.build_select(C.BY_NAME["reddit_posts"])
    assert "CONCAT_WS(E'\\n', \"title\", \"body\")" in q


def test_reserved_word_column_is_quoted():
    assert '"desc"' in C.build_select(C.BY_NAME["tiktok_posts"])


def test_updates_only_touch_pending_rows():
    assert C.build_update(C.BY_NAME["twitter_posts"]).endswith("AND entities IS NULL")
    m = C.build_update(C.BY_NAME["x_posts"])
    assert "||" in m and "NOT (entities ? 'entities')" in m   # merge keeps scraper metadata


def test_settings_from_env():
    s = C.Settings.from_env({"NER_SINCE": "2026-11-20T00:00:00Z", "NER_BATCH_SIZE": "4", "NER_ADD_HANDLES": "true",
                             "NER_TABLES": "twitter_posts, reddit_posts"})
    assert s.since.year == 2026 and s.batch_size == 4 and s.add_handles
    assert s.tables == ("twitter_posts", "reddit_posts")
