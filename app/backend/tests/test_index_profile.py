"""Offline tests for the T31 index-grain profile seam.

Covers:
- IndexGrainProfile shape validation (grain, trusted_channel_shape invariants)
- The chunk profile's copied values stay equal to the live
  retrieval_clients.SOURCE_FIELDS / ALLOWED_FILTER_FIELDS constants (drift
  guard -- see index_profile.py's module docstring for why they're a copy,
  not an import)
- get_index_grain_profile() resolution + error for an unknown grain
- id_builder correctness for both grains, against T30's confirmed _id shapes
- AppConfig.index_grain: default, both values validate, an invalid value
  raises ValueError the same way other RAG_* AppConfig knobs do
- env_config.app_config_from_env() reads RAG_INDEX_GRAIN
- Article-grain required_hit_fields (T32): the real always-populated-by-the-
  ingester field set, and that null-by-design fields are excluded
- Inertness (T32 update): retrieval_clients.py / reasoning.py still do not
  reference index_profile (T32 only touches SearchHit parsing in
  retrieval.py); retrieval.py itself now does, by design -- see
  TestChunkGrainDefaultStillInertForUntouchedModules

SearchHit.from_opensearch()'s own grain-aware parsing tests (both grains,
including real T30 sample-doc fixtures) live in
tests/test_search_hit_grain_parsing.py (T32), not this file -- this file
stays scoped to the profile module itself.
"""

from __future__ import annotations

import os
import sys
from types import ModuleType
from unittest.mock import MagicMock

import pytest

_backend_dir = os.path.join(os.path.dirname(__file__), "..")
if _backend_dir not in sys.path:
    sys.path.insert(0, _backend_dir)

# ── Minimal FastAPI / Pydantic stubs (app_support.py pulls in pipeline.py,
# which needs these to import cleanly offline -- same pattern as
# test_trusted_bm25.py / test_metadata_prefilter.py). ── #


class _FastAPIStub:
    def __init__(self, **kwargs):
        pass

    def _route_decorator(self, *args, **kwargs):
        def decorator(func):
            return func

        return decorator

    get = post = delete = put = _route_decorator

    def add_middleware(self, *args, **kwargs):
        pass


class _BaseModel:
    def __init_subclass__(cls, **kwargs):
        super().__init_subclass__(**kwargs)

    def __init__(self, **data):
        for k, v in data.items():
            object.__setattr__(self, k, v)

    @property
    def model_fields(self):
        return {}


sys.modules["fastapi"] = ModuleType("fastapi")
sys.modules["fastapi"].FastAPI = _FastAPIStub
sys.modules["fastapi.middleware.cors"] = MagicMock()
sys.modules["pydantic"] = MagicMock()
sys.modules["pydantic"].BaseModel = _BaseModel
sys.modules["pydantic.main"] = MagicMock()
sys.modules["pydantic.fields"] = MagicMock()

from rag_pipeline_updated.index_profile import (
    ARTICLE_GRAIN_PROFILE,
    CHUNK_GRAIN_PROFILE,
    DEFAULT_INDEX_GRAIN,
    INDEX_GRAIN_PROFILES,
    VALID_INDEX_GRAINS,
    IndexGrainConfigError,
    IndexGrainProfile,
    get_index_grain_profile,
)
from rag_pipeline_updated.retrieval_clients import (
    ALLOWED_FILTER_FIELDS,
    DATE_FILTER_FIELDS,
    FLOAT_FILTER_FIELDS,
    GEO_FILTER_FIELDS,
    INTEGER_FILTER_FIELDS,
    KEYWORD_FILTER_FIELDS,
    SOURCE_FIELDS,
)
from rag_pipeline_updated.app_support import AppConfig


