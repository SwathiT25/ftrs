"""T32: grain-aware SearchHit.from_opensearch() parsing tests.

Covers:
- Chunk grain (default profile, no call-site change): every observable
  behaviour of SearchHit.from_opensearch() is unchanged from pre-T32 --
  required fields, the chunk_id/_id lineage check, invalid-chunk-position
  rejection, source_table default-fallback, heading's historical
  blank-allowed leniency, and score validation all still raise/pass on
  exactly the same inputs as before.
- Article grain: parses the two REAL full-articles-v1 documents pulled live
  from OpenSearch for this task (tests/fixtures/full_articles_v1_*.json --
  one scraped_articles doc, one scraped_articles_trusted doc; content/title
  trimmed for fixture size, all other fields and types verbatim from the
  live cluster), asserts doc_id/url/document-text/heading mapping, asserts
  chunk_id/chunk_number/chunk_count are None, and asserts required-field
  rejection (missing url/title/content_hash/article_id/source_table) raises
  RetrievalValidationError while the ingester's null-by-design fields
  (author/language/country/category/tags/published_at) are allowed to be
  None without error, same as "content" (dropped from required_hit_fields
  after live production data drifted from the T32 sample -- see
  ARTICLE_GRAIN_PROFILE's own comment).
- doc_id: chunk grain doc_id == chunk_id; article grain doc_id ==
  f"{source_table}-{article_id}" == hit._id, matching T30's confirmed id
  format.
"""

from __future__ import annotations

import copy
import json
import os

import pytest

_backend_dir = os.path.join(os.path.dirname(__file__), "..")
import sys

if _backend_dir not in sys.path:
    sys.path.insert(0, _backend_dir)

from rag_pipeline_updated.index_profile import ARTICLE_GRAIN_PROFILE, CHUNK_GRAIN_PROFILE
from rag_pipeline_updated.retrieval import RetrievalValidationError, SearchHit

_FIXTURES_DIR = os.path.join(os.path.dirname(__file__), "fixtures")


def _load_fixture(name: str) -> dict:
    with open(os.path.join(_FIXTURES_DIR, name)) as f:
        return json.load(f)


def _real_scraped_articles_hit() -> dict:
    return copy.deepcopy(_load_fixture("full_articles_v1_scraped_articles_sample.json"))


def _real_scraped_articles_trusted_hit() -> dict:
    return copy.deepcopy(_load_fixture("full_articles_v1_scraped_articles_trusted_sample.json"))


def _chunk_hit(**overrides) -> dict:
    source = {
        "chunk_id": "scraped_articles-1-0000",
        "article_id": 1,
        "source_table": "scraped_articles",
        "sourceurl": "http://example.com/1",
        "content_hash": "hash-1",
        "source_domain": "example.com",
        "chunk_number": 0,
        "chunk_count": 1,
        "heading": "Headline",
        "chunk_text": "Content",
    }
    source.update(overrides.pop("source_overrides", {}))
    hit = {
        "_id": overrides.pop("_id", "scraped_articles-1-0000"),
        "_source": source,
        "_score": overrides.pop("_score", 1.0),
    }
    hit.update(overrides)
    return hit


# ===================================================================== #
# Chunk grain: default profile, zero call-site changes, byte-identical
# behaviour to pre-T32.
# ===================================================================== #


