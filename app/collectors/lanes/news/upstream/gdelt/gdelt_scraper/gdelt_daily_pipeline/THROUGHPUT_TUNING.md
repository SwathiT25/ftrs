# Scrape throughput tuning — `scrape_daily_urls.py`

## Date

2026-08-07

## Why this exists

The first version of `scrape_daily_urls.py` used a plain `requests` +
`ThreadPoolExecutor` fetch engine (24 workers, 5 concurrent per domain).
Against a real 116K-URL single-day GDELT batch it measured **~5 URL/s**,
which projected to **~30 hours** for a 565K-URL backfill (Aug 1-6 combined).
That's far too slow for a job meant to run nightly against ~100K+ URLs/day.

## Machine specs (this box)

- 48 CPU cores
- 125 GB RAM
- `ulimit -n` = 1,048,576 (file descriptors are not a constraint)
- High-throughput NIC, confirmed idle/unsaturated during benchmarking

## Diagnosis

During a benchmark run, system-wide CPU stayed at **~3% total** across all
48 cores (`top` snapshot: `%Cpu(s): 2.0 us, 1.1 sy, 96.9 id`). This workload
is **network/remote-latency bound, not CPU-bound** — the constraint is how
many in-flight HTTP requests we can sustain against thousands of diverse,
often-slow news domains, not local parsing or DNS-resolution compute.
That ruled out "add more parser processes" as a fix and pointed straight at
raising connection concurrency.

## Fix

Replaced the thread-per-request `requests` engine with the async engine
already proven in this project's `code_safe_resume_fast_export.py` (Stage 1
async path): `aiohttp` with a custom DNS-cached resolver, a domain-aware
round-robin scheduler with adaptive per-domain concurrency (starts low,
doubles on repeated success, capped), a circuit breaker per domain, and
`ProcessPoolExecutor` for trafilatura parsing (isolates native
segfaults/GIL contention from the event loop).

## Benchmark results (real URLs from the Aug 1-6 GDELT backlog, no DB writes)

| Config | Sample size | Elapsed | Throughput | Notes |
|---|---:|---:|---:|---|
| Old: `requests`+`ThreadPoolExecutor`, 24 workers, 5/domain | ~24,000 (production run) | 4,749s | ~5.0 url/s | Original engine; abandoned |
| New async: 512 workers, 6-64/domain, 24 parsers | 6,000 | 208s | 28.8 url/s | First async pass |
| New async: 1024 workers, 8-96/domain, 24 parsers | 6,000 | 103s | 58.4 url/s | |
| New async: 2048 workers, 8-96/domain, 32 parsers | 8,000 | 154s | 52.0 url/s | **Regression** — event-loop overhead exceeds any gain past ~1024 |
| New async: 1024 workers, 8-96/domain, 24 parsers (confirm) | 15,000 | 232s | **64.7 url/s** | Chosen config, confirmed on larger sample |

**~13x throughput improvement** (5.0 → 64.7 url/s) from switching engines
and tuning concurrency. A 565K-URL backfill drops from a projected ~30
hours to **~2.3 hours**.

## Chosen defaults (current `scrape_daily_urls.py`)

```python
GLOBAL_WORKERS = 1024
PARSE_CONCURRENCY = 24
PER_DOMAIN_START = 8
PER_DOMAIN_MAX = 96
DOMAIN_BREAKER_THRESHOLD = 6
```

For ordinary nightly volume (~100K-120K unique URLs/day, per the Aug 1-6
daily counts) this should finish comfortably within an hour.

## If you need to re-tune later

- If the machine changes (more/fewer cores, different network), or GDELT's
  daily URL volume changes materially, re-run the benchmark: monkey-patch
  `scrape_daily_urls.GLOBAL_WORKERS` / `PER_DOMAIN_START` / `PER_DOMAIN_MAX`
  in a throwaway script, call `scrape_urls(sample_urls, 2, lambda r: None,
  lambda batch: None, 100000)` on a few-thousand-URL real sample (a no-op
  `on_batch_flush` skips DB writes so benchmarking doesn't pollute
  `raw.scraped_articles`), and time it.
- Watch system CPU (`top`) while benchmarking. If it's pegged near 100%
  across cores, `PARSE_CONCURRENCY` is the bottleneck and raising worker
  count won't help — add parser processes instead. If CPU stays low (as it
  did here), the bottleneck is connection concurrency — keep raising
  `GLOBAL_WORKERS` until throughput plateaus or regresses (it plateaued/
  regressed past 1024 here).
- Don't raise `PER_DOMAIN_MAX` carelessly — it's a politeness ceiling
  against individual news sites, not just a speed knob. 96 was chosen
  because GDELT URLs are highly domain-diverse; a workload concentrated on
  fewer domains (like the original `code.py`/`code_safe_resume_fast_export.py`
  GDELT-event-URL scrapes) should stay closer to that project's own
  historical default of 4-32.
