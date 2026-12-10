# `published_at` Backfill Runbook

## Purpose

Backfill reliable article publication timestamps for the News Media RAG
pipeline. This enables default recent-news retrieval without confusing
publication time with scrape, ingestion, indexing, or event time.

This runbook is intended for the machine/repository that owns the article
ingestion script.

## Safety requirements

- Run the first pass offline or in dry-run mode.
- Do not mutate the current production OpenSearch index or switch aliases until
  the validation report is reviewed and explicitly approved.
- Create a versioned output artifact and retain the previous index/alias so the
  change can be rolled back.
- Never use `scraped_at`, `indexed_at`, `ingested_at`, `updated_at`, or a GDELT
  event/seen timestamp as `published_at`.
- Do not infer a publication date from the article body or a year embedded in a
  URL. If the date cannot be verified, leave it null.
- Do not use an LLM to extract publication dates. Use deterministic metadata
  extraction and parsers.
- Do not place OpenSearch credentials or API keys in generated reports.

## Required output fields

Add these fields to every article document where the value is available:

```json
{
  "published_at": "2026-08-25T10:30:00Z",
  "published_at_raw": "Tue, 25 Aug 2026 16:00:00 IST",
  "published_at_source": "jsonld.datePublished",
  "published_at_confidence": "high",
  "event_start_at": null,
  "event_end_at": null,
  "ingested_at": "2026-08-26T04:00:00Z",
  "updated_at": "2026-08-26T04:00:00Z"
}
```

`published_at` must be normalized to UTC. Preserve the original value in
`published_at_raw` and identify exactly where it came from in
`published_at_source`.

Recommended source values include:

- `provider_api`
- `rss.pubDate`
- `rss.published`
- `jsonld.datePublished`
- `opengraph.article:published_time`
- `html_meta.datePublished`
- `source_specific_metadata`
- `unknown`

Recommended confidence values:

- `high`: explicit publication metadata from the provider or source page
- `medium`: explicit RSS/HTML metadata with a known source timezone
- `low`: date-only or ambiguous metadata; retain for audit but do not use for
  strict recency decisions without an agreed policy
- `unknown`: no verified publication timestamp

If multiple sources disagree, retain the raw values in the backfill report,
choose according to the priority below, and mark the document as a conflict.

## Extraction priority

For each canonical article, use the first valid source in this order:

1. Existing publication metadata from the provider/API.
2. RSS/Atom `pubDate` or `published` value.
3. JSON-LD `datePublished` from the original source page.
4. OpenGraph `article:published_time`.
5. Source-specific HTML metadata with clear publication semantics.
6. Otherwise leave `published_at` as `null`.

Do not use fields named only `dateModified`, `lastmod`, `updated`, `seen`,
`indexed`, `scraped`, or `ingested` as publication time.

Event dates must remain separate in `event_start_at` and `event_end_at`.
An article may describe an old event while being published recently, or may
be published old while describing a later event.

## Backfill procedure

### 1. Identify the ingestion and document contracts

Record the following before running anything:

```text
ingestion repository and commit:
ingestion script/module:
source data/API:
OpenSearch cluster/endpoint:
article index or alias:
chunk index or alias:
stable article ID field:
canonical URL field:
current index mappings:
```

Confirm whether the index stores full articles, chunks, or both. The stable
article ID/canonical URL is required to propagate article metadata to chunks.

### 2. Audit existing data

Before fetching pages or writing data, produce counts for:

- total article documents;
- documents already containing `published_at`;
- documents with only `scraped_at`/`indexed_at`/`ingested_at`;
- documents with a canonical URL;
- duplicate canonical URLs;
- source domains;
- date values outside the expected corpus range.

Also inspect the current mapping:

```http
GET <article-index-or-alias>/_mapping
```

`published_at` should be mapped as a date field. If it is absent or mapped as
text, create a versioned index with the correct mapping; do not change the
live mapping in place.

### 3. Extract and normalize publication dates

For each article:

