#!/bin/sh
set -eu

: "${OS_URL:?OS_URL is required}"
: "${OS_ADMIN_PASSWORD:?OS_ADMIN_PASSWORD is required}"
: "${OS_INDEX:?OS_INDEX is required}"
: "${OS_ALIAS:?OS_ALIAS is required}"
: "${VECTOR_DIMENSION:?VECTOR_DIMENSION is required}"
: "${INDEX_SHARDS:?INDEX_SHARDS is required}"
: "${INDEX_REPLICAS:?INDEX_REPLICAS is required}"

case "${VECTOR_DIMENSION}" in
  ''|*[!0-9]*) echo "VECTOR_DIMENSION must be a positive integer" >&2; exit 1 ;;
esac
if [ "${VECTOR_DIMENSION}" -lt 1 ]; then
  echo "VECTOR_DIMENSION must be positive" >&2
  exit 1
fi

echo "Waiting for OpenSearch at ${OS_URL}..."
until curl -ksSf --user "admin:${OS_ADMIN_PASSWORD}" "${OS_URL}/_cluster/health?wait_for_status=yellow" >/dev/null; do
  sleep 5
done

status="$(curl -ksS --user "admin:${OS_ADMIN_PASSWORD}" -o /dev/null -w '%{http_code}' "${OS_URL}/${OS_INDEX}")"
create_index=1
case "${status}" in
  200)
    echo "Index ${OS_INDEX} already exists; leaving its mapping unchanged."
    create_index=0
    alias_status="$(curl -ksS --user "admin:${OS_ADMIN_PASSWORD}" -o /dev/null -w '%{http_code}' "${OS_URL}/_alias/${OS_ALIAS}")"
    if [ "${alias_status}" = "200" ]; then
      echo "Alias ${OS_ALIAS} already exists."
      exit 0
    fi
    if [ "${alias_status}" != "404" ]; then
      echo "Unexpected status ${alias_status} while checking alias ${OS_ALIAS}" >&2
      exit 1
    fi
    ;;
  404)
    ;;
  *)
    echo "Unexpected status ${status} while checking ${OS_INDEX}" >&2
    exit 1
    ;;
esac

if [ "${create_index}" -eq 1 ]; then
  echo "Creating full-article index ${OS_INDEX} (dimension=${VECTOR_DIMENSION})..."
  curl -ksSf --user "admin:${OS_ADMIN_PASSWORD}" \
  -X PUT "${OS_URL}/${OS_INDEX}" \
  -H 'Content-Type: application/json' \
  --data-binary @- <<JSON
{
  "settings": {
    "index": {
      "knn": true,
      "number_of_shards": ${INDEX_SHARDS},
      "number_of_replicas": ${INDEX_REPLICAS},
      "refresh_interval": "30s",
      "knn.algo_param.ef_search": 100
    }
  },
  "mappings": {
    "dynamic": false,
    "properties": {
      "article_id": {"type": "keyword"},
      "title": {
        "type": "text",
        "fields": {"raw": {"type": "keyword", "ignore_above": 512}}
      },
      "content": {"type": "text"},
      "summary": {"type": "text"},
      "url": {"type": "keyword", "ignore_above": 2048},
      "source": {"type": "keyword"},
      "source_domain": {"type": "keyword"},
      "author": {"type": "keyword"},
      "language": {"type": "keyword"},
      "country": {"type": "keyword"},
      "category": {"type": "keyword"},
      "tags": {"type": "keyword"},
      "published_at": {"type": "date"},
      "updated_at": {"type": "date"},
      "ingested_at": {"type": "date"},
      "content_hash": {"type": "keyword"},
      "schema_version": {"type": "keyword"},
      "sections": {
        "type": "nested",
        "dynamic": false,
        "properties": {
          "heading": {"type": "text"},
          "text": {"type": "text"},
          "order": {"type": "integer"}
        }
      },
      "metadata": {"type": "object", "enabled": false},
      "embedding": {
        "type": "knn_vector",
        "dimension": ${VECTOR_DIMENSION},
        "data_type": "float",
        "space_type": "cosinesimil",
        "mode": "on_disk",
        "compression_level": "16x"
      }
    }
  }
}
JSON
fi

echo "Creating alias ${OS_ALIAS} -> ${OS_INDEX}..."
curl -ksSf --user "admin:${OS_ADMIN_PASSWORD}" \
  -X POST "${OS_URL}/_aliases" \
  -H 'Content-Type: application/json' \
  --data-binary @- <<JSON
{"actions":[{"add":{"index":"${OS_INDEX}","alias":"${OS_ALIAS}"}}]}
JSON

echo "Full-article index is ready. No article documents were ingested."