class TestIndexGrainProfileShape:
    def test_grain_must_be_chunk_or_article(self):
        with pytest.raises(IndexGrainConfigError):
            IndexGrainProfile(
                grain="paragraph",
                source_fields=(),
                field_map={},
                article_id_type="int",
                id_builder=lambda source: "",
                required_hit_fields=frozenset(),
                adjacent_expansion_enabled=False,
                trusted_channel_shape="separate_index",
                trusted_source_table_value=None,
                filter_field_whitelist=frozenset(),
                filter_field_types={},
            )

    def test_trusted_channel_shape_must_be_known(self):
        with pytest.raises(IndexGrainConfigError):
            IndexGrainProfile(
                grain="chunk",
                source_fields=(),
                field_map={},
                article_id_type="int",
                id_builder=lambda source: "",
                required_hit_fields=frozenset(),
                adjacent_expansion_enabled=False,
                trusted_channel_shape="cross_cluster",
                trusted_source_table_value=None,
                filter_field_whitelist=frozenset(),
                filter_field_types={},
            )

    def test_same_index_filtered_requires_source_table_value(self):
        with pytest.raises(IndexGrainConfigError):
            IndexGrainProfile(
                grain="article",
                source_fields=(),
                field_map={},
                article_id_type="str",
                id_builder=lambda source: "",
                required_hit_fields=frozenset(),
                adjacent_expansion_enabled=False,
                trusted_channel_shape="same_index_filtered",
                trusted_source_table_value=None,
                filter_field_whitelist=frozenset(),
                filter_field_types={},
            )

    def test_separate_index_allows_no_source_table_value(self):
        # Should not raise.
        IndexGrainProfile(
            grain="chunk",
            source_fields=(),
            field_map={},
            article_id_type="int",
            id_builder=lambda source: "",
            required_hit_fields=frozenset(),
            adjacent_expansion_enabled=True,
            trusted_channel_shape="separate_index",
            trusted_source_table_value=None,
            filter_field_whitelist=frozenset(),
            filter_field_types={},
        )

    def test_profile_is_frozen(self):
        import dataclasses

        with pytest.raises(dataclasses.FrozenInstanceError):
            CHUNK_GRAIN_PROFILE.grain = "article"

    def test_article_id_type_must_be_int_or_str(self):
        with pytest.raises(IndexGrainConfigError):
            IndexGrainProfile(
                grain="chunk",
                source_fields=(),
                field_map={},
                article_id_type="uuid",
                id_builder=lambda source: "",
                required_hit_fields=frozenset(),
                adjacent_expansion_enabled=False,
                trusted_channel_shape="separate_index",
                trusted_source_table_value=None,
                filter_field_whitelist=frozenset(),
                filter_field_types={},
            )

    def test_chunk_article_id_type_is_int(self):
        assert CHUNK_GRAIN_PROFILE.article_id_type == "int"

    def test_article_article_id_type_is_int(self):
        # Corrected post-T32 (2026-08-06): OpenSearch's "keyword" MAPPING
        # type name for article_id does not mean the _source JSON value is a
        # string -- _source is stored verbatim as originally indexed, and
        # live recon (5/5 sampled full-articles-v1 docs) shows article_id is
        # a JSON int in every one. See index_profile.py's article_id_type
        # field comment for the full correction note.
        assert ARTICLE_GRAIN_PROFILE.article_id_type == "int"

    def test_profile_is_hashable_despite_dict_field_map(self):
        # Regression guard (review finding #5): frozen=True + default eq=True
        # would otherwise make hash(profile) raise TypeError because
        # field_map is a plain dict. field_map is excluded via
        # field(compare=False) specifically so this works.
        hash(CHUNK_GRAIN_PROFILE)
        hash(ARTICLE_GRAIN_PROFILE)