1. Read existing provider metadata, if present.
2. Canonicalize the source URL.
3. Read from a local cache before making a network request.
4. Fetch the original page/RSS/API data with the source's rate limits.
5. Parse only explicit publication metadata.
6. Parse the value using a strict ISO-8601/RFC-822/source-specific parser.
7. Resolve the source timezone explicitly.
8. Convert timezone-aware values to UTC.
9. Reject invalid and implausible future dates.
10. Emit the enriched record and an audit entry.

Date-only values must retain their original precision and timezone assumption
in the audit report. They must not silently become an exact publication time.

The job must be resumable, deterministic, rate-limited, and idempotent. Store
page/API responses in a cache so a rerun does not refetch every source.

### 4. Produce immutable artifacts

Write the result to a versioned directory, for example:

```text
published_at_backfill/
  2026-09-01T120000Z/
    articles.enriched.jsonl
    chunks.enriched.jsonl
    extraction_errors.jsonl
    source_conflicts.jsonl
    validation_report.json
    run_manifest.json
```

The manifest must include:

- input index/collection and snapshot identifier;
- ingestion repository and commit;
- script version;
- run start/end time;
- parser version;
- source priority rules;
- record counts;
- checksums for output files;
- failed/unknown URL counts.

Do not overwrite an earlier artifact.

### 5. Propagate article metadata to chunks

If retrieval uses chunk documents:

- join each chunk to its parent using the stable article ID;
- copy the validated publication fields to the chunk;
- preserve the same `published_at_source` and confidence;
- report chunks whose parent article cannot be found;
- never derive publication time from chunk-level scrape/index timestamps.

If a chunk cannot be joined safely, leave its publication fields null and
report it rather than guessing.

## OpenSearch loading strategy

Preferred strategy:

1. Create versioned article and chunk indices using the existing index
   templates plus the publication fields.
2. Load the enriched artifact into those indices using the normal bulk loader.
3. Validate document counts and mappings.
4. Run comparison queries against the current and new indices.
5. Keep the current aliases unchanged until approval.
6. Switch aliases atomically only after approval.

If the existing mapping already contains a compatible date field, an update of
the versioned index may be used. A live `_update_by_query` is not the default
plan; it requires a snapshot, a tested rollback, a bounded query, and explicit
approval.

The date mapping should accept normalized UTC values, for example:

```json
"published_at": {
  "type": "date",
  "format": "strict_date_optional_time||epoch_millis"
}
```

Use the repository's existing index-template/bootstrap mechanism rather than
creating a competing mapping script.

## Validation gates

Do not request alias promotion until all of the following are reported:

- no malformed `published_at` values;
- no unreasonably future-dated values, or every anomaly is explained;
- source and confidence distributions are available;
- duplicate/conflicting source values are listed;
- article-to-chunk propagation coverage is measured;
- unknown publication dates are counted separately;
- `scraped_at`, `indexed_at`, `ingested_at`, and event dates were not used as
  publication dates;
- old and new index document counts match, except for documented exclusions;
- representative BM25/vector/trusted retrieval queries work on the new index;
- the original index and alias can be restored quickly.

Test at least these query types:

1. A normal question with no time expression: recent window plus all-time
   relevance fallback.
2. “Latest” or “recent” question: verified publication time required.
3. Explicit year, such as `2021`: only the requested historical range.
4. Mixed query with one recent and one historical subquestion.
5. A query where a strong older article must survive weak recent results.
6. A query with no relevant recent evidence but relevant older evidence.
7. A query whose articles have unknown publication dates.

The backfill job must not add extra LLM calls or sequential OpenSearch calls to
the request path.

## Handoff package

Return these items to the News Media RAG implementation owner:

1. Backfill script path and commit hash.
2. Exact command/configuration used, with secrets removed.
3. Versioned artifact location and checksums.
4. `validation_report.json`.
5. Current and proposed index mappings.
6. Article/chunk propagation statistics.
7. Unknown, invalid, future, and conflicting date samples.
8. Rollback procedure and estimated alias-switch duration.

The RAG recency policy should remain disabled until this handoff is reviewed:

```text
RAG_RECENCY_POLICY_ENABLED=false
```
