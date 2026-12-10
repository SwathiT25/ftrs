# Publication-time backfill

This utility implements the safe first stage from `/home/pazil/Articles/read.md`.

## What it does

- Streams article IDs, URLs, titles, and `scraped_at` from a whitelisted `raw` PostgreSQL table.
- Reads a disk cache before fetching the original source page.
- Extracts only explicit `RSS/Atom pubDate/published`, JSON-LD `datePublished`, OpenGraph `article:published_time`, or clearly named HTML publication metadata.
- Uses the documented priority order and records source, confidence, precision, conflicts, errors, and unknowns.
- Emits normalized timestamps in IST with an explicit `+05:30` offset.
- Writes immutable JSONL/audit artifacts and checksums.
- Uses bounded concurrency and a bounded in-flight queue, so it does not materialize the corpus in RAM.
- Performs no OpenSearch writes and never changes the live alias.

`published_at_raw` is preserved exactly as extracted for auditability. It may
contain the source's original timezone/format; all normalized and generated
timestamps use IST. Date-only values remain date-only and are marked with
their precision.

## Safe first run

Run a small sample first from the pipeline directory:

```bash
cd /home/pazil/Articles/gdelt_scraper/gdelt_scraper/gdelt_daily_pipeline
source ../venv/bin/activate
export PGPASSWORD='REDACTED'
./published_at_backfill.py \
  --source-table scraped_articles \
  --start-id 1 \
  --limit 1000 \
  --workers 16 \
  --output-dir /home/pazil/Articles/published_at_backfill/sample-IST
```

Do not put the password in this document, a command history, a manifest, or a
generated report. The output directory must be new or empty; the utility
refuses to overwrite a non-empty directory.

For a full run, omit `--limit`. Resume by selecting the next ID from the last
completed artifact; the database scan is ordered by `id`. Reusing the cache
with `--no-fetch` is supported for an offline audit pass.

## Artifact layout

Each run contains:

```text
articles.enriched.jsonl
chunks.enriched.jsonl
extraction_errors.jsonl
source_conflicts.jsonl
validation_report.json
run_manifest.json
```

The current OpenSearch index is article-grain/full-article, so the chunk artifact
is intentionally empty and the report marks article-to-chunk propagation as
not applicable.

## Loading after approval

Review `validation_report.json`, conflict/unknown counts, checksums, mappings,
and representative retrieval queries first. Only then create a versioned
article index, load the enriched records with the normal full-article document
contract, validate counts/mappings, and atomically switch an alias. Do not use
live `_update_by_query` as the first loading strategy.

The existing live OpenSearch cluster has previously been blocked by disk
flood-stage protection. That operational issue must be resolved and the target
cluster checked before any approved load.
