"""Index-grain profile seam (T31).

Track B repoints the news RAG pipeline at an article-grain OpenSearch index
(``full-articles-v1``) while the existing chunk-grain index (``gdelt-chunks``)
stays selectable. Rather than sprinkling ``if grain == "article"`` branches
across ``retrieval.py`` / ``retrieval_clients.py`` / ``reasoning.py``, every
grain-specific fact lives in one :class:`IndexGrainProfile` per grain, and
grain branching is meant to live only in the small number of call sites that
resolve ``RAG_INDEX_GRAIN`` to a profile.

T31 scope: this module defines the profile shape and the two concrete
profiles. At T31 it deliberately changed no live behaviour -- nothing in the
request path constructed or read a profile yet.
[UPDATED post-T32, 2026-08-06: T32 landed -- retrieval.SearchHit.from_opensearch
now takes a profile parameter (default CHUNK_GRAIN_PROFILE, so existing
call sites are unaffected) and is genuinely profile-driven for hit parsing.
Remaining wiring: T33 (citation identity), T34 (adjacent-expansion gating),
T36 (trusted channel), and T37 (filter whitelist / planner prompt fields).]

Layering note (judgment call, flag for review): the ``chunk`` profile's
``source_fields`` and ``filter_field_whitelist`` are literal copies of
``retrieval_clients.SOURCE_FIELDS`` / ``retrieval_clients.ALLOWED_FILTER_FIELDS``
rather than imports. This module is intentionally a leaf (no dependency on
``retrieval.py`` or ``retrieval_clients.py``) so that a later task can have
*either* of those modules import from here without an import cycle --
``retrieval_clients.py`` already imports from ``retrieval.py``, and T32 wants
``retrieval.py``'s ``SearchHit`` to become profile-driven, so the profile
cannot live downstream of either. ``tests/test_index_profile.py`` pins the
chunk profile's copied values equal to the live constants so the two cannot
silently drift. A later task may choose to relocate the real constants here
and have ``retrieval_clients.py`` import them back instead; that relocation
is out of scope for T31.

Values used below:
- Chunk grain: copied verbatim from ``retrieval_clients.SOURCE_FIELDS``,
  ``retrieval_clients.ALLOWED_FILTER_FIELDS``, and the required-field /
  lineage logic in ``retrieval.SearchHit.from_opensearch`` (chunk_id,
  article_id, chunk_number, chunk_count, sourceurl, content_hash, heading,
  chunk_text; source_domain and source_table are present but optional /
  defaulted there, so they are not in ``required_hit_fields``).
- Article grain: from T30's live recon of ``full-articles-v1``
  (.pair/log.md, 2026-08-06) and the Track B requirements doc. Fields whose
  *exact* value is explicitly owned by a later task are left as an empty
  placeholder with a ``TODO(Txx)`` comment and must not be treated as
  load-bearing until that task lands.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Callable, Mapping


class IndexGrainConfigError(ValueError):
    """Raised for an unknown/invalid ``RAG_INDEX_GRAIN`` value."""


# The only 5 values IndexGrainProfile.filter_field_types' values may take
# (T37). Mirrors the 5 module-level frozensets in retrieval_clients.py
# (KEYWORD_FILTER_FIELDS/INTEGER_FILTER_FIELDS/FLOAT_FILTER_FIELDS/
# DATE_FILTER_FIELDS/GEO_FILTER_FIELDS) by name, one string per category.
_FILTER_FIELD_TYPE_VALUES: frozenset[str] = frozenset({"keyword", "integer", "float", "date", "geo"})


def _require_id_build(grain: str, fn: Callable[[], str]) -> str:
    """Shared guard so both id builders raise the same error type on a
    malformed _source (re-review finding #1: the fix must not diverge
    between builders, so it is factored into one helper both call)."""
    try:
        return fn()
    except (KeyError, ValueError, TypeError) as exc:
        raise IndexGrainConfigError(f"{grain} grain: cannot build id from _source: {exc}") from exc


def _chunk_id_builder(source: Mapping[str, Any]) -> str:
    """Mirrors the lineage check in ``retrieval.SearchHit.from_opensearch``.

    ``source_table`` defaults to ``"scraped_articles"`` for historical
    documents that omit it (T17 only writes it for non-default tables).
    """
    return _require_id_build(
        "chunk",
        lambda: f"{source.get('source_table') or 'scraped_articles'}-{source['article_id']}-{int(source['chunk_number']):04d}",
    )


def _article_id_builder(source: Mapping[str, Any]) -> str:
    """T30 recon: ``_id`` is ``"{source_table}-{article_id}"``, source_table
    unqualified (e.g. ``scraped_articles-1``, ``scraped_articles_trusted-42``).
    """
    return _require_id_build("article", lambda: f"{source['source_table']}-{source['article_id']}")


@dataclass(frozen=True)
class IndexGrainProfile:
    """Everything that differs between an OpenSearch index's document grain.

    Consumed by retrieval.SearchHit.from_opensearch since T32 (hit parsing).
    Fields still marked with a ``TODO(Txx)`` in the concrete profiles below
    are structurally present but intentionally not populated with a real
    value yet -- a later task owns getting that value right and is expected
    to replace the placeholder, not just read it.
    """

    # "chunk" or "article". Kept as a plain str (not an enum) to match this
    # module's own RAG_INDEX_GRAIN string validation and the rest of the
    # codebase's preference for plain dataclasses over enums.
    grain: str

    # _source field list requested from OpenSearch for this grain's queries.
    source_fields: tuple[str, ...]

    # Canonical role -> underlying _source field name for this grain. T32
    # will use this to populate SearchHit's url/document_text/heading slots
    # instead of hardcoding sourceurl/chunk_text/heading.
    # compare=False: a dict is unhashable, and frozen=True + the default
    # eq=True would otherwise make hash(profile) raise TypeError the moment
    # anything (e.g. a future hashable-config cache key) hashes a profile
    # (review finding #5). Excluding it from eq/hash is safe: field_map never
    # varies independently of `grain`, which IS compared/hashed.
    field_map: Mapping[str, str] = field(compare=False)

    # "int" or "str": article_id's real Python/JSON type as it appears in a
    # hit's _source -- NOT the OpenSearch field-mapping type name. These are
    # different things: OpenSearch stores _source verbatim as originally
    # indexed regardless of how the field is mapped, so a field mapped
    # "keyword" (string-indexed, exact-match) can still hold a JSON number in
    # _source if that's what was sent at index time.
    # [CORRECTED post-T31, Claude, 2026-08-06: originally set to "str" here
    # by reading full-articles-v1's article_id mapping type ("keyword") as if
    # it described the _source JSON type. T32's live recon (5/5 real sampled
    # docs, both scraped_articles and scraped_articles_trusted) found
    # article_id is a JSON int in every _source despite the keyword mapping
    # -- the ingester (opensearch_article_ingest.py) sends Postgres bigint
    # ids straight through as Python ints. Corrected to "int" for both
    # grains below. T32 had worked around the wrong value with a permissive
    # int-or-string parse in retrieval.py; that workaround is simplified now
    # that the profile itself is correct.]
    # Chunk grain's article_id is likewise a genuine integer (retrieval.py's
    # required_int, prefilter `terms` queries, int-keyed dedupe). Owned here
    # rather than re-derived ad hoc in T32/T38 (review finding #3).
    article_id_type: str

    # Builds/validates the expected OpenSearch _id (or, for chunk grain, the
    # deterministic chunk_id) from a hit's _source mapping. Takes the raw
    # _source mapping (not a SearchHit) so it can be used both to build an id
    # and, by comparing to hit["_id"], to validate one.
    id_builder: Callable[[Mapping[str, Any]], str]

    # _source keys that must be present (and non-blank per their type) for a
    # hit to parse at this grain. Article grain's set was a T31 placeholder;
    # T32 populated it with the real always-populated-by-the-ingester field
    # set (see ARTICLE_GRAIN_PROFILE below for the reasoning per field).
    required_hit_fields: frozenset[str]

    # Whether adjacent-chunk expansion (_mget round trip) is meaningful at
    # this grain. Requirements.md fixes this value for both grains already
    # ("Adjacent-chunk expansion is disabled at article grain"); T34 is the
    # gating/wiring task (asserting zero mget_chunks calls etc.), not the
    # decision of what this flag should be.
    adjacent_expansion_enabled: bool

    # "separate_index": trusted docs live in a distinct OpenSearch index
    #   (today's chunk-grain shape: OpenSearchRetrievalConfig.trusted_bm25_index).
    # "same_index_filtered": trusted docs are a term-filtered subsearch of the
    #   main index on trusted_source_table_value (article grain per
    #   requirements.md T14/T36).
    trusted_channel_shape: str

    # For "same_index_filtered" only: the source_table term value trusted
    # queries filter on. None for "separate_index" (the index name itself,
    # not a filter, carries that meaning -- see OpenSearchRetrievalConfig).
    trusted_source_table_value: str | None

    # Metadata-filter field whitelist for build_filter_clauses()-equivalent
    # logic at this grain. See the module docstring for why article grain's
    # set is a TODO(T37) placeholder rather than a guess (T37 explicitly
    # flags silent-zero-results as the risk of getting this wrong).
    filter_field_whitelist: frozenset[str]

    # T37: per-field type dispatch for build_filter_clauses()/_exact_value()/
    # _geo_clause() at this grain -- each key in filter_field_whitelist maps
    # to exactly one of "keyword"|"integer"|"float"|"date"|"geo". Same
    # compare=False treatment as field_map immediately above and for the
    # identical reason: a dict is unhashable, and frozen=True + the default
    # eq=True would otherwise make hash(profile) raise TypeError. Validated
    # in __post_init__ below to have exactly filter_field_whitelist's key set
    # (no key in one but not the other) and only the 5 legal type values.
    filter_field_types: Mapping[str, str] = field(compare=False)

    def __post_init__(self) -> None:
        if self.grain not in {"chunk", "article"}:
            raise IndexGrainConfigError(f"IndexGrainProfile.grain must be 'chunk' or 'article', got {self.grain!r}")
        if self.article_id_type not in {"int", "str"}:
            raise IndexGrainConfigError(
                f"IndexGrainProfile.article_id_type must be 'int' or 'str', got {self.article_id_type!r}"
            )
        if not isinstance(self.adjacent_expansion_enabled, bool):
            raise IndexGrainConfigError("IndexGrainProfile.adjacent_expansion_enabled must be a boolean")
        if self.trusted_channel_shape not in {"separate_index", "same_index_filtered"}:
            raise IndexGrainConfigError(
                "IndexGrainProfile.trusted_channel_shape must be 'separate_index' or 'same_index_filtered', "
                f"got {self.trusted_channel_shape!r}"
            )
        if self.trusted_channel_shape == "same_index_filtered" and not self.trusted_source_table_value:
            raise IndexGrainConfigError(
                "IndexGrainProfile.trusted_source_table_value is required when "
                "trusted_channel_shape is 'same_index_filtered'"
            )
        for _field_name, _field_type in self.filter_field_types.items():
            if _field_type not in _FILTER_FIELD_TYPE_VALUES:
                raise IndexGrainConfigError(
                    f"IndexGrainProfile.filter_field_types[{_field_name!r}] must be one of "
                    f"{sorted(_FILTER_FIELD_TYPE_VALUES)}, got {_field_type!r}"
                )
        if set(self.filter_field_types) != self.filter_field_whitelist:
            raise IndexGrainConfigError(
                "IndexGrainProfile.filter_field_types keys must exactly match "
                "filter_field_whitelist (no key in one but not the other)"
            )


# --------------------------------------------------------------------------- #
# Chunk grain (today's default; gdelt-chunks). Copied verbatim from the live
# constants -- see the module docstring's layering note. Do not hand-edit
# these without also updating retrieval_clients.SOURCE_FIELDS /
# ALLOWED_FILTER_FIELDS, or tests/test_index_profile.py will catch the drift.
# --------------------------------------------------------------------------- #

_CHUNK_SOURCE_FIELDS: tuple[str, ...] = (
    "chunk_id",
    "source_table",
    "article_id",
    "globaleventid",
    "sourceurl",
    "source_domain",
    "chunk_number",
    "chunk_count",
    "paragraph_start",
    "paragraph_end",
    "char_start",
    "char_end",
    "token_count",
    "char_count",
    "heading",
    "heading_source",
    "chunk_text",
    "scraped_at",
    "published_at",
    "published_at_raw",
    "published_at_source",
    "published_at_confidence",
    "language",
    "content_hash",
    "duplicate_cluster_id",
    "chunker_version",
    "embedding_model",
    "indexed_at",
    "config_hash",
    "gdelt",
    "risk",
)

_CHUNK_FILTER_WHITELIST: frozenset[str] = frozenset(
    {
        # KEYWORD_FILTER_FIELDS
        "chunk_id",
        "sourceurl",
        "source_domain",
        "heading_source",
        "content_hash",
        "chunker_version",
        "embedding_model",
        "gdelt.actor1_name",
        "gdelt.actor2_name",
        "gdelt.actor1_country",
        "gdelt.actor2_country",
        "gdelt.event_code",
        "gdelt.event_base_code",
        "gdelt.event_root_code",
        "gdelt.action_country",
        "gdelt.action_location",
        "risk.event_type",
        "risk.threat_level",
        "risk.region",
        "risk.state",
        "risk.city",
        # INTEGER_FILTER_FIELDS
        "article_id",
        "globaleventid",
        "chunk_number",
        "chunk_count",
        "gdelt.quad_class",
        # FLOAT_FILTER_FIELDS
        "risk.risk_score",
        "risk.future_risk",
        # DATE_FILTER_FIELDS
        "scraped_at",
        "indexed_at",
        # GEO_FILTER_FIELDS
        "gdelt.action_geo",
    }
)

# T37: field-type dispatch, literal copy mirroring retrieval_clients.py's
# KEYWORD_FILTER_FIELDS/INTEGER_FILTER_FIELDS/FLOAT_FILTER_FIELDS/
# DATE_FILTER_FIELDS/GEO_FILTER_FIELDS (same layering convention as
# _CHUNK_FILTER_WHITELIST above and _CHUNK_SOURCE_FIELDS: this module stays a
# leaf with no import of retrieval_clients.py, so the values are hand-copied
# here, not imported -- see the module docstring's layering note and T37's
# plan.md entry for why an import creates a real cycle (index_profile ->
# retrieval_clients -> retrieval -> index_profile). Do not hand-edit without
# also updating retrieval_clients.py's 5 frozensets, or
# tests/test_index_profile.py's drift guard will catch it. __post_init__
# also cross-checks this dict's key set against _CHUNK_FILTER_WHITELIST
# above at every CHUNK_GRAIN_PROFILE construction, so an internal typo
# between the two literal lists fails loudly at import time, not silently.
_CHUNK_FILTER_FIELD_TYPES: Mapping[str, str] = {
    # KEYWORD_FILTER_FIELDS
    "chunk_id": "keyword",
    "sourceurl": "keyword",
    "source_domain": "keyword",
    "heading_source": "keyword",
    "content_hash": "keyword",
    "chunker_version": "keyword",
    "embedding_model": "keyword",
    "gdelt.actor1_name": "keyword",
    "gdelt.actor2_name": "keyword",
    "gdelt.actor1_country": "keyword",
    "gdelt.actor2_country": "keyword",
    "gdelt.event_code": "keyword",
    "gdelt.event_base_code": "keyword",
    "gdelt.event_root_code": "keyword",
    "gdelt.action_country": "keyword",
    "gdelt.action_location": "keyword",
    "risk.event_type": "keyword",
    "risk.threat_level": "keyword",
    "risk.region": "keyword",
    "risk.state": "keyword",
    "risk.city": "keyword",
    # INTEGER_FILTER_FIELDS
    "article_id": "integer",
    "globaleventid": "integer",
    "chunk_number": "integer",
    "chunk_count": "integer",
    "gdelt.quad_class": "integer",
    # FLOAT_FILTER_FIELDS
    "risk.risk_score": "float",
    "risk.future_risk": "float",
    # DATE_FILTER_FIELDS
    "scraped_at": "date",
    "indexed_at": "date",
    # GEO_FILTER_FIELDS
    "gdelt.action_geo": "geo",
}

CHUNK_GRAIN_PROFILE = IndexGrainProfile(
    grain="chunk",
    source_fields=_CHUNK_SOURCE_FIELDS,
    field_map={"url": "sourceurl", "text": "chunk_text", "heading": "heading"},
    article_id_type="int",
    id_builder=_chunk_id_builder,
    required_hit_fields=frozenset(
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
    ),
    adjacent_expansion_enabled=True,
    trusted_channel_shape="separate_index",
    trusted_source_table_value=None,
    filter_field_whitelist=_CHUNK_FILTER_WHITELIST,
    filter_field_types=_CHUNK_FILTER_FIELD_TYPES,
)


# --------------------------------------------------------------------------- #
# Article grain (full-articles-v1). Values traceable to T30's live recon
# (.pair/log.md, 2026-08-06 "T30 DONE") and requirements.md's Track B
# section; TODO(Txx)-marked fields are explicitly a later task's call.
# --------------------------------------------------------------------------- #

# T30: keyword-MAPPED fields (OpenSearch mapping type, for BM25/filter
# purposes -- NOT the _source JSON type). article_id is keyword-mapped but
# stored as a JSON INT in _source; see article_id_type above for the
# corrected value and the mapping-vs-_source distinction (review finding #1:
# this comment used to say "article_id is a STRING keyword, not integer",
# which is the exact category error that produced T31's wrong
# article_id_type="str" -- do not repeat it for any other field here).
# NOTE "title.raw" is a multi-field of "title", not a projectable _source
# key -- requesting it in _source is silently ignored by OpenSearch. It is
# deliberately NOT listed here (review finding #2); if exact-match filtering
# on the raw title matters, that belongs in T37's filter_field_whitelist,
# which addresses mapped multi-fields separately from _source projection.
_ARTICLE_KEYWORD_FIELDS: tuple[str, ...] = (
    "article_id",
    "source_table",
    "source_domain",
    "url",
    "content_hash",
    "author",
    "language",
    "country",
    "category",
    "tags",
    "ingest_version",
    "embedding_model",
    "schema_version",
)
# T30: analyzed text fields (BM25-searchable).
_ARTICLE_TEXT_FIELDS: tuple[str, ...] = ("title", "content", "summary")
# T30: date fields.
_ARTICLE_DATE_FIELDS: tuple[str, ...] = (
    "published_at", "published_at_raw", "published_at_source",
    "published_at_confidence", "ingested_at", "updated_at",
)
# T30: gkg.*/gdelt.*/mentions.* are plain objects (not nested). Listed as
# their top-level object names here -- the object-vs-nested distinction only
# matters for filter-clause DSL shape (T37), not for the source projection.
# "embedding" (knn_vector dim=1024 space_type=cosinesimil mode=on_disk) is
# DELIBERATELY EXCLUDED (review finding #1, HIGH): requesting it in _source
# would return a 1024-float vector per hit x (bm25_k + vector_k) x N
# subqueries per _msearch -- tens of MB of response body per query for data
# the pipeline never reads back out of a hit. Vector search still works via
# the "knn" query clause itself, which does not require the field in _source.
_ARTICLE_OBJECT_FIELDS: tuple[str, ...] = ("gkg", "gdelt", "mentions")

_ARTICLE_SOURCE_FIELDS: tuple[str, ...] = (
    _ARTICLE_KEYWORD_FIELDS + _ARTICLE_TEXT_FIELDS + _ARTICLE_DATE_FIELDS + _ARTICLE_OBJECT_FIELDS
)

# T37: article-grain metadata-filter categorization, ground-truth verified
# live against full-articles-v1's actual _mapping AND a real sample
# document's _source (2026-08-06 -- see plan.md's T37 entry / .pair/log.md's
# "T37 scoping, ground-truth verified" entry for the full verification
# notes). Two subtle traps, each the same class of mistake as article_id's
# own T32 bug (OpenSearch mapping type != _source JSON type):
#   - "gdelt.globaleventid" is mapping-type keyword AND a JSON STRING in
#     _source (e.g. "1311918680") -- despite looking numeric, this is
#     KEYWORD, unlike chunk grain's top-level "globaleventid" (INTEGER).
#     These are two different fields; do not conflate them.
#   - "gkg.tone.word_count" is mapping-type (and _source) INTEGER despite
#     sharing a name prefix with its FLOAT siblings ("gkg.tone.tone",
#     "gkg.tone.positive_score", etc.) -- do not lump it in by pattern-
#     matching the "gkg.tone." prefix.
# "published_at" exists in the mapping (type=date) but is verified null in
# the live sample document and is always-null by design -- deliberately
# EXCLUDED from the whitelist entirely (see planner prompt article-fields
# partial for the user-facing note). "title.raw" is a real, filterable
# keyword multi-field but is non-projectable (excluded from source_fields
# for the same reason above) -- deliberately left OUT per plan.md's explicit
# judgment call (UX footgun, not a hard blocker; can be added later).
_ARTICLE_KEYWORD_FILTER_FIELDS: tuple[str, ...] = (
    "source_table",
    "source_domain",
    "url",
    "author",
    "language",
    "country",
    "category",
    "tags",
    "ingest_version",
    "embedding_model",
    "schema_version",
    "content_hash",
    "gdelt.actor1_name",
    "gdelt.actor2_name",
    "gdelt.actor1_country",
    "gdelt.actor2_country",
    "gdelt.event_code",
    "gdelt.event_base_code",
    "gdelt.event_root_code",
    "gdelt.action_country",
    "gdelt.action_location",
    "gdelt.globaleventid",  # TRAP: keyword despite looking numeric -- see note above
    "gkg.themes",
    "gkg.persons",
    "gkg.organizations",
    "gkg.all_names",
    "gkg.locations_name",
    "gkg.locations_country_code",
    "gkg.locations_adm1",
)
_ARTICLE_INTEGER_FILTER_FIELDS: tuple[str, ...] = (
    "article_id",  # keyword-mapped, JSON int in _source -- matches chunk grain's own article_id trap
    "gdelt.quad_class",
    "mentions.count",
    "gkg.tone.word_count",  # TRAP: integer despite sharing the "gkg.tone." prefix with FLOAT siblings
)
_ARTICLE_FLOAT_FILTER_FIELDS: tuple[str, ...] = (
    "mentions.avg_confidence",
    "mentions.avg_tone",
    "gkg.tone.tone",
    "gkg.tone.positive_score",
    "gkg.tone.negative_score",
    "gkg.tone.polarity",
    "gkg.tone.activity_reference_density",
    "gkg.tone.self_group_reference_density",
)
_ARTICLE_DATE_FILTER_FIELDS: tuple[str, ...] = ("ingested_at", "updated_at")
_ARTICLE_GEO_FILTER_FIELDS: tuple[str, ...] = ("gdelt.action_geo", "gkg.locations_geo")

_ARTICLE_FILTER_FIELD_TYPES: Mapping[str, str] = {
    **{name: "keyword" for name in _ARTICLE_KEYWORD_FILTER_FIELDS},
    **{name: "integer" for name in _ARTICLE_INTEGER_FILTER_FIELDS},
    **{name: "float" for name in _ARTICLE_FLOAT_FILTER_FIELDS},
    **{name: "date" for name in _ARTICLE_DATE_FILTER_FIELDS},
    **{name: "geo" for name in _ARTICLE_GEO_FILTER_FIELDS},
}
_ARTICLE_FILTER_WHITELIST: frozenset[str] = frozenset(_ARTICLE_FILTER_FIELD_TYPES)


ARTICLE_GRAIN_PROFILE = IndexGrainProfile(
    grain="article",
    source_fields=_ARTICLE_SOURCE_FIELDS,
    field_map={"url": "url", "text": "content", "heading": "title"},
    # "int", corrected post-T31/T32 -- see the article_id_type field comment
    # above. Mapped as OpenSearch "keyword" but stored as a JSON int in
    # _source (verified against 5/5 live sampled documents).
    article_id_type="int",
    id_builder=_article_id_builder,
    # T32: article_id, source_table, url, content, title are always populated
    # by the ingester (opensearch_article_ingest.py's build_document) -- these
    # are the fields SearchHit.from_opensearch() treats as non-blank-required
    # at article grain (retrieval.py). content_hash is populated too (added
    # per the same reasoning). author/language/country/category/tags/
    # published_at are explicitly null-by-design in the ingester and are
    # deliberately NOT required -- live full-articles-v1 recon done for T32
    # (2026-08-06, scraped_articles-1/-100, scraped_articles_trusted-1/-2/-50)
    # confirms all five are null on every sampled document, while article_id/
    # source_table/url/title/content/content_hash/source_domain/embedding_model/
    # ingested_at/updated_at/ingest_version/schema_version were always
    # populated non-blank on every sampled document. source_domain is left
    # out of the required set even though it was populated on every sample:
    # requirements.md/this task's brief did not name it, and the chunk-grain
    # profile's own required set omits its exact analogue too (source_domain
    # is optional there), so treating it as optional at article grain as well
    # keeps the two profiles' looseness symmetric rather than guessing tighter
    # than specified.
    #
    # "content" dropped from this set (confirmed still empirically true for
    # the rest as of this change): the T32 sample above was a snapshot of 5
    # documents, not a guarantee, and live production traffic has since
    # surfaced real article-grain hits with a genuinely blank content field --
    # confirmed directly via vector_search raising RetrievalValidationError
    # for several unrelated keywords (india/USA/Europe/civilians/jammu) on
    # 2026-09-24, each one discarding that ENTIRE search's hits (a bare list
    # comprehension in retrieval_clients.py's _parse_search_hits aborts on
    # the first bad hit), not just the one blank-content document. Keeping
    # content required turns one drifted document into a silent recall loss
    # for whichever unrelated query happens to rank it. It's read via
    # present_but_possibly_blank_string instead now (retrieval.py's
    # from_opensearch already branches on required_hit_fields membership for
    # the text field, so no parsing-logic change was needed here) -- a hit
    # with empty content still carries real url/title/source metadata, so
    # it's still a valid citation even if its own snippet text is blank.
    required_hit_fields=frozenset(
        {
            "article_id",
            "source_table",
            "url",
            "title",
            "content_hash",
        }
    ),
    # requirements.md fixes this value already (not a T34 decision, T34 wires
    # the gate): "Adjacent-chunk expansion is disabled at article grain".
    adjacent_expansion_enabled=False,
    # requirements.md fixes the shape already (T36 implements the query):
    # "same-index BM25 subsearch filtered on source_table=
    # scraped_articles_trusted (unqualified), carrying prefilter IDs".
    trusted_channel_shape="same_index_filtered",
    trusted_source_table_value="scraped_articles_trusted",
    # T37: exact per-grain metadata-filter whitelist + type dispatch, ground-
    # truth verified live against full-articles-v1's actual _mapping AND a
    # real sample document's _source (not mapping type alone -- see
    # article_id_type's own comment above for why that distinction matters;
    # the same trap applies to two fields below). Categorization pinned in
    # plan.md's T37 entry and .pair/log.md's "T37 scoping, ground-truth
    # verified" entry (2026-08-06); copied verbatim here, not re-derived.
    filter_field_whitelist=_ARTICLE_FILTER_WHITELIST,
    filter_field_types=_ARTICLE_FILTER_FIELD_TYPES,
)


INDEX_GRAIN_PROFILES: Mapping[str, IndexGrainProfile] = {
    "chunk": CHUNK_GRAIN_PROFILE,
    "article": ARTICLE_GRAIN_PROFILE,
}

# The only two values RAG_INDEX_GRAIN accepts today.
VALID_INDEX_GRAINS: frozenset[str] = frozenset(INDEX_GRAIN_PROFILES)

DEFAULT_INDEX_GRAIN = "chunk"


def get_index_grain_profile(grain: str) -> IndexGrainProfile:
    """Resolve a ``RAG_INDEX_GRAIN`` value to its :class:`IndexGrainProfile`.

    Raises :class:`IndexGrainConfigError` (a ``ValueError`` subclass, matching
    this codebase's existing config-validation convention -- see
    ``AppConfig.validate()`` and ``RetrievalConfig.__post_init__`` in
    ``retrieval.py``/``app_support.py``) for any value other than ``"chunk"``
    or ``"article"``.
    """
    try:
        return INDEX_GRAIN_PROFILES[grain]
    except KeyError:
        raise IndexGrainConfigError(
            f"RAG_INDEX_GRAIN must be one of {sorted(VALID_INDEX_GRAINS)}, got {grain!r}"
        ) from None