class TestChunkProfileMatchesLiveConstants:
    """Drift guard: the chunk profile's copied values must stay equal to the
    real constants actually used by the live chunk-grain query path."""

    def test_source_fields_equal_retrieval_clients_source_fields(self):
        assert CHUNK_GRAIN_PROFILE.source_fields == SOURCE_FIELDS

    def test_filter_whitelist_equal_allowed_filter_fields(self):
        assert CHUNK_GRAIN_PROFILE.filter_field_whitelist == ALLOWED_FILTER_FIELDS

    def test_filter_field_types_key_set_equals_allowed_filter_fields(self):
        # T37 drift guard: filter_field_types is a hand-copied literal in
        # index_profile.py (see its own comment for why an import from
        # retrieval_clients.py would create a real circular import). This
        # pins its key set equal to the live ALLOWED_FILTER_FIELDS union so
        # the two modules cannot silently diverge.
        assert set(CHUNK_GRAIN_PROFILE.filter_field_types) == ALLOWED_FILTER_FIELDS

    def test_filter_field_types_categories_match_live_frozensets(self):
        # Same drift guard, broken out by category so a field miscategorized
        # between e.g. KEYWORD and INTEGER (present in the right whitelist
        # but the wrong type) is also caught, not just whitelist membership.
        types = CHUNK_GRAIN_PROFILE.filter_field_types
        for name in KEYWORD_FILTER_FIELDS:
            assert types[name] == "keyword", name
        for name in INTEGER_FILTER_FIELDS:
            assert types[name] == "integer", name
        for name in FLOAT_FILTER_FIELDS:
            assert types[name] == "float", name
        for name in DATE_FILTER_FIELDS:
            assert types[name] == "date", name
        for name in GEO_FILTER_FIELDS:
            assert types[name] == "geo", name

    def test_grain_name(self):
        assert CHUNK_GRAIN_PROFILE.grain == "chunk"

    def test_adjacent_expansion_enabled_today(self):
        assert CHUNK_GRAIN_PROFILE.adjacent_expansion_enabled is True

    def test_trusted_channel_is_separate_index_today(self):
        assert CHUNK_GRAIN_PROFILE.trusted_channel_shape == "separate_index"
        assert CHUNK_GRAIN_PROFILE.trusted_source_table_value is None

    def test_field_map_covers_url_text_heading(self):
        assert CHUNK_GRAIN_PROFILE.field_map == {
            "url": "sourceurl",
            "text": "chunk_text",
            "heading": "heading",
        }

    def test_required_hit_fields_matches_from_opensearch_required_set(self):
        # Mirrors the fields SearchHit.from_opensearch() treats as required
        # today (retrieval.py ~line 99-153): chunk_id, article_id,
        # chunk_number, chunk_count, sourceurl, content_hash, heading,
        # chunk_text. source_domain/source_table are optional/defaulted there.
        assert CHUNK_GRAIN_PROFILE.required_hit_fields == frozenset(
            {
                "chunk_id",
                "article_id",
                "chunk_number",
                "chunk_count",
                "sourceurl",
                "content_hash",
                "heading",
                "chunk_text",
            }
        )


class TestArticleProfilePlaceholders:
    """Article-grain values that a later task explicitly owns must stay
    empty/inert placeholders, not guessed values."""

    def test_grain_name(self):
        assert ARTICLE_GRAIN_PROFILE.grain == "article"

    def test_filter_whitelist_is_t37_populated_not_a_placeholder(self):
        # T37 landed: the article-grain whitelist is now the real,
        # ground-truth-verified categorization (plan.md's T37 entry /
        # .pair/log.md's "T37 scoping, ground-truth verified"), not the T31
        # empty placeholder. Full category-by-category coverage lives in
        # TestArticleFilterFieldTypes below.
        assert ARTICLE_GRAIN_PROFILE.filter_field_whitelist != frozenset()
        assert len(ARTICLE_GRAIN_PROFILE.filter_field_whitelist) == 45

    def test_adjacent_expansion_forced_off(self):
        # Fixed by requirements.md, not a placeholder.
        assert ARTICLE_GRAIN_PROFILE.adjacent_expansion_enabled is False

    def test_trusted_channel_shape_fixed_by_requirements(self):
        assert ARTICLE_GRAIN_PROFILE.trusted_channel_shape == "same_index_filtered"
        assert ARTICLE_GRAIN_PROFILE.trusted_source_table_value == "scraped_articles_trusted"

    def test_field_map_covers_url_text_heading(self):
        assert ARTICLE_GRAIN_PROFILE.field_map == {
            "url": "url",
            "text": "content",
            "heading": "title",
        }

    def test_source_fields_include_t30_recon_fields(self):
        for name in ("article_id", "source_table", "url", "title", "content", "published_at", "gkg", "gdelt"):
            assert name in ARTICLE_GRAIN_PROFILE.source_fields

    def test_embedding_excluded_from_source_fields(self):
        # Review finding #1 (HIGH): requesting the 1024-float knn_vector in
        # _source would bloat every hit response for data never read back.
        # Vector search itself uses a "knn" query clause, not _source.
        assert "embedding" not in ARTICLE_GRAIN_PROFILE.source_fields

    def test_title_raw_excluded_from_source_fields(self):
        # Review finding #2: "title.raw" is a multi-field of "title", not a
        # projectable _source key -- OpenSearch silently ignores requesting
        # it, which would mislead T37 into thinking it's usable here.
        assert "title.raw" not in ARTICLE_GRAIN_PROFILE.source_fields