class TestChunkGrainDefaultProfileUnchanged:
    def test_default_call_shape_parses_without_a_profile_argument(self):
        # No profile kwarg -- this is the exact call shape every existing
        # caller (retrieval_clients.py, news_service.py, existing tests) uses.
        hit = SearchHit.from_opensearch(_chunk_hit())
        assert hit.chunk_id == "scraped_articles-1-0000"
        assert hit.article_id == 1
        assert isinstance(hit.article_id, int)

    def test_explicit_chunk_profile_is_equivalent_to_default(self):
        raw = _chunk_hit()
        a = SearchHit.from_opensearch(raw)
        b = SearchHit.from_opensearch(raw, profile=CHUNK_GRAIN_PROFILE)
        assert a == b

    def test_doc_id_equals_chunk_id_at_chunk_grain(self):
        hit = SearchHit.from_opensearch(_chunk_hit())
        assert hit.doc_id == hit.chunk_id == "scraped_articles-1-0000"

    def test_chunk_number_and_count_populated(self):
        raw = _chunk_hit(source_overrides={"chunk_number": 2, "chunk_count": 5})
        raw["_source"]["chunk_id"] = "scraped_articles-1-0002"
        raw["_id"] = "scraped_articles-1-0002"
        hit = SearchHit.from_opensearch(raw)
        assert hit.chunk_number == 2
        assert hit.chunk_count == 5

    def test_missing_chunk_id_raises(self):
        raw = _chunk_hit()
        del raw["_source"]["chunk_id"]
        with pytest.raises(RetrievalValidationError):
            SearchHit.from_opensearch(raw)

    def test_id_mismatch_with_source_chunk_id_raises(self):
        raw = _chunk_hit(_id="scraped_articles-1-9999")
        with pytest.raises(RetrievalValidationError):
            SearchHit.from_opensearch(raw)

    def test_chunk_id_not_matching_deterministic_lineage_raises(self):
        raw = _chunk_hit()
        raw["_source"]["chunk_id"] = "scraped_articles-2-0000"  # article_id says 1
        raw["_id"] = "scraped_articles-2-0000"
        with pytest.raises(RetrievalValidationError, match="lineage"):
            SearchHit.from_opensearch(raw)

    def test_chunk_number_out_of_range_raises(self):
        raw = _chunk_hit(source_overrides={"chunk_number": 5, "chunk_count": 1})
        raw["_source"]["chunk_id"] = "scraped_articles-1-0005"
        raw["_id"] = "scraped_articles-1-0005"
        with pytest.raises(RetrievalValidationError, match="invalid chunk position"):
            SearchHit.from_opensearch(raw)

    def test_source_table_defaults_when_missing(self):
        raw = _chunk_hit()
        del raw["_source"]["source_table"]
        hit = SearchHit.from_opensearch(raw)
        assert hit.source_table == "scraped_articles"

    def test_heading_may_be_blank_string(self):
        # Historical leniency: heading is type-checked only, never required
        # non-blank, even though it's in required_hit_fields for presence.
        raw = _chunk_hit(source_overrides={"heading": ""})
        hit = SearchHit.from_opensearch(raw)
        assert hit.heading == ""

    def test_heading_wrong_type_raises(self):
        raw = _chunk_hit(source_overrides={"heading": None})
        with pytest.raises(RetrievalValidationError):
            SearchHit.from_opensearch(raw)

    def test_blank_chunk_text_raises(self):
        raw = _chunk_hit(source_overrides={"chunk_text": "   "})
        with pytest.raises(RetrievalValidationError):
            SearchHit.from_opensearch(raw)

    def test_blank_sourceurl_raises(self):
        raw = _chunk_hit(source_overrides={"sourceurl": ""})
        with pytest.raises(RetrievalValidationError):
            SearchHit.from_opensearch(raw)

    def test_missing_content_hash_raises(self):
        raw = _chunk_hit()
        del raw["_source"]["content_hash"]
        with pytest.raises(RetrievalValidationError):
            SearchHit.from_opensearch(raw)

    def test_article_id_must_be_strict_int_not_string(self):
        raw = _chunk_hit(source_overrides={"article_id": "1"})
        raw["_source"]["chunk_id"] = "scraped_articles-1-0000"
        with pytest.raises(RetrievalValidationError, match="integer"):
            SearchHit.from_opensearch(raw)

    def test_article_id_rejects_bool(self):
        raw = _chunk_hit(source_overrides={"article_id": True})
        with pytest.raises(RetrievalValidationError):
            SearchHit.from_opensearch(raw)

    def test_non_finite_score_raises(self):
        raw = _chunk_hit(_score=float("nan"))
        with pytest.raises(RetrievalValidationError):
            SearchHit.from_opensearch(raw)

    def test_source_domain_optional(self):
        raw = _chunk_hit()
        del raw["_source"]["source_domain"]
        hit = SearchHit.from_opensearch(raw)
        assert hit.source_domain is None

    def test_source_domain_wrong_type_raises(self):
        raw = _chunk_hit(source_overrides={"source_domain": 123})
        with pytest.raises(RetrievalValidationError):
            SearchHit.from_opensearch(raw)

    def test_hit_not_mapping_raises(self):
        with pytest.raises(RetrievalValidationError):
            SearchHit.from_opensearch("not-a-mapping")

    def test_source_not_mapping_raises(self):
        with pytest.raises(RetrievalValidationError):
            SearchHit.from_opensearch({"_source": "nope"})

    def test_source_field_holds_full_raw_source_dict(self):
        raw = _chunk_hit()
        hit = SearchHit.from_opensearch(raw)
        assert hit.source == raw["_source"]

    def test_document_text_combines_heading_and_chunk_text(self):
        hit = SearchHit.from_opensearch(_chunk_hit(source_overrides={"heading": "H", "chunk_text": "T"}))
        assert hit.document_text == "H\n\nT"


