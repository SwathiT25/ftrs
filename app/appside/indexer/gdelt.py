"""App-side GDELT indexer: sanitized articles on the app copy -> BGE-M3 embeddings -> the app's OpenSearch index.

Before the split, the crawler's GDELT pipeline embedded and indexed articles itself (steps 5 and 8). In landing mode the
crawler skips that (GDELT_OPENSEARCH_STAGE=0) and this worker does it on the app side, so the internet-facing zone never
holds OpenSearch or embedding credentials.

It runs the team's own script (vendor/opensearch_ingestion.py, unchanged) and changes one thing: article rows come from
`clean.news_articles` (written by importer.news after fortress-sanitize) joined back to the replicated raw table for the
article id. Quarantined rows are not in the clean table, so they are never embedded or indexed. Document ids, fields,
embeddings and the index mapping are exactly what the app reads today.

Targets come only from the environment, and every host must be listed in APPSIDE_ALLOWED_HOSTS. The vendored script
defaults to the production database and OpenSearch; this wrapper refuses to run on those defaults.

usage (one source table per run; resumable through the checkpoint file):
  APPSIDE_ALLOWED_HOSTS=app-pg,app-os,embed PGHOST=app-pg PGPORT=5432 PGDATABASE=app_news PGUSER=... PGPASSWORD=... \
  OPENSEARCH_URL=https://app-os:9200 OPENSEARCH_PASSWORD=... EMBEDDING_URL=http://embed/v1/embeddings \
  python -m indexer.gdelt --source-table scraped_articles --limit 1000000000 \
      --checkpoint-file /state/gdelt-scraped_articles.json --resume
"""
from __future__ import annotations
import os, sys
from urllib.parse import urlsplit

from vendor import opensearch_ingestion as osi

REQUIRED_ENV = ("APPSIDE_ALLOWED_HOSTS", "PGHOST", "PGPORT", "PGDATABASE", "PGUSER", "OPENSEARCH_URL", "EMBEDDING_URL")
# target flags would bypass the environment check; targets are set by the deployment, not by the caller
FORBIDDEN_FLAGS = ("--host", "--port", "--dbname", "--user", "--opensearch-url", "--embedding-url")

_vendored_query = osi.build_article_query


class TargetRefused(SystemExit):
    pass


def check_targets(env: dict, argv: list[str]) -> list[str]:
    """Returns the target hosts; raises TargetRefused when a target is missing, set by flag, or not allowed."""
    missing = [k for k in REQUIRED_ENV if not env.get(k, "").strip()]
    if missing:
        raise TargetRefused(f"refused: set {', '.join(missing)} (the vendored defaults point at production)")
    flags = [a for a in argv if a.split("=", 1)[0] in FORBIDDEN_FLAGS]
    if flags:
        raise TargetRefused(f"refused: targets come from the environment only, not {', '.join(flags)}")
    allowed = {h.strip().lower() for h in env["APPSIDE_ALLOWED_HOSTS"].split(",") if h.strip()}
    hosts = [env["PGHOST"].strip().lower(),
             (urlsplit(env["OPENSEARCH_URL"]).hostname or "").lower(),
             (urlsplit(env["EMBEDDING_URL"]).hostname or "").lower()]
    bad = [h for h in hosts if h not in allowed]
    if bad:
        raise TargetRefused(f"refused: {', '.join(bad)} not in APPSIDE_ALLOWED_HOSTS")
    return hosts


def clean_rows_sql(source_table: str) -> str:
    """The raw table restricted to rows that passed sanitize, with the cleaned title and content."""
    src = osi.validate_table_identifier(source_table)
    gid = "" if source_table in osi.TABLES_WITHOUT_GLOBALEVENTID else "s.globaleventid, "
    return (f"(SELECT s.id, {gid}s.sourceurl, c.title AS article_title, c.content AS article_content, s.scraped_at"
            f" FROM {osi.DB_SCHEMA}.{src} s JOIN clean.news_articles c ON c.source_url = s.sourceurl) sa")


def build_clean_query(source_table: str, *args, **kwargs) -> str:
    sql = _vendored_query(source_table, *args, **kwargs)
    needle = f"FROM {osi.DB_SCHEMA}.{osi.validate_table_identifier(source_table)} sa\n"
    if sql.count(needle) != 1:
        raise RuntimeError("vendor/opensearch_ingestion.py changed its article query; update indexer/gdelt.py")
    return sql.replace(needle, f"FROM {clean_rows_sql(source_table)}\n")


def main(argv: list[str] | None = None) -> int:
    argv = list(sys.argv[1:] if argv is None else argv)
    check_targets(dict(os.environ), argv)
    osi.build_article_query = build_clean_query
    return osi.main(argv)


if __name__ == "__main__":
    raise SystemExit(main())
