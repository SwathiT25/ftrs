# POJK Protest URL Scrape and Ingestion Report

## Date

2026-08-03

## Source file

```text
/home/pazil/Articles/pojk_protest_urls.csv
```

The CSV contained the columns:

```text
url, source_table, globaleventid, date
```

## Processing method

1. The CSV was read and deduplicated by URL.
2. Existing URLs were checked against `news_media.scraped_articles.sourceurl` before scraping.
3. Existing URLs were skipped.
4. New URLs were scraped using the project’s fast HTTP/Trafilatura scraper.
5. Successful articles were mapped to the minimum matching `globaleventid` from:
   - `news_media.gdelt_events.sourceurl`
   - `news_media.gdelt_mentions.mentionidentifier`
6. GKG URL matches were also checked using `gdelt_gkg.documentidentifier`.
7. New records were inserted into `news_media.scraped_articles`.
8. Duplicate insertion was protected by the unique `sourceurl` constraint.

## Results

| Metric | Result |
|---|---:|
| CSV rows | 550 |
| Unique URLs | 550 |
| Already present before scraping | 201 |
| URLs scraped | 349 |
| Successfully scraped | 201 |
| Failed/thin/unusable | 148 |
| New rows inserted | 201 |
| CSV URLs represented after run | 402 |
| Event IDs mapped | 97 |
| GKG-only matches without event ID | 86 |

## Event-ID behavior

For successful new articles:

- The minimum matching event ID was selected when multiple event or mention rows existed.
- GKG-only matches were retained with `NULL globaleventid`.
- No event ID was fabricated from `gkgrecordid` or the CSV timestamp.

## Duplicate handling

The 201 URLs already present in `scraped_articles` were not scraped again. New inserts used the database’s unique `sourceurl` protection.

## Output log

Detailed per-URL scrape results are stored in:

```text
/home/pazil/Articles/pojk_protest_scrape_results.jsonl
```

The log contains the URL, scrape status, HTTP status, title, extracted content, and error information where applicable.

## Completion status

The POJK scraping and ingestion job completed successfully.

