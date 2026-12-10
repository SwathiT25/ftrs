# Proposal: platform filter inside the kNN clause (Social index lane)

**Status:** implemented and reviewed (09/12/2026), **default off**. `build_vector_query(native_filter=...)` and the `SOCIAL_OPENSEARCH_NATIVE_KNN_FILTER` switch (`OpenSearchConfig.native_knn_filter`); `SocialOpenSearchClient.vector_search` falls back to the post-filter, once per process, when the engine answers 400 "does not support filters". Any other failure still raises. 5 new tests in `modules/social/tests/test_opensearch.py` (14 pass).

## Problem
`build_vector_query` (`backend/social_media_service/modules/social/infrastructure/opensearch.py`) asks kNN for `k = 8 x size` neighbours over the
whole `social-posts` index and applies the platform/date filter afterwards (post-filter). The comment in the file says this is because the live index
uses the `nmslib` engine, which cannot filter inside kNN. As the index grows, small platforms rarely appear in the top `k`.

Measured on local `app-os` (OpenSearch 2.19.1, 52k docs, faiss hnsw fp16), 3 queries x size 5 and 20, platform + date filter:

| platform | docs | current (hits of 15 / of 60) | filter inside kNN (hits of 15 / of 60) |
|---|---|---|---|
| pinterest_posts | 1,216 | 3 / 12 | 15 / 60 |
| twitter_posts | 95 | 0 / 0 | 15 / 60 |
| youtube_videos | 95 | 0 / 1 | 15 / 60 |
| linkedin_posts | 1,300 | 0 / 1 | 15 / 60 |
| telegram_posts | 3,554 | 3 / 7 | 15 / 60 |
| facebook_posts | 6,876 | 7 / 41 | 15 / 60 |

No wrong-table hits, and the filtered result matches exact filtered cosine search 10/10 (reddit_posts, size 10).

## Change (sketch)
```python
# build_vector_query, when filters is non-empty and the index engine supports filters (faiss / lucene):
return {"size": size, "query": {"knn": {"embedding": {"vector": list(vector), "k": size,
        "filter": {"bool": {"filter": filters}}}}}}
```
The SATP adapter (`unified_chat/adapters/satp.py`) already uses this shape.

## Conditions
- Only valid where the index uses faiss or lucene. On `nmslib` it fails with `Engine [NMSLIB] does not support filters`. Gate it on an env switch
  (for example `SOCIAL_OPENSEARCH_NATIVE_KNN_FILTER=true`) and fall back to the current post-filter when the search is refused.
- Needs the same `table`, `timestamp`, `timestamp_is_estimated` fields, which both mappings have.
- Compare against the live index mapping/engine first (still to be done) before enabling it anywhere but local `app-os`.

## Review notes (09/12/2026)
- Both the Social chat (`unified_chat/adapters/social.py`) and the Social summarizer lane (`social_summarizer_backend/services/retrieval.py`) build their queries with `build_vector_query` and send them through `_msearch`, so the switch is read in the builder; the client-level fallback covers only `SocialOpenSearchClient.vector_search`. With the switch on against an nmslib index, `_msearch` lanes would fail (counted as failed lanes), so keep it off there.
- Scores are the same kind (kNN `_score`), so RRF fusion is unchanged. `k` equals `size` with the filter inside, so no over-fetch.
- Live engine check done 09/12/2026 with read-only GETs: live `social-posts` is nmslib on OpenSearch 2.19.4, so the switch must stay off for anything pointed at the live cluster.
