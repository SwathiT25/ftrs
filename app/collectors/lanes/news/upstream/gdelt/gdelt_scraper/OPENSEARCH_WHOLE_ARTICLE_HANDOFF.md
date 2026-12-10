# OpenSearch Whole-Article Vector Store Handoff

## 1. Objective

Build a separate OpenSearch deployment for one vector document per complete article.

The existing `gdelt-chunks` index stores chunked articles. The new deployment must preserve the same metadata structure and field names, but must store the entire article in one document instead of splitting it into chunks.

Recommended index name:

```text
gdelt-articles
```

Do not add whole-article documents to `gdelt-chunks`. Keeping a separate index prevents chunk-oriented retrieval assumptions from mixing with whole-article retrieval.

## 2. Deployment requirements

### Minimum recommended machine

- 64 GiB RAM minimum; 128 GiB preferred
- 8–16 GiB JVM heap
- Remaining RAM reserved for native memory and the KNN graph cache
- SSD storage
- At least 1 TB usable disk for the initial corpus and growth
- Keep at least 25–30% disk free during ingestion
- 8 or more CPU cores
- Stable private-network access to PostgreSQL and the embedding endpoint

For production high availability, use two or more OpenSearch data nodes. For a single-node development or bulk-ingestion container, use zero replicas and accept that the cluster is not fault tolerant.

### Recommended OpenSearch version

Use OpenSearch 3.7.x or the same major/minor version as the existing deployment. Do not mix major versions during initial migration.

### Docker Compose example

```yaml
services:
  opensearch:
    image: opensearchproject/opensearch:3.7.0
    container_name: gdelt-articles-opensearch
    restart: unless-stopped
    environment:
      - discovery.type=single-node
      - cluster.name=gdelt-articles
      - node.name=gdelt-articles-node-1
      - bootstrap.memory_lock=true
      - OPENSEARCH_JAVA_OPTS=-Xms16g -Xmx16g
      - DISABLE_INSTALL_DEMO_CONFIG=true
      - DISABLE_SECURITY_PLUGIN=true
    ulimits:
      memlock:
        soft: -1
        hard: -1
      nofile:
        soft: 65536
        hard: 65536
    volumes:
      - opensearch-data:/usr/share/opensearch/data
    ports:
      - "9200:9200"
      - "9600:9600"

volumes:
  opensearch-data:
```

For production, enable the security plugin, TLS, authentication, and network-level access control. Do not expose port 9200 publicly.

### Host preparation

```bash
sudo sysctl -w vm.max_map_count=262144
sudo sysctl -w fs.file-max=1048576
```

Persist these settings in `/etc/sysctl.d/99-opensearch.conf`.

Validate the container before ingestion:

```bash
curl http://HOST:9200/
curl http://HOST:9200/_cluster/health?pretty
curl http://HOST:9200/_nodes/stats/jvm,os,fs?pretty
```

The cluster must be green or intentionally yellow with no initializing or relocating shards before bulk ingestion begins.

## 3. Index settings

Create the index with refresh disabled during bulk loading:

```json
PUT /gdelt-articles
{
  "settings": {
    "index.knn": true,
    "index.knn.derived_source.enabled": true,
    "index.number_of_shards": 1,
    "index.number_of_replicas": 0,
    "index.refresh_interval": "-1",
    "index.merge.policy.floor_segment": "2mb",
    "index.merge.policy.max_merge_at_once": 10
  },
  "mappings": {
    "dynamic": false,
    "properties": {
      "article_id": { "type": "long" },
      "globaleventid": { "type": "long" },
      "sourceurl": { "type": "keyword" },
      "source_domain": { "type": "keyword" },
      "chunk_id": { "type": "keyword" },
      "chunk_number": { "type": "integer" },
      "chunk_count": { "type": "integer" },
      "chunk_text": { "type": "text" },
      "heading": { "type": "text" },
      "heading_source": { "type": "keyword" },
      "paragraph_start": { "type": "integer" },
      "paragraph_end": { "type": "integer" },
      "char_start": { "type": "integer" },
      "char_end": { "type": "integer" },
      "token_count": { "type": "integer" },
      "char_count": { "type": "integer" },
      "language": { "type": "keyword" },
      "content_hash": { "type": "keyword" },
      "duplicate_cluster_id": { "type": "keyword" },
      "chunker_version": { "type": "keyword" },
      "embedding_model": { "type": "keyword" },
      "embedding": {
        "type": "knn_vector",
        "dimension": 1024
      },
      "scraped_at": { "type": "date" },
      "indexed_at": { "type": "date" },
      "config_hash": { "type": "keyword" },
      "source_table": { "type": "keyword" },
      "gdelt": {
        "properties": {
          "actor1_name": { "type": "keyword" },
          "actor1_country": { "type": "keyword" },
          "actor2_name": { "type": "keyword" },
          "actor2_country": { "type": "keyword" },
          "event_code": { "type": "keyword" },
          "event_base_code": { "type": "keyword" },
          "event_root_code": { "type": "keyword" },
          "quad_class": { "type": "integer" },
          "action_country": { "type": "keyword" },
          "action_location": { "type": "keyword" },
          "action_geo": { "type": "geo_point" }
        }
      },
      "risk": {
        "properties": {
          "event_type": { "type": "keyword" },
          "threat_level": { "type": "keyword" },
          "risk_score": { "type": "float" },
          "future_risk": { "type": "float" },
          "region": { "type": "keyword" },
          "state": { "type": "keyword" },
          "city": { "type": "keyword" }
        }
      }
    }
  }
}
```

The `embedding` dimension must exactly match the embedding endpoint. If the endpoint does not return 1024 values, stop and change the index mapping before ingestion.

## 4. Whole-article document semantics

The existing chunk-compatible fields are retained as follows:

| Field | Whole-article value |
|---|---|
| `chunk_text` | Complete article content |
| `chunk_number` | `0` |
| `chunk_count` | `1` |
| `chunk_id` | `scraped_articles-{article_id}-0000` |
| `char_start` | `0` |
| `char_end` | Character length of complete article |
| `paragraph_start` | `0` |
| `paragraph_end` | Number of paragraphs minus one, or `0` if unavailable |
| `char_count` | Character length of complete article |
| `token_count` | Token count if measured, otherwise `null` |
| `chunker_version` | `whole_article_v1` |
| `source_table` | `scraped_articles` |
| `heading` | `article_title` |
| `heading_source` | `article_title` |
| `content_hash` | SHA-256 of complete article content |
| `indexed_at` | Ingestion timestamp |

`raw_html` is not part of the OpenSearch mapping and should not be stored unless a separate field is explicitly added.

The PostgreSQL `globaleventid` may be NULL. Preserve NULL rather than generating or guessing an ID.

## 5. PostgreSQL source mapping

Read from `news_media.scraped_articles` using a server-side cursor:

| PostgreSQL field | OpenSearch field |
|---|---|
| `id` | `article_id` |
| `globaleventid` | `globaleventid` |
| `sourceurl` | `sourceurl` |
| hostname parsed from `sourceurl` | `source_domain` |
| `article_title` | `heading` |
| `article_content` | `chunk_text` |
| `scraped_at` | `scraped_at` |

Use a deterministic OpenSearch document ID:

```text
scraped_articles-{id}-0000
```

This makes retries idempotent. Re-running ingestion must overwrite the same document ID or use an explicit versioning policy; it must never create duplicates.

## 6. Embedding requirements

The coding agent must receive:

- Endpoint URL
- Authentication method and secret
- Request JSON format
- Response JSON format
- Model name
- Maximum input length
- Maximum concurrency or rate limit
- Confirmation that the output dimension is exactly 1024

Recommended embedding input:

```text
{article_title}

{article_content}
```

Because articles are not chunked, the agent must handle articles exceeding the model context window explicitly. The preferred policy is:

1. Send the complete article when within the model limit.
2. For oversized articles, apply the agreed truncation policy and record it in an ingestion log.
3. Do not silently embed only a fragment while claiming it represents the full article.

The vector must be validated before indexing:

```python
assert isinstance(embedding, list)
assert len(embedding) == 1024
assert all(isinstance(x, (int, float)) for x in embedding)
```

## 7. Streaming ingestion algorithm

The coding agent must not load all articles or embeddings into memory.

Use this flow:

1. Open a PostgreSQL server-side cursor.
2. Fetch 100–500 articles at a time.
3. Generate embeddings with bounded concurrency, initially 4–8 requests.
4. Build an NDJSON `_bulk` payload.
5. Keep each payload below 10–25 MB.
6. Send it to OpenSearch with `refresh=false`.
7. Parse every bulk item response.
8. Retry only failed items with exponential backoff.
9. Persist failed PostgreSQL IDs and error details.
10. Resume using deterministic document IDs.

Example bulk action format:

```json
{"index":{"_index":"gdelt-articles","_id":"scraped_articles-371263-0000"}}
{"article_id":371263,"globaleventid":1298655499,"chunk_number":0,"chunk_count":1,"chunk_text":"FULL ARTICLE","embedding":[...]}
```

Do not use `bulk` payloads containing millions of documents. Do not use `refresh=true` per document.

## 8. Duplicate and resume rules

- The primary deduplication key is PostgreSQL `scraped_articles.id`.
- The deterministic OpenSearch `_id` is the idempotency key.
- `sourceurl` should remain stored and searchable, but it is not the document ID because URL variants may exist.
- Use `index` with the deterministic ID for resumable ingestion.
- Record the last successful source ID and failed IDs in a local checkpoint file.
- A retry must not create a second document for the same article.

## 9. Bulk-loading settings

During initial loading:

```json
PUT /gdelt-articles/_settings
{
  "index": {
    "refresh_interval": "-1",
    "number_of_replicas": 0
  }
}
```

After loading:

```json
POST /gdelt-articles/_refresh

PUT /gdelt-articles/_settings
{
  "index": {
    "refresh_interval": "30s",
    "number_of_replicas": 1
  }
}
```

Only set replicas to `1` after a second data node exists. On a single node, replicas create a yellow cluster and consume unnecessary recovery work.

## 10. Validation checklist

Before ingestion:

```bash
curl http://HOST:9200/_cluster/health?pretty
curl http://HOST:9200/gdelt-articles/_mapping?pretty
```

Validate:

- Index exists.
- `embedding` dimension is 1024.
- `chunk_count` is always 1.
- `chunk_number` is always 0.
- `sourceurl` is populated when PostgreSQL has it.
- `article_id` is unique.
- `globaleventid` NULL values remain NULL.
- Bulk failures are zero or fully recorded.
- OpenSearch document count equals successful ingestion count.
- Search by `sourceurl` returns one document.
- KNN query succeeds on a known vector.

Example checks:

```json
GET /gdelt-articles/_count

GET /gdelt-articles/_search
{
  "size": 1,
  "query": {
    "term": {
      "article_id": 371263
    }
  }
}
```

## 11. KNN and capacity warnings

Whole-article vectors will create approximately one vector per article. This is different from the existing chunk index, where one article can create multiple vectors.

Monitor:

```bash
curl http://HOST:9200/_plugins/_knn/stats?pretty
curl http://HOST:9200/_nodes/stats/jvm,os,fs,indices?pretty
curl http://HOST:9200/_cluster/health?pretty
```

Stop or throttle ingestion if:

- KNN circuit breaker triggers
- Heap usage remains above 75–80%
- Disk free space falls below 25%
- Bulk rejection counts increase
- KNN graph cache reaches capacity and eviction accelerates
- Search latency becomes unstable

Use a separate OpenSearch container as requested. Do not alter the existing `gdelt-chunks` deployment until the new index has passed validation.

## 12. Required handoff inputs before implementation

The coding agent still needs:

1. Embedding endpoint URL.
2. Authentication details.
3. Request and response examples.
4. Embedding model name and confirmed dimension.
5. Maximum input length.
6. Allowed embedding concurrency.
7. New OpenSearch host, port, and authentication details.
8. Confirmation whether failed embedding requests should be retried indefinitely or recorded and skipped.

