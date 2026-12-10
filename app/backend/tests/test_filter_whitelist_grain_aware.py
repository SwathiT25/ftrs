"""T37: per-grain metadata-filter whitelist + type dispatch.

Proves the DONE WHEN criteria from plan.md's T37 entry:
- chunk grain's filter behavior is unchanged (calling through the now
  profile-aware build_filter_clauses/sanitize_metadata_filters, defaulting to
  CHUNK_GRAIN_PROFILE) -- mirrors a few of tests/test_metadata_prefilter.py's
  own cases as an additional byte-identical-behavior proof (that file itself
  is off-limits and is verified passing unchanged by the full-suite run, not
  re-asserted here).
- article grain: each of the 5 categories (keyword/integer/float/date/geo)
  accepts a valid filter and rejects a wrong-shaped one; gdelt.globaleventid
  accepts a STRING value (proving the subtle trap was actually implemented,
  not just documented in index_profile.py's comments); a chunk-grain-only
  field at article grain is dropped via sanitize_metadata_filters with a
  warning, not a raise; a genuinely nonexistent field name is dropped with a
  warning at both grains.

Do not touch social pipeline, apply live services, or commit.
"""

from __future__ import annotations

import os
import sys

import pytest

_backend_dir = os.path.join(os.path.dirname(__file__), "..")
if _backend_dir not in sys.path:
    sys.path.insert(0, _backend_dir)

from rag_pipeline_updated.index_profile import ARTICLE_GRAIN_PROFILE, CHUNK_GRAIN_PROFILE
from rag_pipeline_updated.retrieval import RetrievalValidationError
from rag_pipeline_updated.retrieval_clients import (
    build_filter_clauses,
    sanitize_metadata_filters,
)


class TestChunkGrainUnchangedThroughProfileAwareFunctions:
    """Mirrors a subset of test_metadata_prefilter.py's own cases, calling
    through the new profile-aware signatures with no profile= passed (and,
    separately, with profile=CHUNK_GRAIN_PROFILE passed explicitly) -- both
    must behave identically to the pre-T37 module-level-frozenset logic."""

    def test_keyword_term_clause_default_profile(self):
        assert build_filter_clauses({"source_domain": "example.com"}) == [
            {"term": {"source_domain": "example.com"}}
        ]

    def test_keyword_term_clause_explicit_chunk_profile(self):
        assert build_filter_clauses(
            {"source_domain": "example.com"}, profile=CHUNK_GRAIN_PROFILE
        ) == [{"term": {"source_domain": "example.com"}}]

    def test_integer_terms_clause(self):
        assert build_filter_clauses({"article_id": [1, 2, 3]}) == [
            {"terms": {"article_id": [1, 2, 3]}}
        ]

    def test_date_range_clause(self):
        assert build_filter_clauses({"scraped_at": {"gte": "2026-01-01"}}) == [
            {"range": {"scraped_at": {"gte": "2026-01-01"}}}
        ]

    def test_geo_clause(self):
        clauses = build_filter_clauses(
            {"gdelt.action_geo": {"lat": 28.6139, "lon": 77.209, "distance": "50km"}}
        )
        assert clauses == [
            {
                "geo_distance": {
                    "distance": "50km",
                    "gdelt.action_geo": {"lat": 28.6139, "lon": 77.209},
                }
            }
        ]

    def test_unsupported_field_still_raises_same_message(self):
        with pytest.raises(RetrievalValidationError, match="unsupported metadata filter field"):
            build_filter_clauses({"totally_made_up_field": "x"})

    def test_sanitize_default_profile_matches_pre_t37_behavior(self):
        clean, dropped = sanitize_metadata_filters(
            {"risk.region": "SouthAsia", "made_up": "x"}
        )
        assert clean == {"risk.region": "SouthAsia"}
        assert dropped == ("made_up",)

    def test_article_only_field_rejected_at_chunk_grain(self):
        # gdelt.globaleventid only exists at article grain; chunk grain must
        # still reject it exactly as before.
        with pytest.raises(RetrievalValidationError, match="unsupported metadata filter field"):
            build_filter_clauses({"gdelt.globaleventid": "1311918680"})


