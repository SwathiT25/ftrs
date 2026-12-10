#!/usr/bin/env bash
# Local app-os (OpenSearch 2.19.1): same fields as opensearch-test/opensearch-deployment-bundle/scripts/20-create-social-satp-indices.sh, but the vector field is faiss hnsw + fp16 sq encoder instead of on_disk 16x (on 2.19.1 on_disk 16x returns flat 0.001 kNN scores, recall 31/50; fp16 gives 48-50/50). Idempotent: leaves an existing index untouched. Needs OPENSEARCH_URL / OPENSEARCH_USER / OPENSEARCH_PASSWORD in the environment.
set -euo pipefail

OS_URL="${OPENSEARCH_URL:-https://127.0.0.1:9200}"
OS_USER="${OPENSEARCH_USER:-admin}"
OS_PASSWORD="${OPENSEARCH_PASSWORD:-${OPENSEARCH_INITIAL_ADMIN_PASSWORD:-}}"
VECTOR_DIMENSION="${VECTOR_DIMENSION:-1024}"
SOCIAL_INDEX="${SOCIAL_INDEX:-social-posts}"
SATP_INDEX="${SATP_INDEX:-satp-v1}"
SHARDS="${INDEX_SHARDS:-1}"
REPLICAS="${INDEX_REPLICAS:-0}"
VERIFY_TLS="${OPENSEARCH_VERIFY_TLS:-false}"
CA_BUNDLE="${OPENSEARCH_CA_BUNDLE:-}"

if [[ -z "$OS_PASSWORD" ]]; then
  echo "Set OPENSEARCH_PASSWORD or OPENSEARCH_INITIAL_ADMIN_PASSWORD in .env" >&2
  exit 2
fi
if ! [[ "$VECTOR_DIMENSION" =~ ^[1-9][0-9]*$ ]]; then
  echo "VECTOR_DIMENSION must be a positive integer" >&2
  exit 2
fi

request_status() {
  if [[ "$VERIFY_TLS" == "true" || "$VERIFY_TLS" == "1" ]]; then
    if [[ -n "$CA_BUNDLE" ]]; then
      curl --silent --show-error --cacert "$CA_BUNDLE" --connect-timeout 5 --max-time 60 \
        --user "$OS_USER:$OS_PASSWORD" -o /dev/null -w '%{http_code}' "$@" || true
    else
      curl --silent --show-error --connect-timeout 5 --max-time 60 \
        --user "$OS_USER:$OS_PASSWORD" -o /dev/null -w '%{http_code}' "$@" || true
    fi
  else
    curl --silent --show-error --insecure --connect-timeout 5 --max-time 60 \
      --user "$OS_USER:$OS_PASSWORD" -o /dev/null -w '%{http_code}' "$@" || true
  fi
}

put_index() {
  local index="$1" body="$2"
  if [[ "$VERIFY_TLS" == "true" || "$VERIFY_TLS" == "1" ]]; then
    if [[ -n "$CA_BUNDLE" ]]; then
      curl --silent --show-error --fail --cacert "$CA_BUNDLE" --connect-timeout 5 --max-time 120 \
        --user "$OS_USER:$OS_PASSWORD" -X PUT "$OS_URL/$index" \
        -H 'Content-Type: application/json' --data-binary "$body"
    else
      curl --silent --show-error --fail --connect-timeout 5 --max-time 120 \
        --user "$OS_USER:$OS_PASSWORD" -X PUT "$OS_URL/$index" \
        -H 'Content-Type: application/json' --data-binary "$body"
    fi
  else
    curl --silent --show-error --fail --insecure --connect-timeout 5 --max-time 120 \
      --user "$OS_USER:$OS_PASSWORD" -X PUT "$OS_URL/$index" \
      -H 'Content-Type: application/json' --data-binary "$body"
  fi
}

ensure_index() {
  local index="$1" body="$2" status
  status="$(request_status "$OS_URL/$index")"
  case "$status" in
    200)
      echo "Index $index already exists; leaving its mapping/data untouched."
      return 0
      ;;
    404) ;;
    401|403)
      echo "OpenSearch authentication failed while checking $index" >&2
      return 1
      ;;
    *)
      echo "Unexpected HTTP status $status while checking $index" >&2
      return 1
      ;;
  esac

  echo "Creating index $index (embedding dimension=$VECTOR_DIMENSION)..."
  put_index "$index" "$body"
  echo
}

