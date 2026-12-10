#!/usr/bin/env bash
# Copy the scraper's published_date into raw.article_publication_metadata for trusted articles (so OpenSearch/chat/Trending get published_at).
. "$(dirname "$0")/_common.sh"
NAME=fc-job-trusted-pubmeta; fresh_container "$NAME"
exec docker run --rm --name "$NAME" --network host --user 10002 "${DB_ENV[@]}" -e PGPASSWORD \
  --entrypoint python "$APPSIDE_IMAGE" -m enrich.trusted_pubmeta --limit "${PUBMETA_LIMIT:-5000}" "$@"