class TestArticleGrainEachCategoryAcceptsValidRejectsWrongShape:
    def test_keyword_accepts_string_rejects_int(self):
        assert build_filter_clauses(
            {"source_domain": "example.com"}, profile=ARTICLE_GRAIN_PROFILE
        ) == [{"term": {"source_domain": "example.com"}}]
        with pytest.raises(RetrievalValidationError, match="non-blank string"):
            build_filter_clauses({"source_domain": 42}, profile=ARTICLE_GRAIN_PROFILE)

    def test_integer_accepts_int_rejects_string(self):
        assert build_filter_clauses(
            {"gdelt.quad_class": 2}, profile=ARTICLE_GRAIN_PROFILE
        ) == [{"term": {"gdelt.quad_class": 2}}]
        with pytest.raises(RetrievalValidationError, match="must be an integer"):
            build_filter_clauses({"gdelt.quad_class": "2"}, profile=ARTICLE_GRAIN_PROFILE)

    def test_float_accepts_number_rejects_string(self):
        assert build_filter_clauses(
            {"gkg.tone.tone": -1.5}, profile=ARTICLE_GRAIN_PROFILE
        ) == [{"term": {"gkg.tone.tone": -1.5}}]
        with pytest.raises(RetrievalValidationError, match="numeric"):
            build_filter_clauses({"gkg.tone.tone": "high"}, profile=ARTICLE_GRAIN_PROFILE)

    def test_date_accepts_string_rejects_range_with_non_date(self):
        assert build_filter_clauses(
            {"ingested_at": "2026-06-01"}, profile=ARTICLE_GRAIN_PROFILE
        ) == [{"term": {"ingested_at": "2026-06-01"}}]
        with pytest.raises(RetrievalValidationError, match="date string"):
            build_filter_clauses(
                {"ingested_at": {"gte": 20260601}}, profile=ARTICLE_GRAIN_PROFILE
            )

    def test_geo_accepts_valid_object_rejects_missing_keys(self):
        assert build_filter_clauses(
            {"gkg.locations_geo": {"lat": 1.0, "lon": 2.0, "distance": "10km"}},
            profile=ARTICLE_GRAIN_PROFILE,
        ) == [
            {"geo_distance": {"distance": "10km", "gkg.locations_geo": {"lat": 1.0, "lon": 2.0}}}
        ]
        with pytest.raises(RetrievalValidationError, match="lat, lon, distance"):
            build_filter_clauses(
                {"gkg.locations_geo": {"lat": 1.0, "lon": 2.0}}, profile=ARTICLE_GRAIN_PROFILE
            )

    def test_globaleventid_trap_accepts_string_not_int(self):
        # The subtle trap under live test, not just documented: nested
        # gdelt.globaleventid is KEYWORD at article grain (a JSON string in
        # the real _source), unlike chunk grain's own top-level
        # "globaleventid" (INTEGER).
        assert build_filter_clauses(
            {"gdelt.globaleventid": "1311918680"}, profile=ARTICLE_GRAIN_PROFILE
        ) == [{"term": {"gdelt.globaleventid": "1311918680"}}]
        with pytest.raises(RetrievalValidationError, match="non-blank string"):
            build_filter_clauses(
                {"gdelt.globaleventid": 1311918680}, profile=ARTICLE_GRAIN_PROFILE
            )

    def test_tone_word_count_trap_is_integer(self):
        assert build_filter_clauses(
            {"gkg.tone.word_count": 512}, profile=ARTICLE_GRAIN_PROFILE
        ) == [{"term": {"gkg.tone.word_count": 512}}]
        with pytest.raises(RetrievalValidationError, match="must be an integer"):
            build_filter_clauses(
                {"gkg.tone.word_count": 512.0}, profile=ARTICLE_GRAIN_PROFILE
            )


class TestDropWithWarningNotHardFailure:
    """The core T37 DONE WHEN: a field outside the active grain's whitelist
    is dropped with a visible degradation via sanitize_metadata_filters, at
    BOTH grains -- never a silent zero-match, never an unhandled raise."""

    def test_chunk_only_field_dropped_at_article_grain(self):
        clean, dropped = sanitize_metadata_filters(
            {"chunk_id": "scraped_articles-1-0000", "gdelt.globaleventid": "123"},
            profile=ARTICLE_GRAIN_PROFILE,
        )
        assert clean == {"gdelt.globaleventid": "123"}
        assert dropped == ("chunk_id",)

    def test_article_only_field_dropped_at_chunk_grain(self):
        clean, dropped = sanitize_metadata_filters(
            {"gkg.persons": "Jane Doe", "article_id": 42},
            profile=CHUNK_GRAIN_PROFILE,
        )
        assert clean == {"article_id": 42}
        assert dropped == ("gkg.persons",)

    def test_nonexistent_field_dropped_at_chunk_grain(self):
        clean, dropped = sanitize_metadata_filters(
            {"not_a_real_field": "x"}, profile=CHUNK_GRAIN_PROFILE
        )
        assert clean == {}
        assert dropped == ("not_a_real_field",)

    def test_nonexistent_field_dropped_at_article_grain(self):
        clean, dropped = sanitize_metadata_filters(
            {"not_a_real_field": "x"}, profile=ARTICLE_GRAIN_PROFILE
        )
        assert clean == {}
        assert dropped == ("not_a_real_field",)

    def test_published_at_dropped_at_article_grain_despite_existing_in_mapping(self):
        # published_at is deliberately excluded from the whitelist (always
        # null in the live index) -- must degrade, not silently "work" and
        # match zero documents.
        clean, dropped = sanitize_metadata_filters(
            {"published_at": "2026-01-01"}, profile=ARTICLE_GRAIN_PROFILE
        )
        assert clean == {}
        assert dropped == ("published_at",)