social_body="$(cat <<JSON
{
  "settings": {"index": {"knn": true, "number_of_shards": $SHARDS, "number_of_replicas": $REPLICAS, "refresh_interval": "30s"}},
  "mappings": {"dynamic": false, "properties": {
    "table": {"type": "keyword"},
    "pk": {"type": "keyword"},
    "platform": {"type": "keyword"},
    "text": {"type": "text"},
    "embedding": {"type": "knn_vector", "dimension": $VECTOR_DIMENSION, "method": {"name": "hnsw", "engine": "faiss", "space_type": "cosinesimil", "parameters": {"encoder": {"name": "sq", "parameters": {"type": "fp16"}}}}},
    "timestamp": {"type": "date"},
    "timestamp_is_estimated": {"type": "boolean"},
    "timestamp_precision": {"type": "keyword"},
    "url": {"type": "keyword", "ignore_above": 4096},
    "author": {"type": "keyword", "ignore_above": 1024},
    "is_verified": {"type": "boolean"},
    "language": {"type": "keyword"},
    "hashtags": {"type": "keyword"},
    "importance_score": {"type": "float"},
    "engagement": {"type": "object", "dynamic": false, "properties": {
      "likes": {"type": "long"}, "reactions": {"type": "long"},
      "retweets": {"type": "long"}, "reblogs": {"type": "long"},
      "reposts": {"type": "long"}, "replies": {"type": "long"},
      "comments": {"type": "long"}, "shares": {"type": "long"},
      "views": {"type": "long"}, "impressions": {"type": "long"},
      "bookmarks": {"type": "long"}, "quotes": {"type": "long"}, "forwards": {"type": "long"}
    }},
    "engagement_available": {"type": "boolean"}
  }}}
JSON
)"

satp_body="$(cat <<JSON
{
  "settings": {"index": {"knn": true, "number_of_shards": $SHARDS, "number_of_replicas": $REPLICAS, "refresh_interval": "30s"}},
  "mappings": {"dynamic": false, "properties": {
    "doc_id": {"type": "keyword"}, "doc_type": {"type": "keyword"},
    "source_id": {"type": "keyword"},
    "title": {"type": "text", "fields": {"raw": {"type": "keyword", "ignore_above": 512}}},
    "content": {"type": "text"}, "content_hash": {"type": "keyword"},
    "event_date": {"type": "date", "format": "strict_date_optional_time||yyyy-MM-dd||epoch_millis"},
    "scraped_at": {"type": "date"}, "country": {"type": "keyword"},
    "url": {"type": "keyword", "ignore_above": 4096},
    "source_url": {"type": "keyword", "ignore_above": 4096},
    "source_domain": {"type": "keyword"}, "schema_version": {"type": "keyword"},
    "description_hash": {"type": "keyword"}, "year": {"type": "integer"},
    "has_table": {"type": "boolean"}, "table_content": {"type": "object", "enabled": false},
    "pdf_url": {"type": "keyword", "ignore_above": 4096},
    "document_title": {"type": "text"}, "document_url": {"type": "keyword", "ignore_above": 4096},
    "volume": {"type": "keyword"}, "status": {"type": "keyword"},
    "group_name": {"type": "keyword"}, "source_table": {"type": "keyword"},
    "ingested_at": {"type": "date"}, "embedding_model": {"type": "keyword"},
    "embedding_skipped": {"type": "boolean"}, "embedding_truncated": {"type": "boolean"},
    "ingest_version": {"type": "keyword"},
    "embedding": {"type": "knn_vector", "dimension": $VECTOR_DIMENSION, "method": {"name": "hnsw", "engine": "faiss", "space_type": "cosinesimil", "parameters": {"encoder": {"name": "sq", "parameters": {"type": "fp16"}}}}}
  }}}
JSON
)"

ensure_index "$SOCIAL_INDEX" "$social_body"
ensure_index "$SATP_INDEX" "$satp_body"
echo "Social and SATP vector indices are ready. No documents were ingested."
