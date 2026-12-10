# Full-Article OpenSearch Deployment

This directory is a standalone OpenSearch deployment for the future
full-article corpus. It does not modify the existing `gdelt-chunks` index or
the repository's current Docker Compose stack. The initializer creates an empty
`full-articles-v1` index and a `full-articles` alias; it does not ingest data.

## Current client contract

The current RAG client is configured for:

- OpenSearch over HTTP(S), with a 120-second request timeout.
- `knn_vector` vectors with dimension `1024` (`RAG_EMBEDDING_DIMENSION`).
- k-NN HNSW search and index-scoped cache maintenance through
  `/_plugins/_knn/stats` and `/_plugins/_knn/clear_cache/{index}`.
- Separate index selection through `RAG_OPENSEARCH_INDEX`.

The new full-article index is not wired into the current chunk-oriented
`SearchHit` adapter yet. After the ingestion contract is chosen, the query
adapter will map article documents to the retrieval contract.

## Host sizing and cache precautions

Start with at least 8 GB RAM for a small test deployment and set the JVM heap
to roughly half of host memory, leaving native memory for Faiss graphs, the OS,
and filesystem cache. Set `OPENSEARCH_HEAP` to match the host rather than
blindly using the example value.

The compose file keeps k-NN native memory bounded with the circuit breaker,
enables expiry of idle native indexes, and uses `on_disk` vectors with Faiss
and `16x` compression. This lowers graph memory pressure for an article-level
index. Increase recall or reduce compression only after measuring memory and
latency.

The application already performs fail-open, index-scoped cache clearing when
OpenSearch reports capacity pressure. Do not remove the k-NN stats and clear
cache permissions from the application user. Cache clearing is not a substitute
for sizing the host or controlling shard/vector growth.

Keep one primary shard and zero replicas for a single-node test server. Add
replicas only after adding additional nodes. Avoid unnecessary shard counts:
each vector-bearing shard creates additional native graph/cache pressure.

Before starting on Linux, set the OpenSearch virtual-memory prerequisite and
make it persistent through the host's sysctl configuration:

```bash
sudo sysctl -w vm.max_map_count=262144
echo 'vm.max_map_count=262144' | sudo tee /etc/sysctl.d/99-opensearch.conf
sudo sysctl --system
```

## Start on the new server

```bash
cd opensearch-full-article
cp .env.example .env
# Edit .env. Set a strong OPENSEARCH_INITIAL_ADMIN_PASSWORD and heap size.
docker compose up -d
docker compose ps
docker compose logs -f opensearch create-index
```

The compose file uses the OpenSearch demo security configuration with a
self-signed certificate. The endpoint is therefore:

```text
https://<server-ip>:9200
```

The demo certificate is suitable for an isolated setup only. For a shared or
production server, replace it with CA-signed certificates and keep TLS
verification enabled in the client. Do not expose port 9200 directly to the
public internet; restrict it with a firewall/security group or private network.

## Verify the empty index

```bash
set -a; . ./.env; set +a
curl --insecure -u "admin:${OPENSEARCH_INITIAL_ADMIN_PASSWORD}" \
  "https://127.0.0.1:${OPENSEARCH_PORT:-9200}/_cluster/health?pretty"
curl --insecure -u "admin:${OPENSEARCH_INITIAL_ADMIN_PASSWORD}" \
  "https://127.0.0.1:${OPENSEARCH_PORT:-9200}/full-articles-v1/_mapping?pretty"
curl --insecure -u "admin:${OPENSEARCH_INITIAL_ADMIN_PASSWORD}" \
  "https://127.0.0.1:${OPENSEARCH_PORT:-9200}/_plugins/_knn/stats?pretty"
```

The initial mapping contains these article-level fields:

`article_id`, `title`, `content`, `summary`, `url`, `source`, `source_domain`,
`author`, `language`, `country`, `category`, `tags`, `published_at`,
`updated_at`, `ingested_at`, `content_hash`, `schema_version`, `sections`,
`metadata`, and `embedding`.

`metadata` is retained in `_source` but intentionally not dynamically indexed,
and unknown top-level fields are retained without creating uncontrolled field
mappings. We can adjust this after the ingestion schema is finalized.

## Connect the existing backend later

Do not change the current `gdelt-chunks` configuration until the ingestion and
article retrieval adapter are ready. At that point, the backend will use values
like:

```dotenv
RAG_OPENSEARCH_URL=https://<server-ip>:9200
RAG_OPENSEARCH_INDEX=full-articles
RAG_OPENSEARCH_TIMEOUT_S=120
RAG_OPENSEARCH_VERIFY_TLS=true
RAG_OPENSEARCH_USER=admin
RAG_OPENSEARCH_PASSWORD=<runtime-secret>
RAG_EMBEDDING_DIMENSION=1024
```

For the demo self-signed certificate only, `RAG_OPENSEARCH_VERIFY_TLS=false`
may be used temporarily; install a trusted CA before production use.

## Operational commands

```bash
# Stop containers but keep the persistent volume.
docker compose down

# Inspect native k-NN cache status.
curl --insecure -u "admin:${OPENSEARCH_INITIAL_ADMIN_PASSWORD}" \
  "https://127.0.0.1:${OPENSEARCH_PORT:-9200}/_plugins/_knn/stats?pretty"

# Manually evict only this index's native graphs when investigating pressure.
curl --insecure -u "admin:${OPENSEARCH_INITIAL_ADMIN_PASSWORD}" -X POST \
  "https://127.0.0.1:${OPENSEARCH_PORT:-9200}/_plugins/_knn/clear_cache/full-articles-v1"

# Destructive: deletes all OpenSearch data in this deployment.
docker compose down -v
```

The final command is intentionally explicit and should not be used during
normal restarts.

## References

- OpenSearch Docker: https://docs.opensearch.org/latest/install-and-configure/install-opensearch/docker/
- `knn_vector` mappings: https://docs.opensearch.org/latest/mappings/supported-field-types/knn-vector/
- Memory-optimized vectors: https://docs.opensearch.org/latest/mappings/supported-field-types/knn-memory-optimized/
- k-NN cache and clear-cache API: https://docs.opensearch.org/latest/vector-search/api/knn/
