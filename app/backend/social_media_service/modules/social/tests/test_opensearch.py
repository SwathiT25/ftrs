"""Pure-function tests for the OpenSearch query builders and hit parser —
no network access. Exercises the module that replaced
app/retrieval/vector_search.py + app/retrieval/keyword_search.py.
"""
from __future__ import annotations

import pytest

from social_media_service.modules.social.infrastructure.opensearch import (
    build_bm25_query,
    build_vector_query,
    document_id,
    parse_search_hits,
)
from social_media_service.platform.errors import DependencyError


def test_document_id_is_stable_and_matches_table_pk():
    assert document_id("facebook_posts", "42") == "facebook_posts:42"


def test_build_vector_query_shape():
    q = build_vector_query([0.1, 0.2, 0.3], size=10)
    assert q["size"] == 10
    assert q["query"]["knn"]["embedding"]["k"] == 10
    assert q["query"]["knn"]["embedding"]["vector"] == [0.1, 0.2, 0.3]


def test_build_vector_query_rejects_non_positive_size():
    with pytest.raises(ValueError):
        build_vector_query([0.1], size=0)


def test_build_vector_query_platform_filter_is_a_post_filter():
    """A platform/date filter must NOT be nested inside knn.embedding.filter --
    the live cluster's social-posts index uses the nmslib engine, which
    rejects that shape outright ("Engine [NMSLIB] does not support filters").
    The filter has to sit on the outer bool query instead, and k must be
    over-fetched so a low-cardinality platform survives the post-filter."""
    q = build_vector_query([0.1], size=5, platforms=["facebook_posts"])
    assert "filter" not in q["query"]["knn"]["embedding"] if "knn" in q["query"] else True
    bool_query = q["query"]["bool"]
    assert {"terms": {"table": ["facebook_posts"]}} in bool_query["filter"]
    knn_clause = bool_query["must"][0]["knn"]["embedding"]
    assert "filter" not in knn_clause
    assert knn_clause["k"] > 5  # over-fetched, not the raw requested size


def test_native_knn_filter_is_off_by_default():
    """The switch defaults to off: the live index is nmslib, so nothing changes unless an operator turns it on."""
    q = build_vector_query([0.1], size=5, platforms=["facebook_posts"])
    assert "bool" in q["query"] and "filter" not in q["query"]["bool"]["must"][0]["knn"]["embedding"]


def test_native_knn_filter_puts_the_filters_inside_knn():
    """On a faiss/lucene index (the local app-os) the platform + date filter goes inside the kNN clause with
    k = size, so a small platform returns a full page instead of 0-3 post-filtered hits."""
    q = build_vector_query([0.1], size=5, platforms=["pinterest_posts"],
                           date_range=("2026-11-01", "2026-11-30"), native_filter=True)
    knn = q["query"]["knn"]["embedding"]
    assert knn["k"] == 5 and q["size"] == 5
    assert {"terms": {"table": ["pinterest_posts"]}} in knn["filter"]["bool"]["filter"]
    assert len(knn["filter"]["bool"]["filter"]) == 2          # platform + date
    assert "bool" not in q["query"]                            # no outer post-filter


def test_native_knn_filter_without_filters_is_the_plain_query():
    q = build_vector_query([0.1], size=7, native_filter=True)
    assert q == {"size": 7, "query": {"knn": {"embedding": {"vector": [0.1], "k": 7}}}}


class _Resp:
    def __init__(self, status, payload=None, text=""):
        self.status_code, self._payload, self.text = status, payload or {}, text

    def raise_for_status(self):
        if self.status_code >= 400:
            import requests
            raise requests.HTTPError(f"{self.status_code}", response=self)

    def json(self):
        return self._payload


class _Session:
    def __init__(self, responses):
        self.responses, self.bodies = list(responses), []

    def request(self, method, url, **kw):
        self.bodies.append(kw.get("json"))
        return self.responses.pop(0)


_OK = {"hits": {"hits": [{"_id": "pinterest_posts:1", "_score": 0.8, "_source": {"table": "pinterest_posts", "pk": "1"}}]}}


def _client(session, monkeypatch, native=True):
    from social_media_service.modules.social.application.config import OpenSearchConfig
    from social_media_service.modules.social.infrastructure import opensearch as mod
    cfg = OpenSearchConfig(url="http://os:9200")
    monkeypatch.setattr(mod, "OPENSEARCH", type("C", (), {"native_knn_filter": native})())
    return mod.SocialOpenSearchClient(cfg, session=session)


def test_client_falls_back_to_post_filter_when_the_engine_refuses_filters(monkeypatch):
    """An nmslib index answers 400 'does not support filters': retry once as a post-filter and remember it."""
    refusal = _Resp(400, text='{"error":"Engine [NMSLIB] does not support filters"}')
    session = _Session([refusal, _Resp(200, _OK), _Resp(200, _OK)])
    client = _client(session, monkeypatch)
    assert client.vector_search([0.1], platforms=["pinterest_posts"])[0]["table"] == "pinterest_posts"
    assert "filter" in session.bodies[0]["query"]["knn"]["embedding"]      # native first
    assert "bool" in session.bodies[1]["query"]                              # then the post-filter
    client.vector_search([0.1], platforms=["pinterest_posts"])
    assert "bool" in session.bodies[2]["query"]                              # remembered: no second refusal


def test_client_does_not_swallow_other_failures(monkeypatch):
    session = _Session([_Resp(503, text="unavailable")])
    with pytest.raises(DependencyError):
        _client(session, monkeypatch).vector_search([0.1], platforms=["pinterest_posts"])
    assert len(session.bodies) == 1                                          # no retry on a 5xx


def test_build_bm25_query_uses_or_joined_tsquery():
    q = build_bm25_query("india china border", size=20)
    text_query = q["query"]["bool"]["must"][0]["simple_query_string"]
    assert text_query["query"] == "india OR china OR border"
    assert text_query["fields"] == ["text"]


def test_build_bm25_query_empty_query_matches_nothing():
    q = build_bm25_query("", size=20)
    assert q["query"] == {"match_none": {}}


def test_parse_search_hits_returns_stable_contract():
    payload = {
        "hits": {
            "hits": [
                {"_id": "facebook_posts:1", "_score": 1.5,
                 "_source": {"table": "facebook_posts", "pk": "1"}},
                {"_id": "reddit_posts:2", "_score": 0.9,
                 "_source": {"table": "reddit_posts", "pk": "2"}},
            ]
        }
    }
    hits = parse_search_hits(payload)
    assert hits == [
        {"table": "facebook_posts", "pk": "1", "score": 1.5, "rank": 1},
        {"table": "reddit_posts", "pk": "2", "score": 0.9, "rank": 2},
    ]


def test_parse_search_hits_rejects_unknown_platform():
    payload = {"hits": {"hits": [
        {"_id": "not_a_real_table:1", "_score": 1.0,
         "_source": {"table": "not_a_real_table", "pk": "1"}},
    ]}}
    with pytest.raises(DependencyError):
        parse_search_hits(payload)


def test_parse_search_hits_requires_hits_container():
    with pytest.raises(DependencyError):
        parse_search_hits({})
