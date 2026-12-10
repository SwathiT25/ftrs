#!/bin/sh
set -eu

# Defaults match opensearch_ingestion.py. Override them through the environment
# when deploying a different OpenSearch cluster or index.
OS_URL="${OS_URL:-${OPENSEARCH_URL:?set OS_URL (or OPENSEARCH_URL): there is no default any more, it used to fall back to the production cluster}}"
OS_ADMIN_PASSWORD="${OS_ADMIN_PASSWORD:-${OPENSEARCH_PASSWORD:-}}"
OS_INDEX="${OS_INDEX:-${OPENSEARCH_BOOTSTRAP_INDEX:-${OPENSEARCH_INDEX:-full-articles-v1}}}"
OS_ALIAS="${OS_ALIAS:-full-articles}"
VECTOR_DIMENSION="${VECTOR_DIMENSION:-1024}"
INDEX_SHARDS="${INDEX_SHARDS:-1}"
INDEX_REPLICAS="${INDEX_REPLICAS:-0}"

: "${OS_ADMIN_PASSWORD:?OS_ADMIN_PASSWORD or OPENSEARCH_PASSWORD is required}"
command -v curl >/dev/null 2>&1 || {
  echo "curl is required" >&2
  exit 1
}

case "${VECTOR_DIMENSION}" in
  ''|*[!0-9]*) echo "VECTOR_DIMENSION must be a positive integer" >&2; exit 1 ;;
esac
case "${INDEX_SHARDS}" in
  ''|*[!0-9]*) echo "INDEX_SHARDS must be a non-negative integer" >&2; exit 1 ;;
esac
case "${INDEX_REPLICAS}" in
  ''|*[!0-9]*) echo "INDEX_REPLICAS must be a non-negative integer" >&2; exit 1 ;;
esac
if [ "${VECTOR_DIMENSION}" -lt 1 ] || [ "${INDEX_SHARDS}" -lt 1 ]; then
  echo "VECTOR_DIMENSION and INDEX_SHARDS must be positive" >&2
  exit 1
fi
if [ "${OS_INDEX}" = "${OS_ALIAS}" ]; then
  echo "OS_ALIAS must differ from OS_INDEX" >&2
  exit 1
fi

AUTH="admin:${OS_ADMIN_PASSWORD}"

# Bound every HTTP request so an unreachable or stalled OpenSearch node cannot
# hold the hourly pipeline lock indefinitely. Readiness polling has its own
# overall deadline; a failed check exits non-zero so the hourly checkpoint is
# left untouched and cron retries the window on its next invocation.
OS_CURL_CONNECT_TIMEOUT_S="${OS_CURL_CONNECT_TIMEOUT_S:-5}"
OS_CURL_MAX_TIME_S="${OS_CURL_MAX_TIME_S:-60}"
OS_READY_TIMEOUT_S="${OS_READY_TIMEOUT_S:-300}"
OS_READY_POLL_INTERVAL_S="${OS_READY_POLL_INTERVAL_S:-5}"

validate_positive_integer() {
  setting_name="$1"
  setting_value="$2"
  case "${setting_value}" in
    ''|*[!0-9]*) echo "${setting_name} must be a positive integer" >&2; exit 2 ;;
  esac
  if [ "${setting_value}" -lt 1 ]; then
    echo "${setting_name} must be a positive integer" >&2
    exit 2
  fi
}

validate_positive_integer OS_CURL_CONNECT_TIMEOUT_S "${OS_CURL_CONNECT_TIMEOUT_S}"
validate_positive_integer OS_CURL_MAX_TIME_S "${OS_CURL_MAX_TIME_S}"
validate_positive_integer OS_READY_TIMEOUT_S "${OS_READY_TIMEOUT_S}"
validate_positive_integer OS_READY_POLL_INTERVAL_S "${OS_READY_POLL_INTERVAL_S}"

os_curl() {
  curl --connect-timeout "${OS_CURL_CONNECT_TIMEOUT_S}" \
    --max-time "${OS_CURL_MAX_TIME_S}" "$@"
}