# ===================================================================== #
# Article grain: real T30 sample docs (live full-articles-v1 pulls).
# ===================================================================== #


class TestArticleGrainRealSampleDocs:
    def test_parses_real_scraped_articles_doc(self):
        raw = _real_scraped_articles_hit()
        hit = SearchHit.from_opensearch(raw, profile=ARTICLE_GRAIN_PROFILE)
        assert hit.doc_id == "scraped_articles-1" == raw["_id"]
        assert hit.article_id == 1
        assert hit.source_table == "scraped_articles"
        assert hit.sourceurl == raw["_source"]["url"]
        assert hit.chunk_text == raw["_source"]["content"]
        assert hit.heading == raw["_source"]["title"]
        assert hit.content_hash == raw["_source"]["content_hash"]

    def test_parses_real_scraped_articles_trusted_doc(self):
        raw = _real_scraped_articles_trusted_hit()
        hit = SearchHit.from_opensearch(raw, profile=ARTICLE_GRAIN_PROFILE)
        assert hit.doc_id == "scraped_articles_trusted-1" == raw["_id"]
        assert hit.article_id == 1
        assert hit.source_table == "scraped_articles_trusted"
        assert hit.sourceurl == raw["_source"]["url"]
        assert hit.chunk_text == raw["_source"]["content"]
        assert hit.heading == raw["_source"]["title"]

    def test_trusted_doc_has_no_gdelt_gkg_mentions_and_still_parses(self):
        # Real recon finding (2026-08-06): scraped_articles_trusted-1 has NO
        # gdelt/gkg/mentions keys at all (trusted articles aren't GDELT
        # events) -- confirms parsing must not assume their presence, and
        # none of them are in required_hit_fields.
        raw = _real_scraped_articles_trusted_hit()
        assert "gdelt" not in raw["_source"]
        assert "gkg" not in raw["_source"]
        assert "mentions" not in raw["_source"]
        hit = SearchHit.from_opensearch(raw, profile=ARTICLE_GRAIN_PROFILE)
        assert hit.doc_id == "scraped_articles_trusted-1"

    def test_chunk_only_fields_are_none_at_article_grain(self):
        raw = _real_scraped_articles_hit()
        hit = SearchHit.from_opensearch(raw, profile=ARTICLE_GRAIN_PROFILE)
        assert hit.chunk_id is None
        assert hit.chunk_number is None
        assert hit.chunk_count is None

    def test_null_by_design_ingester_fields_do_not_block_parsing(self):
        # author/language/country/category/tags/published_at are null on the
        # real sample docs (ingester writes them null-by-design) and must not
        # be required.
        raw = _real_scraped_articles_hit()
        for name in ("author", "language", "country", "category", "tags", "published_at"):
            assert raw["_source"][name] is None
        hit = SearchHit.from_opensearch(raw, profile=ARTICLE_GRAIN_PROFILE)
        assert hit.doc_id  # parsed fine despite the nulls

    def test_article_id_accepts_real_int_value_matching_profile_type(self):
        # Live recon ground truth (T32, 2026-08-06): article_id is a JSON int
        # in every sampled full-articles-v1 document. ARTICLE_GRAIN_PROFILE.
        # article_id_type was corrected post-T32 from "str" (which had read
        # the OpenSearch "keyword" MAPPING type name as if it described the
        # _source JSON type) to "int" (the real observed _source JSON type
        # -- _source is stored verbatim regardless of field mapping).
        raw = _real_scraped_articles_hit()
        assert isinstance(raw["_source"]["article_id"], int)
        assert ARTICLE_GRAIN_PROFILE.article_id_type == "int"
        hit = SearchHit.from_opensearch(raw, profile=ARTICLE_GRAIN_PROFILE)
        assert hit.article_id == 1

    def test_id_mismatch_raises(self):
        raw = _real_scraped_articles_hit()
        raw["_id"] = "scraped_articles-999"
        with pytest.raises(RetrievalValidationError):
            SearchHit.from_opensearch(raw, profile=ARTICLE_GRAIN_PROFILE)

    @pytest.mark.parametrize("missing_field", ["article_id", "source_table", "url", "content", "title", "content_hash"])
    def test_missing_required_field_raises(self, missing_field):
        # "content" stays here even though it's no longer in required_hit_fields:
        # present_but_possibly_blank_string tolerates a BLANK value but still
        # requires the _source key to exist at all (see its own docstring --
        # "optional" never implied absence-tolerance). Only a present-but-blank
        # content is what live production actually surfaced and what this
        # change tolerates -- see test_blank_content_does_not_raise below.
        raw = _real_scraped_articles_hit()
        del raw["_source"][missing_field]
        with pytest.raises(RetrievalValidationError):
            SearchHit.from_opensearch(raw, profile=ARTICLE_GRAIN_PROFILE)

    @pytest.mark.parametrize("blank_field", ["url", "content_hash", "source_table"])
    def test_blank_required_field_raises(self, blank_field):
        raw = _real_scraped_articles_hit()
        raw["_source"][blank_field] = "   "
        with pytest.raises(RetrievalValidationError):
            SearchHit.from_opensearch(raw, profile=ARTICLE_GRAIN_PROFILE)

    def test_blank_title_does_not_raise(self):
        # title backs the "heading" role via field_map, which keeps chunk
        # grain's historical leniency: type-checked only, blank allowed, even
        # though "title" is in required_hit_fields for presence purposes.
        raw = _real_scraped_articles_hit()
        raw["_source"]["title"] = "   "
        hit = SearchHit.from_opensearch(raw, profile=ARTICLE_GRAIN_PROFILE)
        assert hit.heading == "   "

    def test_blank_content_does_not_raise(self):
        # "content" was dropped from required_hit_fields: live production
        # traffic surfaced real article-grain hits with a genuinely blank
        # content field (the T32 required-field sample was 5 documents, not
        # a guarantee), and losing an entire search's hits over one drifted
        # document was worse than tolerating a blank snippet -- see
        # ARTICLE_GRAIN_PROFILE's own comment. A hit with blank content is
        # still a valid citation via its url/title/source metadata. The key
        # must still be PRESENT, though -- see test_missing_required_field_raises.
        raw = _real_scraped_articles_hit()
        raw["_source"]["content"] = "   "
        hit = SearchHit.from_opensearch(raw, profile=ARTICLE_GRAIN_PROFILE)
        assert hit.chunk_text == "   "

    def test_document_text_uses_title_and_content(self):
        raw = _real_scraped_articles_hit()
        hit = SearchHit.from_opensearch(raw, profile=ARTICLE_GRAIN_PROFILE)
        assert hit.document_text == f"{raw['_source']['title']}\n\n{raw['_source']['content']}"

    def test_source_field_holds_full_raw_source_dict(self):
        raw = _real_scraped_articles_hit()
        hit = SearchHit.from_opensearch(raw, profile=ARTICLE_GRAIN_PROFILE)
        assert hit.source == raw["_source"]


