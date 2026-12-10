"""Tests for the registry facts that drive the evidence projection and date scope.

Every value asserted here was measured against live `shaktidb_social` data, and four
of them contradicted what the registry claimed. The tests are offline - they assert
the REGISTRY and its consumers, not the database - so they pin the corrected values
in place without needing a connection.

The measurements, for whoever re-checks them:
  reddit   posted_at populated 30,748/31,531, matching scraped_at on 0 rows
  snapchat comments 10,862 / likes 7,115 / views 4,295 / shares 4,124 of 11,071
  snapchat 10,869 of 10,869 populated timestamps are exactly midnight
  pinterest posted_at populated on 0 of 593 rows
"""

from __future__ import annotations

import pytest

from app.agents.evidence_format import _metadata_suffix
from app.models.platforms import PLATFORMS
from app.retrieval import query_scope

# What embed_ingest.py concatenates, and therefore what the tsvector covers, on the
# platforms where the primary text column is NOT the whole matched text.
CONCATENATED = {
    "reddit_posts": ("title", "body"),
    "snapchat_posts": ("title", "caption"),
    "linkedin_posts": ("title", "main_text"),
    "youtube_videos": ("video_title", "video_description"),
    "pinterest_posts": ("title", "description"),
}


@pytest.fixture(autouse=True)
def _clear_scope():
    query_scope.set_date_range(None, None)
    yield
    query_scope.set_date_range(None, None)


class TestDisplayTextExpr:
    @pytest.mark.parametrize("table", sorted(CONCATENATED))
    def test_both_matched_columns_reach_the_projection(self, table):
        """The Analyst was shown one column of the text retrieval matched on -
        reddit 65 of 3,241 chars on average, across 26,577 of 31,531 rows."""
        expr = PLATFORMS[table].text_expr()
        for col in CONCATENATED[table]:
            assert col in expr, f"{table}: {col!r} missing from {expr!r}"

    @pytest.mark.parametrize("table", sorted(CONCATENATED))
    def test_concatenation_is_null_safe(self, table):
        """A NULL in either column must not blank the whole row - some rows have a
        blank primary column and a populated secondary one."""
        assert PLATFORMS[table].text_expr().count("coalesce") >= 2

    def test_unaffected_platforms_keep_their_single_column(self):
        for table in ("facebook_posts", "instagram_posts", "telegram_posts",
                       "twitter_posts", "youtube_comments"):
            spec = PLATFORMS[table]
            assert spec.display_text_expr is None
            assert spec.text_expr() == spec.embedded_text_col

    def test_text_expr_defaults_to_the_primary_column(self):
        spec = PLATFORMS["twitter_posts"]
        assert spec.text_expr() == "text"


class TestDateScopeExemptions:
    def test_pinterest_is_exempt_because_it_has_no_timestamps(self):
        """posted_at exists but is populated on 0 of 593 rows, so `posted_at >= X`
        is never true and filtering silently removes the platform entirely."""
        spec = PLATFORMS["pinterest_posts"]
        assert spec.timestamp_missing is True
        query_scope.set_date_range("2026-01-01", "2026-01-31")
        assert query_scope.sql_filter(spec) == ("", [])

    def test_reddit_is_filterable_again(self):
        spec = PLATFORMS["reddit_posts"]
        assert spec.timestamp_is_estimated is False
        query_scope.set_date_range("2026-01-01", "2026-01-31")
        sql, params = query_scope.sql_filter(spec)
        assert sql and params == ["2026-01-01", "2026-01-31"]

    def test_missing_and_estimated_are_distinct_flags(self):
        """Both suppress filtering, but only `estimated` also means the value must
        not be presented as a real posting time. Collapsing them would either
        mislabel a NULL timestamp or silently drop a platform from every query."""
        pin = PLATFORMS["pinterest_posts"]
        assert pin.timestamp_missing and not pin.timestamp_is_estimated
        assert "ts=SCRAPE-TIME-NOT-POST-TIME" not in _metadata_suffix(
            {"platform": "pinterest", "timestamp_is_estimated": pin.timestamp_is_estimated})

    def test_no_platform_is_exempt_without_a_scope_set(self):
        for spec in PLATFORMS.values():
            assert query_scope.sql_filter(spec) == ("", [])


class TestCorrectedQuirkFlags:
    def test_snapchat_engagement_is_reported(self):
        """While this was False, evidence_format emitted
        `engagement=not-tracked-on-this-platform`, which the Analyst prompt reads as
        an absence of MEASUREMENT and refuses to compare - for a platform with four
        populated metrics."""
        assert PLATFORMS["snapchat_posts"].has_engagement_signal is True
        suffix = _metadata_suffix({
            "platform": "snapchat", "engagement": {"likes": 12, "comments": 3},
            "engagement_available": True,
        })
        assert "engagement:likes=12,comments=3" in suffix
        assert "not-tracked-on-this-platform" not in suffix

    def test_snapchat_timestamps_are_date_only(self):
        """All 10,869 populated timestamps are exactly midnight, so the
        time-of-day is an artifact."""
        assert PLATFORMS["snapchat_posts"].timestamp_precision == "date_only"
        suffix = _metadata_suffix({"platform": "snapchat", "timestamp_precision": "date_only"})
        assert "ts-precision=date-only" in suffix

    def test_reddit_no_longer_claims_scrape_time(self):
        assert PLATFORMS["reddit_posts"].timestamp_is_estimated is False
        suffix = _metadata_suffix({"platform": "reddit", "timestamp_is_estimated": False})
        assert "SCRAPE-TIME-NOT-POST-TIME" not in suffix

    def test_reddit_still_reports_no_engagement(self):
        """Unchanged and correct: the reddit schema carries no engagement columns at
        all, which is different from snapchat's collection gap."""
        spec = PLATFORMS["reddit_posts"]
        assert spec.has_engagement_signal is False
        assert spec.engagement_cols == {}
        assert "engagement=not-tracked-on-this-platform" in _metadata_suffix(
            {"platform": "reddit", "engagement_available": False})

    def test_linkedin_precision_unchanged(self):
        """99.3% midnight. Note `date_confidence` in that table claims `exact` for
        all 4,350 populated rows and is not trustworthy - the flag is right, the
        column is not."""
        assert PLATFORMS["linkedin_posts"].timestamp_precision == "date_only"