# Wait for readiness, but fail immediately on an authentication error instead
# of retrying forever with invalid credentials or an unreachable cluster.
echo "Waiting for OpenSearch at ${OS_URL}..."
ready_started_at="$(date +%s)"
while :; do
  health_status="$(os_curl -ksS --user "${AUTH}" -o /dev/null -w '%{http_code}' \
    "${OS_URL}/_cluster/health?wait_for_status=yellow" || true)"
  case "${health_status}" in
    200) break ;;
    401|403)
      echo "OpenSearch authentication failed while checking cluster health" >&2
      exit 1
      ;;
    *)
      ready_now="$(date +%s)"
      ready_elapsed=$((ready_now - ready_started_at))
      if [ "${ready_elapsed}" -ge "${OS_READY_TIMEOUT_S}" ]; then
        echo "OpenSearch did not become ready within ${OS_READY_TIMEOUT_S}s (last HTTP status: ${health_status:-none}); failing this run so cron can retry later" >&2
        exit 1
      fi
      sleep "${OS_READY_POLL_INTERVAL_S}"
      ;;
  esac
done

index_status="$(os_curl -ksS --user "${AUTH}" -o /dev/null -w '%{http_code}' \
  "${OS_URL}/${OS_INDEX}" || true)"
case "${index_status}" in
  200) ;;
  404) ;;
  401|403)
    echo "OpenSearch authentication failed while checking ${OS_INDEX}" >&2
    exit 1
    ;;
  *)
    echo "Unexpected status ${index_status} while checking ${OS_INDEX}" >&2
    exit 1
    ;;
esac