class TestArticleRequiredHitFields:
    """T32: article-grain required_hit_fields is no longer a placeholder --
    verify the exact set SearchHit.from_opensearch() (retrieval.py) treats as
    non-blank-required at article grain, and that it matches the ingester's
    always-populated fields (opensearch_article_ingest.py's build_document)
    rather than the fields the ingester explicitly writes as null."""

    def test_required_hit_fields_matches_always_populated_ingester_fields(self):
        # "content" is deliberately NOT in this set despite being always
        # populated by the ingester at T32's sample time: live production
        # traffic has since surfaced real article-grain hits with a
        # genuinely blank content field, and losing an entire search's hits
        # over one drifted document (present_but_possibly_blank_string still
        # required the field to be non-required to be reached) was worse
        # than tolerating a blank snippet -- see ARTICLE_GRAIN_PROFILE's own
        # comment and test_search_hit_grain_parsing.py's
        # test_blank_content_does_not_raise.
        assert ARTICLE_GRAIN_PROFILE.required_hit_fields == frozenset(
            {"article_id", "source_table", "url", "title", "content_hash"}
        )

    def test_null_by_design_ingester_fields_are_not_required(self):
        # author/language/country/category/tags/published_at are explicitly
        # null-by-design in the ingester (per requirements.md's Track B brief
        # and live full-articles-v1 recon) and must never be required.
        for name in ("author", "language", "country", "category", "tags", "published_at"):
            assert name not in ARTICLE_GRAIN_PROFILE.required_hit_fields


