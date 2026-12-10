# Trusted reconciliation correction — 27 October 2026 (IST)

The `full-articles` alias spans `full-articles-000001` and
`full-articles-000002`. OpenSearch returns per-document errors when `_mget`
addresses that alias. The old reconciler treated those errors as missing IDs,
which caused repeated embedding and replacement of the trusted articles in
the write index, with new `ingested_at` timestamps.

The reconciler now resolves concrete indices from the mapping response,
checks every target, and unions existing IDs. HTTP failures, per-document
errors, missing or invalid `found` values, wrong IDs, and incomplete responses
abort reconciliation before any selected articles are submitted for indexing.
An article present in any target is skipped, preserving its current timestamp,
content and embedding. Alias targets are resolved once per ingestion process;
new processes resolve them again.

Validation:

- Regression tests from the repository root:
  `gdelt_scraper/venv/bin/python -m unittest -v test_opensearch_reconciliation`.
- Live read-only PostgreSQL/OpenSearch audit: 190,815 trusted source IDs checked;
  190,815 found; zero missing.
- Production reconciliation command: 190,815 scanned, zero missing,
  zero embedded, zero indexed; completed in 13.7 seconds.

The hourly trusted runner already invokes this reconciler, so subsequent jobs
automatically load the correction. Do not remove the old index from the shared
alias based only on trusted coverage: it also contains GDELT history.

## Duplicate cleanup

The 27 October audit scanned all 3,582,002 documents in the write index and
compared their IDs with the older index. It found 100,442 redundant copies:
93,677 trusted articles and 6,765 GDELT articles. Identity checks compared the
source table, article ID and URL; no conflicts were found. Content hashes matched
for 99,704 pairs and differed for 738 pairs.

`deduplicate_opensearch.py` provides separate audit, cleanup and verification
commands. Cleanup saves each complete removed document, including its embedding,
to a compressed archive and flushes it to disk before submitting a deletion.
Each deletion uses the document's sequence number and primary term to detect
concurrent changes. The copy with the later ingestion timestamp is retained;
index numbering alone does not determine the winner. The trusted and GDELT
archives are separate because the GDELT copies in the older index were ingested
later than their identical-content counterparts in the write index.

Archives contain the full OpenSearch get response under `old`, plus the retained
index and version. To recover a removed copy, restore `old._source` using
`old._index` and `old._id`; inspect the current document first to avoid replacing
subsequent changes. Audit candidates and per-batch deletion results provide the
exact affected IDs. Neither index nor the shared alias is removed by cleanup.

Completed verification at 16:22:50 IST on 27 October 2026:

- 100,442 affected IDs checked: zero duplicate pairs remaining, zero articles missing.
- Both archives were read completely: 93,677 trusted copies and 6,765 GDELT copies.
- Recovery files are stored outside rotating logs at
  `/home/pazil/Articles/opensearch_backups/dedup_20261027/` (about 1.17 GB compressed).
- The external classification service's historical QA run still needs its own
  recovery; removing duplicates does not restore the inputs recorded for that run.

This correction prevents unnecessary writes by trusted missing-ID reconciliation.
It does not implement content revision synchronization or change the external
classification/QA service. That service's run-1499 recovery and identity checks
require its own code and row-level QA evidence.