if [ "${index_status}" = "404" ]; then
  echo "Creating full-article index ${OS_INDEX} (dimension=${VECTOR_DIMENSION})..."
  os_curl -ksSf --user "${AUTH}" \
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
      "source_table": {"type": "keyword"},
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
      "published_at_raw": {"type": "keyword", "ignore_above": 2048},
      "published_at_source": {"type": "keyword"},
      "published_at_confidence": {"type": "keyword"},
      "published_at_precision": {"type": "keyword"},
      "published_at_timezone": {"type": "keyword"},
      "published_at_conflict": {"type": "boolean"},
      "event_start_at": {"type": "date"},
      "event_end_at": {"type": "date"},
      "updated_at": {"type": "date"},
      "ingested_at": {"type": "date"},
      "content_hash": {"type": "keyword"},
      "schema_version": {"type": "keyword"},
      "ingest_version": {"type": "keyword"},
      "embedding_model": {"type": "keyword"},
      "embedding_truncated": {"type": "boolean"},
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
      "gkg": {
        "dynamic": false,
        "properties": {
          "themes": {"type": "keyword"},
          "persons": {"type": "keyword"},
          "organizations": {"type": "keyword"},
          "all_names": {"type": "keyword"},
          "locations_name": {"type": "keyword"},
          "locations_country_code": {"type": "keyword"},
          "locations_adm1": {"type": "keyword"},
          "locations_geo": {"type": "geo_point"},
          "tone": {
            "dynamic": false,
            "properties": {
              "tone": {"type": "float"},
              "positive_score": {"type": "float"},
              "negative_score": {"type": "float"},
              "polarity": {"type": "float"},
              "activity_reference_density": {"type": "float"},
              "self_group_reference_density": {"type": "float"},
              "word_count": {"type": "integer"}
            }
          }
        }
      },
      "gdelt": {
        "dynamic": false,
        "properties": {
          "globaleventid": {"type": "keyword"},
          "actor1_name": {"type": "keyword"},
          "actor2_name": {"type": "keyword"},
          "actor1_country": {"type": "keyword"},
          "actor2_country": {"type": "keyword"},
          "event_code": {"type": "keyword"},
          "event_base_code": {"type": "keyword"},
          "event_root_code": {"type": "keyword"},
          "quad_class": {"type": "integer"},
          "action_country": {"type": "keyword"},
          "action_location": {"type": "keyword"},
          "action_geo": {"type": "geo_point"}
        }
      },
      "mentions": {
        "dynamic": false,
        "properties": {
          "count": {"type": "integer"},
          "avg_confidence": {"type": "float"},
          "avg_tone": {"type": "float"}
        }
      },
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
else
  echo "Index ${OS_INDEX} already exists; updating additive mappings..."
  # PUT _mapping is additive only. It does not change existing field types or
  # delete data, so rerunning this bootstrap remains safe.
  os_curl -ksSf --user "${AUTH}" \
    -X PUT "${OS_URL}/${OS_INDEX}/_mapping" \
    -H 'Content-Type: application/json' \
    --data-binary @- <<JSON
{
  "properties": {
    "source_table": {"type": "keyword"},
    "ingest_version": {"type": "keyword"},
    "embedding_model": {"type": "keyword"},
    "embedding_truncated": {"type": "boolean"},
    "published_at": {"type": "date"},
    "published_at_raw": {"type": "keyword", "ignore_above": 2048},
    "published_at_source": {"type": "keyword"},
    "published_at_confidence": {"type": "keyword"},
    "published_at_precision": {"type": "keyword"},
    "published_at_timezone": {"type": "keyword"},
    "published_at_conflict": {"type": "boolean"},
    "event_start_at": {"type": "date"},
    "event_end_at": {"type": "date"},
    "updated_at": {"type": "date"},
    "ingested_at": {"type": "date"},
    "gkg": {
      "dynamic": false,
      "properties": {
        "themes": {"type": "keyword"},
        "persons": {"type": "keyword"},
        "organizations": {"type": "keyword"},
        "all_names": {"type": "keyword"},
        "locations_name": {"type": "keyword"},
        "locations_country_code": {"type": "keyword"},
        "locations_adm1": {"type": "keyword"},
        "locations_geo": {"type": "geo_point"},
        "tone": {
          "dynamic": false,
          "properties": {
            "tone": {"type": "float"},
            "positive_score": {"type": "float"},
            "negative_score": {"type": "float"},
            "polarity": {"type": "float"},
            "activity_reference_density": {"type": "float"},
            "self_group_reference_density": {"type": "float"},
            "word_count": {"type": "integer"}
          }
        }
      }
    },
    "gdelt": {
      "dynamic": false,
      "properties": {
        "globaleventid": {"type": "keyword"},
        "actor1_name": {"type": "keyword"},
        "actor2_name": {"type": "keyword"},
        "actor1_country": {"type": "keyword"},
        "actor2_country": {"type": "keyword"},
        "event_code": {"type": "keyword"},
        "event_base_code": {"type": "keyword"},
        "event_root_code": {"type": "keyword"},
        "quad_class": {"type": "integer"},
        "action_country": {"type": "keyword"},
        "action_location": {"type": "keyword"},
        "action_geo": {"type": "geo_point"}
      }
    },
    "mentions": {
      "dynamic": false,
      "properties": {
        "count": {"type": "integer"},
        "avg_confidence": {"type": "float"},
        "avg_tone": {"type": "float"}
      }
    }
  }
}
JSON
fi

alias_status="$(os_curl -ksS --user "${AUTH}" -o /dev/null -w '%{http_code}' \
  "${OS_URL}/_alias/${OS_ALIAS}" || true)"
case "${alias_status}" in
  200)
    alias_body="$(os_curl -ksSf --user "${AUTH}" "${OS_URL}/_alias/${OS_ALIAS}")"
    if [ -n "${alias_body}" ]; then
      echo "Alias ${OS_ALIAS} already exists; preserving its current target(s)."
    else
      echo "Alias ${OS_ALIAS} returned an empty response" >&2
      exit 1
    fi
    ;;
  404)
    echo "Creating alias ${OS_ALIAS} -> ${OS_INDEX}..."
    os_curl -ksSf --user "${AUTH}" \
      -X POST "${OS_URL}/_aliases" \
      -H 'Content-Type: application/json' \
      --data-binary @- <<JSON
{"actions":[{"add":{"index":"${OS_INDEX}","alias":"${OS_ALIAS}"}}]}
JSON
    ;;
  401|403)
    echo "OpenSearch authentication failed while checking alias ${OS_ALIAS}" >&2
    exit 1
    ;;
  *)
    echo "Unexpected status ${alias_status} while checking alias ${OS_ALIAS}" >&2
    exit 1
    ;;
esac

echo "Full-article index is ready. No article documents were ingested."