class TestArticleGrainSyntheticEdgeCases:
    """Synthetic (non-live) edge cases the two real sample docs can't cover
    directly -- kept separate from the real-doc tests above."""

    def _minimal_article_source(self, **overrides) -> dict:
        source = {
            "article_id": 7,
            "source_table": "scraped_articles",
            "url": "https://example.com/article/7",
            "title": "An article title",
            "content": "Full article body text.",
            "content_hash": "hash-7",
            "author": None,
            "language": None,
            "country": None,
            "category": None,
            "tags": None,
            "published_at": None,
        }
        source.update(overrides)
        return source

    def test_doc_id_built_from_source_table_and_article_id(self):
        source = self._minimal_article_source()
        raw = {"_id": "scraped_articles-7", "_source": source, "_score": 2.0}
        hit = SearchHit.from_opensearch(raw, profile=ARTICLE_GRAIN_PROFILE)
        assert hit.doc_id == "scraped_articles-7"

    def test_string_article_id_rejected_since_profile_type_is_int(self):
        # ARTICLE_GRAIN_PROFILE.article_id_type == "int" (corrected post-T32
        # to match the real _source JSON type observed on every live sample).
        # A string article_id -- even a well-formed one -- must now be
        # rejected for this profile, matching chunk grain's existing strict
        # int requirement.
        source = self._minimal_article_source(article_id="7")
        raw = {"_id": "scraped_articles-7", "_source": source, "_score": 2.0}
        with pytest.raises(RetrievalValidationError, match="integer"):
            SearchHit.from_opensearch(raw, profile=ARTICLE_GRAIN_PROFILE)

    def test_article_id_rejects_bool_for_int_typed_profile(self):
        source = self._minimal_article_source(article_id=True)
        raw = {"_id": "scraped_articles-True", "_source": source, "_score": 2.0}
        with pytest.raises(RetrievalValidationError):
            SearchHit.from_opensearch(raw, profile=ARTICLE_GRAIN_PROFILE)

    def test_string_article_id_accepted_for_a_str_typed_profile(self):
        # Exercises the profile's "str" branch directly, via a synthetic
        # str-typed profile -- neither of today's two concrete profiles
        # (chunk="int", article="int") reaches this branch, but it is real,
        # intentional, profile-driven behavior for a hypothetical future
        # grain whose article_id genuinely is a string in _source, not dead
        # code, so it stays covered.
        import dataclasses

        str_typed_profile = dataclasses.replace(
            ARTICLE_GRAIN_PROFILE, article_id_type="str",
        )
        source = self._minimal_article_source(article_id="7")
        raw = {"_id": "scraped_articles-7", "_source": source, "_score": 2.0}
        hit = SearchHit.from_opensearch(raw, profile=str_typed_profile)
        assert hit.article_id == "7"

    def test_blank_string_article_id_rejected_for_a_str_typed_profile(self):
        import dataclasses

        str_typed_profile = dataclasses.replace(
            ARTICLE_GRAIN_PROFILE, article_id_type="str",
        )
        source = self._minimal_article_source(article_id="   ")
        raw = {"_id": "scraped_articles-   ", "_source": source, "_score": 2.0}
        with pytest.raises(RetrievalValidationError):
            SearchHit.from_opensearch(raw, profile=str_typed_profile)

    def test_title_may_be_blank_like_chunk_grain_heading(self):
        # Same historical leniency carried over via field_map redirection:
        # the heading *role* is type-checked only, blank allowed, regardless
        # of which underlying field (heading vs title) backs it.
        source = self._minimal_article_source(title="")
        raw = {"_id": "scraped_articles-7", "_source": source, "_score": 2.0}
        hit = SearchHit.from_opensearch(raw, profile=ARTICLE_GRAIN_PROFILE)
        assert hit.heading == ""

    def test_missing_id_is_not_validated_against_expected(self):
        # _id is optional on the hit mapping itself (mirrors chunk-grain
        # behaviour: hit.get("_id") may be None, e.g. an mget-shaped payload).
        source = self._minimal_article_source()
        raw = {"_source": source, "_score": 2.0}
        hit = SearchHit.from_opensearch(raw, profile=ARTICLE_GRAIN_PROFILE)
        assert hit.doc_id == "scraped_articles-7"


# ===================================================================== #
# doc_id field: presence, requiredness, and equality semantics.
# ===================================================================== #


class TestDocIdField:
    def test_doc_id_is_required_constructor_argument(self):
        with pytest.raises(TypeError):
            SearchHit(
                article_id=1,
                sourceurl="http://example.com/1",
                content_hash="hash-1",
                source_domain=None,
                heading="H",
                chunk_text="T",
                score=1.0,
                source={},
            )

    def test_chunk_grain_doc_id_and_chunk_id_are_the_same_value(self):
        hit = SearchHit.from_opensearch(_chunk_hit())
        assert hit.doc_id == hit.chunk_id

    def test_article_grain_doc_id_differs_in_shape_from_chunk_id(self):
        raw = _real_scraped_articles_hit()
        hit = SearchHit.from_opensearch(raw, profile=ARTICLE_GRAIN_PROFILE)
        assert hit.chunk_id is None
        assert hit.doc_id == "scraped_articles-1"
        assert "-" in hit.doc_id
        assert hit.doc_id.count("-") == 1  # no chunk-number suffix, unlike chunk_id
