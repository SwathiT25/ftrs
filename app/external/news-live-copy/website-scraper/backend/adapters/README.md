# Per-site adapters

Read this before `queue_manager.py`/`crawler.py` (~3000/~1300 lines) — the
adapter surface below is all you need to add or fix a site.

## Why this exists

See `plan.md` at the repo root. Short version: one generic crawler cannot
reliably cover ~60 news sites with wildly different CMSs and bot defenses.
Sites that expose a structured API (WordPress REST, Quintype JSON, RSS/Atom)
get a shared adapter that talks to the API directly. Sites with no API but
stable HTML get a declarative JSON spec. Only sites that need genuinely
custom logic get bespoke Python.

**Every domain with no adapter registered keeps using the exact same
generic HTML-crawl pipeline as before.** Adding an adapter is additive and
cannot regress an unconverted site.

## How dispatch works

`backend/adapters/dispatch.py::try_adapter_crawl()` runs once per seed URL,
before the existing crawl pipeline, for `source_type="direct"` runs only. If
`config/site_adapters/*.json` has an entry for that domain, the adapter runs
end-to-end and writes `CrawledURL` rows directly — the generic pipeline
never touches that domain. If there's no entry, dispatch is a no-op and the
URL flows into the generic pipeline exactly as it always has.

## The three tiers

1. **Platform adapters** (`platforms/wordpress.py`, `quintype.py`, `feed.py`)
   — one adapter, many domains, zero per-site code. Register a domain by
   adding one line to a `config/site_adapters/*.json` file:
   ```json
   {"domain": "eastmojo.com", "adapter": "wordpress"}
   ```
   `feed` additionally accepts an optional `"feed_urls": [...]` when the
   seed URL is a language/section subpath (e.g. `rfa.org/burmese`) rather
   than a whole domain, since feed auto-discovery operates on the domain root.

2. **Declarative** (`platforms/declarative.py`) — no API, but stable listing
   + article HTML. Still zero Python — write a `spec` object instead:
   ```json
   {
     "domain": "sipri.org",
     "adapter": "declarative",
     "spec": {
       "listing_url_template": "https://www.sipri.org/latest/news?page={page}",
       "article_link_selector": "a.some-listing-class",
       "title_selector": "h1",
       "content_selector": "div.field--name-body",
       "date_selector": "time[datetime]"
     }
   }
   ```
   Only `listing_url_template` and `article_link_selector` are required —
   everything else falls back to `Crawler.analyze_page()`'s generic
   extraction (trafilatura + JSON-LD + meta tags), which is usually enough.
   **Try this tier before writing bespoke Python.**

3. **Bespoke** (`sites/<site>.py`) — only when 1 and 2 genuinely can't
   express the site. Subclass `backend.adapters.base.SiteAdapter`, implement
   `collect()`, register it:
   ```json
   {"domain": "dawn.com", "adapter": "bespoke", "module": "backend.adapters.sites.dawn_com", "class": "DawnAdapter"}
   ```

## The contract (`base.py`)

`collect(seed_url, keywords, since, until, full_dump, cursor)` is a
**generator** yielding `ArticleRecord` — discovery and extraction happen
together, one record at a time:

| field | meaning |
|---|---|
| `url`, `title`, `full_content`, `description`, `author`, `language`, `image_url` | maps straight onto the `CrawledURL` row |
| `published_date` | the genuinely-extracted publish date, or `None` if unverifiable. **Never fall back to "now"** — that's `dispatch.py`'s job if it wants to, and for the 3-month China cutoff a wrong fallback silently defeats the filter. |
| `matched_keywords` | which of `keywords` this article matches. In `full_dump` mode, tag every article (don't filter); in keyword mode, only yield articles that match. |

`since`/`until` bound the date window. **`full_dump=True` means: results are
newest-first, and you must stop paginating (not just stop yielding) once you
see a `published_date` older than `since`** — reading the rest of a 10-year
archive after the window closes is exactly the bug plan.md's Phase 1f exists
to prevent. In keyword mode (`full_dump=False`), there is deliberately no
such early stop — the "no caps, no date limit" decision means walk the full
archive on a keyword match.

`cursor` is your resume state, round-tripped opaquely through
`SearchQuery.adapter_cursor` — `get_cursor()` returns whatever you want,
`collect()` receives it back verbatim on the next run of the same domain.
Cheap to skip (return `{}`) if you don't want resumability; every platform
adapter here implements it, so copy one if unsure of the shape.

## Verifying a site

```
python tools/verify_site.py <domain> --keyword <term>
python tools/verify_site.py chinadaily.com.cn --china
```

Runs the adapter end-to-end against a scratch `SearchQuery`/SQLite row and
prints a scorecard (article count, % with a real `published_date`, % with
real body content, pagination sanity, no stored challenge pages). This is
the definition of "done" for a site — see plan.md Phase 1g.

## Known network constraint

Some domains (confirmed during planning: `dawn.com`, `brecorder.com`,
`stats.gov.cn`, `thebalochistanpost.net`, `khama.com`, `defencejournalbd.com`)
were unreachable (connection failure, not a 403/challenge) from the sandbox
this was built in — plausibly datacenter-IP blocking rather than a real
per-site problem. Adapters for these were written best-effort from public
knowledge of their CMS but **could not be live-verified here**. Run
`verify_site.py` against them from the actual deployment host before
trusting their status in `SITE_STATUS.md`.