class TestArticleFilterFieldTypes:
    """T37: article-grain metadata-filter whitelist + type dispatch, pinned
    to the exact ground-truth categorization in plan.md's T37 entry /
    .pair/log.md's "T37 scoping, ground-truth verified" entry (2026-08-06),
    verified live against full-articles-v1's actual _mapping AND a real
    sample document's _source."""

    def test_whitelist_size(self):
        assert len(ARTICLE_GRAIN_PROFILE.filter_field_whitelist) == 45

    def test_keyword_fields(self):
        expected = {
            "source_table", "source_domain", "url", "author", "language",
            "country", "category", "tags", "ingest_version", "embedding_model",
            "schema_version", "content_hash",
            "gdelt.actor1_name", "gdelt.actor2_name", "gdelt.actor1_country",
            "gdelt.actor2_country", "gdelt.event_code", "gdelt.event_base_code",
            "gdelt.event_root_code", "gdelt.action_country", "gdelt.action_location",
            "gdelt.globaleventid",
            "gkg.themes", "gkg.persons", "gkg.organizations", "gkg.all_names",
            "gkg.locations_name", "gkg.locations_country_code", "gkg.locations_adm1",
        }
        for name in expected:
            assert ARTICLE_GRAIN_PROFILE.filter_field_types[name] == "keyword", name

    def test_integer_fields(self):
        expected = {"article_id", "gdelt.quad_class", "mentions.count", "gkg.tone.word_count"}
        for name in expected:
            assert ARTICLE_GRAIN_PROFILE.filter_field_types[name] == "integer", name

    def test_float_fields(self):
        expected = {
            "mentions.avg_confidence", "mentions.avg_tone", "gkg.tone.tone",
            "gkg.tone.positive_score", "gkg.tone.negative_score", "gkg.tone.polarity",
            "gkg.tone.activity_reference_density", "gkg.tone.self_group_reference_density",
        }
        for name in expected:
            assert ARTICLE_GRAIN_PROFILE.filter_field_types[name] == "float", name

    def test_date_fields(self):
        assert ARTICLE_GRAIN_PROFILE.filter_field_types["ingested_at"] == "date"
        assert ARTICLE_GRAIN_PROFILE.filter_field_types["updated_at"] == "date"

    def test_geo_fields(self):
        assert ARTICLE_GRAIN_PROFILE.filter_field_types["gdelt.action_geo"] == "geo"
        assert ARTICLE_GRAIN_PROFILE.filter_field_types["gkg.locations_geo"] == "geo"

    def test_globaleventid_trap_is_keyword_not_integer(self):
        # The subtle trap: gdelt.globaleventid looks numeric but is a JSON
        # STRING in the live _source (e.g. "1311918680") -- must be keyword,
        # unlike chunk grain's own top-level "globaleventid" (integer).
        assert ARTICLE_GRAIN_PROFILE.filter_field_types["gdelt.globaleventid"] == "keyword"

    def test_tone_word_count_trap_is_integer_not_float(self):
        # The other subtle trap: gkg.tone.word_count is integer despite
        # sharing the "gkg.tone." prefix with its float siblings.
        assert ARTICLE_GRAIN_PROFILE.filter_field_types["gkg.tone.word_count"] == "integer"

    def test_published_at_excluded_from_whitelist(self):
        # Always-null by design in the live sample doc -- must never be
        # filterable, despite existing (type=date) in the mapping.
        assert "published_at" not in ARTICLE_GRAIN_PROFILE.filter_field_whitelist

    def test_title_raw_excluded_from_whitelist(self):
        # Deliberate judgment call (plan.md): filterable but non-projectable
        # -- left out for this task.
        assert "title.raw" not in ARTICLE_GRAIN_PROFILE.filter_field_whitelist

    def test_chunk_only_fields_excluded_from_whitelist(self):
        chunk_only = {
            "chunk_id", "chunk_number", "chunk_count", "heading_source",
            "chunker_version", "scraped_at", "indexed_at",
            "risk.event_type", "risk.threat_level", "risk.region", "risk.state", "risk.city",
            "sourceurl", "globaleventid",
        }
        for name in chunk_only:
            assert name not in ARTICLE_GRAIN_PROFILE.filter_field_whitelist, name


class TestIdBuilders:
    def test_chunk_id_builder_matches_lineage_format(self):
        source = {"source_table": "scraped_articles", "article_id": 123, "chunk_number": 4}
        assert CHUNK_GRAIN_PROFILE.id_builder(source) == "scraped_articles-123-0004"

    def test_chunk_id_builder_defaults_missing_source_table(self):
        source = {"article_id": 5, "chunk_number": 0}
        assert CHUNK_GRAIN_PROFILE.id_builder(source) == "scraped_articles-5-0000"

    def test_article_id_builder_matches_t30_recon_examples(self):
        assert ARTICLE_GRAIN_PROFILE.id_builder(
            {"source_table": "scraped_articles", "article_id": "1"}
        ) == "scraped_articles-1"
        assert ARTICLE_GRAIN_PROFILE.id_builder(
            {"source_table": "scraped_articles_trusted", "article_id": "42"}
        ) == "scraped_articles_trusted-42"

    def test_chunk_id_builder_raises_module_error_type_on_malformed_source(self):
        # Review finding #6: must raise IndexGrainConfigError (this module's
        # convention), not a bare KeyError/ValueError, so a future caller
        # (e.g. T32's _id validation) can catch one error type.
        with pytest.raises(IndexGrainConfigError):
            CHUNK_GRAIN_PROFILE.id_builder({"article_id": 5})  # missing chunk_number
        with pytest.raises(IndexGrainConfigError):
            CHUNK_GRAIN_PROFILE.id_builder({"article_id": 5, "chunk_number": "not-a-number"})

    def test_article_id_builder_raises_module_error_type_on_malformed_source(self):
        with pytest.raises(IndexGrainConfigError):
            ARTICLE_GRAIN_PROFILE.id_builder({"article_id": "5"})  # missing source_table


