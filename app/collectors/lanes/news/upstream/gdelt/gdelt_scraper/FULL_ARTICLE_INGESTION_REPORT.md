# Full DONE-Article Ingestion Report

## Date

2026-08-02

## Source

The ingestion processed the per-sheet DONE exports:

```text
articles_output_URLs_002_done.json
articles_output_URLs_003_done.json
articles_output_URLs_004_done.json
articles_output_URLs_005_done.json
articles_output_URLs_006_done.json
articles_output_URLs_007_done.json
articles_output_URLs_008_done.json
articles_output_URLs_009_done.json
articles_output_URLs_010_done.json
```

## Ingestion method

The ingestion was performed as a bounded streaming pipeline:

1. DONE JSON files were read incrementally with `ijson`.
2. URLs were staged into temporary PostgreSQL tables.
3. Duplicate URLs were removed before mapping.
4. GKG URL matches were checked using `gdelt_gkg.documentidentifier`.
5. Event IDs were mapped using:
   - `gdelt_events.sourceurl`
   - `gdelt_mentions.mentionidentifier`
6. When multiple event IDs matched, the minimum `globaleventid` was selected.
7. Article records were inserted in small batches into `news_media.scraped_articles`.
8. Existing records were protected with `ON CONFLICT (sourceurl) DO NOTHING`.

The process never loaded the complete article corpus into local RAM.

## Results

| Metric | Result |
|---|---:|
| DONE records processed | 3,642,966 |
| Unique staged source URLs | 3,642,966 |
| GKG URL matches | 3,626,495 |
| URLs mapped to `globaleventid` | 887,300 |
| GKG-only/unmapped event IDs | 2,755,666 |
| New rows inserted | 3,627,172 |
| Duplicate URLs ignored | 15,794 |
| Final `scraped_articles` rows | 5,672,421 |

## Final event-ID coverage

| `globaleventid` state | Rows |
|---|---:|
| Non-NULL | 2,916,755 |
| NULL | 2,755,666 |

The NULL values are intentional. `gdelt_gkg` contains `documentidentifier` and `gkgrecordid`, but it does not contain `globaleventid`. A GKG-only match was therefore not assigned a guessed event ID.

## Duplicate verification

The final database check reported:

```text
duplicate sourceurl count = 0
```

The unique constraint on `news_media.scraped_articles.sourceurl` prevented duplicate inserts safely.

## Stored fields

The ingestion populated:

- `globaleventid`
- `sourceurl`
- `article_title`
- `article_content`

The source DONE exports did not contain raw HTML, so `raw_html` was not populated by this ingestion.

## Completion status

The ingestion process completed normally after approximately 67 minutes.

