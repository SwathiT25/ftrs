"""T33 follow-up: /api/news/recent's topic clustering must dedupe on doc_id,
not chunk_id -- chunk_id is None for every hit at article grain, which would
collapse every article past the first in a (domain, date) bucket into one.
"""

from news_backend.services.news_service import NewsQueryService
from rag_pipeline_updated.retrieval_clients import OpenSearchRetrievalConfig
from rag_pipeline_updated.retrieval import SearchHit


def _make_hit(*, doc_id, article_id, sourceurl, source_domain, scraped_at, chunk_id=None):
    return SearchHit(
        doc_id=doc_id,
        article_id=article_id,
        sourceurl=sourceurl,
        content_hash=f"hash-{doc_id}",
        source_domain=source_domain,
        heading=f"Headline {doc_id}",
        chunk_text=f"Body text for {doc_id}",
        score=1.0,
        source={"scraped_at": scraped_at},
        source_table="scraped_articles",
        chunk_id=chunk_id,
        chunk_number=0 if chunk_id is not None else None,
        chunk_count=1 if chunk_id is not None else None,
    )


def _service():
    return NewsQueryService(
        config=OpenSearchRetrievalConfig(),
        session=object(),
    )


class TestClusterIntoTopicsDedupe:
    def test_chunk_grain_distinct_chunk_ids_all_kept(self):
        hits = [
            _make_hit(
                doc_id=f"scraped_articles-{i}-0000",
                article_id=i,
                sourceurl=f"https://example.com/{i}",
                source_domain="example.com",
                scraped_at="2026-08-01T00:00:00Z",
                chunk_id=f"scraped_articles-{i}-0000",
            )
            for i in (1, 2, 3)
        ]
        topics = _service()._cluster_into_topics(hits, limit=10)
        assert len(topics) == 1
        assert len(topics[0].timeline) == 3

    def test_article_grain_none_chunk_ids_do_not_collapse_distinct_articles(self):
        hits = [
            _make_hit(
                doc_id=f"scraped_articles-{i}",
                article_id=i,
                sourceurl=f"https://example.com/{i}",
                source_domain="example.com",
                scraped_at="2026-08-01T00:00:00Z",
                chunk_id=None,
            )
            for i in (1, 2, 3)
        ]
        topics = _service()._cluster_into_topics(hits, limit=10)
        assert len(topics) == 1
        # Pre-fix, this would be 1: every hit after the first shares
        # chunk_id=None and gets deduped away.
        assert len(topics[0].timeline) == 3

    def test_article_grain_true_duplicate_doc_id_still_deduped(self):
        hit = _make_hit(
            doc_id="scraped_articles-1",
            article_id=1,
            sourceurl="https://example.com/1",
            source_domain="example.com",
            scraped_at="2026-08-01T00:00:00Z",
            chunk_id=None,
        )
        topics = _service()._cluster_into_topics([hit, hit], limit=10)
        assert len(topics) == 1
        assert len(topics[0].timeline) == 1