class TestGetIndexGrainProfile:
    def test_chunk_resolves(self):
        assert get_index_grain_profile("chunk") is CHUNK_GRAIN_PROFILE

    def test_article_resolves(self):
        assert get_index_grain_profile("article") is ARTICLE_GRAIN_PROFILE

    def test_unknown_grain_raises_valueerror(self):
        with pytest.raises(ValueError):
            get_index_grain_profile("paragraph")

    def test_unknown_grain_raises_index_grain_config_error(self):
        with pytest.raises(IndexGrainConfigError):
            get_index_grain_profile("")

    def test_registry_and_constants_agree(self):
        assert set(INDEX_GRAIN_PROFILES) == VALID_INDEX_GRAINS == {"chunk", "article"}
        assert DEFAULT_INDEX_GRAIN == "chunk"


class TestAppConfigIndexGrain:
    def test_default_is_chunk(self):
        assert AppConfig().index_grain == "chunk"

    def test_default_validates(self):
        AppConfig().validate()  # must not raise

    def test_article_value_validates(self):
        AppConfig(index_grain="article").validate()  # must not raise

    def test_invalid_value_raises_valueerror(self):
        with pytest.raises(ValueError):
            AppConfig(index_grain="paragraph").validate()

    def test_index_profile_accessor_returns_chunk_profile_by_default(self):
        assert AppConfig().index_profile() is CHUNK_GRAIN_PROFILE

    def test_index_profile_accessor_returns_article_profile(self):
        assert AppConfig(index_grain="article").index_profile() is ARTICLE_GRAIN_PROFILE

    def test_index_profile_accessor_raises_for_invalid_grain(self):
        with pytest.raises(ValueError):
            AppConfig(index_grain="paragraph").index_profile()


class TestEnvConfigIndexGrain:
    def test_defaults_to_chunk_when_unset(self, monkeypatch):
        monkeypatch.delenv("RAG_INDEX_GRAIN", raising=False)
        from news_backend.services.env_config import app_config_from_env

        assert app_config_from_env().index_grain == "chunk"

    def test_reads_article_from_env(self, monkeypatch):
        monkeypatch.setenv("RAG_INDEX_GRAIN", "article")
        from news_backend.services.env_config import app_config_from_env

        assert app_config_from_env().index_grain == "article"

    def test_invalid_env_value_is_deferred_to_validate(self, monkeypatch):
        # env_config itself does not validate the enum (matches the existing
        # pattern for e.g. RAG_RERANKER_STYLE) -- the raise happens at
        # AppConfig.validate()/build_pipeline_from_config time.
        monkeypatch.setenv("RAG_INDEX_GRAIN", "paragraph")
        from news_backend.services.env_config import app_config_from_env

        cfg = app_config_from_env()
        assert cfg.index_grain == "paragraph"
        with pytest.raises(ValueError):
            cfg.validate()


class TestChunkGrainDefaultStillInertForUntouchedModules:
    """T32 deliberately makes retrieval.py profile-driven (SearchHit.from_opensearch
    now imports index_profile for its default CHUNK_GRAIN_PROFILE parameter) --
    the old TestZeroBehaviourChangeForChunkGrain.test_retrieval_module_does_not_reference_index_profile
    assertion is EXPECTED to no longer hold and was flagged for deletion in
    T31's own docstring (review finding #4). retrieval_clients.py and
    reasoning.py are NOT touched by T32 (only SearchHit's shape/parsing is in
    scope), so their zero-reference guard still holds and is kept."""

    def test_retrieval_clients_module_does_not_reference_index_profile(self):
        import rag_pipeline_updated.retrieval_clients as retrieval_clients_module

        with open(retrieval_clients_module.__file__) as f:
            assert "index_profile" not in f.read()

    def test_reasoning_module_does_not_reference_index_profile(self):
        import rag_pipeline_updated.reasoning as reasoning_module

        with open(reasoning_module.__file__) as f:
            assert "index_profile" not in f.read()

    def test_retrieval_module_now_references_index_profile(self):
        # Inverse of the deleted T31-era guard: documents that this is the
        # intended T32 outcome, not an accidental drift.
        import rag_pipeline_updated.retrieval as retrieval_module

        with open(retrieval_module.__file__) as f:
            assert "index_profile" in f.read()