class TestPrefilterMetadataProfileAware:
    """T37 follow-up (found during architect verification, fixed rather than
    left as a known gap): prefilter_metadata's own internal
    build_filter_clauses call was not in T37's original function-threading
    list and defaulted to CHUNK_GRAIN_PROFILE unconditionally. At article
    grain, a subquery with a legitimate article-only filter field (already
    correctly kept by sanitize_metadata_filters against the ARTICLE
    whitelist) would still be rejected by this call's CHUNK-grain whitelist
    check, raising RetrievalValidationError -- which
    HybridRetrievalPipeline._run_prefilter does not catch (only
    ExternalServiceError), so this was a real crash, not a degradation, for
    the exact feature T37 exists to enable. Fixed by giving
    prefilter_metadata an explicit defaulted `profile=` parameter (T35.5's
    convention) rather than reading self.profile -- this keeps
    tests/test_metadata_prefilter.py's off-limits unbound-MagicMock call
    unaffected (it never passes profile=, so it keeps defaulting to
    CHUNK_GRAIN_PROFILE exactly as before) while HybridRetrievalPipeline
    ._run_prefilter now passes profile=self.profile explicitly.
    """

    def test_article_only_field_no_longer_raises(self):
        # gkg.persons exists only in ARTICLE_GRAIN_PROFILE.filter_field_whitelist.
        # Before the fix, this raised RetrievalValidationError even though the
        # field is legitimate at article grain.
        clauses = build_filter_clauses(
            {"gkg.persons": "Jane Doe"}, profile=ARTICLE_GRAIN_PROFILE
        )
        assert clauses == [{"term": {"gkg.persons": "Jane Doe"}}]

    def test_article_only_field_still_rejected_at_default_chunk_profile(self):
        # Confirms the fix is genuinely profile-driven, not just permissive --
        # the same field is correctly rejected when no profile is passed
        # (chunk grain default), proving the whitelist is still enforced.
        with pytest.raises(RetrievalValidationError):
            build_filter_clauses({"gkg.persons": "Jane Doe"})

    def test_pipeline_prefilter_stage_passes_its_own_profile(self):
        # End-to-end proof through the actual call site
        # (HybridRetrievalPipeline._run_prefilter), not just the underlying
        # function -- constructs a real backend and pipeline at article
        # grain, with a subquery whose metadata_filters contains an
        # article-only field, and confirms _run_prefilter does not raise.
        import sys as _sys
        from unittest.mock import MagicMock

        from rag_pipeline_updated.contracts import Subquery
        from rag_pipeline_updated.retrieval import HybridRetrievalPipeline, RetrievalConfig
        from rag_pipeline_updated.retrieval_clients import OpenSearchHTTPBackend, OpenSearchRetrievalConfig

        backend = OpenSearchHTTPBackend(
            OpenSearchRetrievalConfig(url="http://test:9200", index="full-articles-v1"),
            session=MagicMock(),
            profile=ARTICLE_GRAIN_PROFILE,
        )
        backend._post_ndjson = lambda path, lines: {
            "responses": [{"hits": {"hits": []}}]
        }
        embedder = MagicMock()
        embedder.embed.side_effect = lambda texts: [[0.1] * 1024 for _ in texts]
        pipeline = HybridRetrievalPipeline(
            embedder=embedder,
            backend=backend,
            config=RetrievalConfig(vector_dimension=1024),
            profile=ARTICLE_GRAIN_PROFILE,
        )
        subquery = Subquery(
            id="sq1",
            question="who is involved?",
            semantic_query="who is involved",
            keyword_query="involved",
            entities_and_aliases=(),
            date_range="2024-01-01",
            metadata_filters={"gkg.persons": "Jane Doe"},
            priority="MEDIUM",
            dependencies=(),
            purpose="test",
            expected_evidence=(),
            relevance_to_original_query="relevant",
        )
        result, degradation, requests = pipeline._run_prefilter([subquery])
        assert degradation == "sq1:zero_hits:metadata_bypassed"
        assert requests == 1
