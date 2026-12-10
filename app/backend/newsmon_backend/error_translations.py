"""
error_translations.py
======================
Maps known technical failure patterns to calm, plain-language sentences an
analyst can act on without reading a stack trace. This is the layer that
guarantees raw technical output (stack traces, HTTP codes, exception class
names) never reaches the screen unexplained.

Every rule is (regex pattern, human sentence). First match wins. Anything
that matches nothing falls through to a generic, still-honest message.
"""
import re

RULES = [
    # --- Trusted Source (website crawl) and GDELT database-backed runs ---
    (re.compile(r"exceeded \d+s per-site budget", re.I),
     "This website took longer than the 10-minute limit to crawl, so the crawl moved on and recorded it as failed."),

    (re.compile(r"No new article content discovered|no new matching content", re.I),
     "The website was checked and has nothing new in the recent time window (a normal outcome)."),

    (re.compile(r"page\(s\) failed during crawl", re.I),
     "The website opened, but one or more of its pages could not be fetched during the crawl."),

    (re.compile(r"Queue worker crashed|Queue Worker Error", re.I),
     "The scraper's job-queue worker crashed before this run could finish. The run was recorded as failed; the next scheduled run starts fresh."),

    (re.compile(r"Queue worker shut down", re.I),
     "The scraper was restarted while this run was still going, so the run ended early."),

    (re.compile(r"Manually stopped", re.I),
     "The run was stopped before it finished (by an operator or a service restart). Sites reached before the stop are counted; the rest were not crawled."),

    (re.compile(r"index bootstrap failed|returned error: 429|\b429\b.*OpenSearch|OpenSearch.*\b429\b", re.I),
     "OpenSearch refused the request (too many requests, HTTP 429), so articles were scraped but could not be indexed for search."),

    (re.compile(r"Giving up on (\S+) after (\d+) attempts", re.I),
     "Couldn't reach this page after several tries — the source site may be temporarily down or blocking requests."),

    (re.compile(r"No structured incident rows parsed", re.I),
     "This page loaded, but the expected data table wasn't found on it — may mean no incidents were reported, or the page layout changed."),

    (re.compile(r"No update published yet", re.I),
     "Checked — nothing new has been published yet for this date."),

    (re.compile(r"No assessment published yet", re.I),
     "Checked — no assessment has been published yet for this year."),

    (re.compile(r"No new incidents", re.I),
     "Checked — no new incidents found (this is a normal, healthy outcome)."),

    (re.compile(r"HTTP error", re.I),
     "The source website returned an error page instead of the content."),

    (re.compile(r"paywall detected", re.I),
     "Skipped — this article is behind a paywall and can't be read."),

    (re.compile(r"thin/blank content", re.I),
     "The page loaded but had no readable article text yet — it will be retried automatically."),

    (re.compile(r"unsupported content type", re.I),
     "This link didn't point to a readable article (likely a file download, not a webpage)."),

    (re.compile(r"response too large", re.I),
     "This page was unusually large and was skipped to avoid slowing down the run."),

    (re.compile(r"timeout(error)?", re.I),
     "The source website took too long to respond."),

    (re.compile(r"opensearch_ingestion\.py|drain_one", re.I),
     "OpenSearch indexing failed while processing a batch of articles. This will be retried automatically on the next run."),

    (re.compile(r"(TypeError|ValueError|KeyError|AttributeError|IndexError|NoneType|SystemExit)", re.I),
     "An unexpected internal error interrupted this step. Our team has been notified."),

    (re.compile(r"stage blocked|OpenSearch stage blocked|scraping failed", re.I),
     "This step didn't run because an earlier required step failed."),

    (re.compile(r"connection refused|could not connect|connection error", re.I),
     "Couldn't connect to a required service — it may be temporarily unavailable."),

    (re.compile(r"OPENSEARCH_PASSWORD is not set|PGPASSWORD", re.I),
     "This step is missing a required configuration setting and was skipped."),
]

GENERIC_FALLBACK = "Something unexpected happened during this step. See technical details for more."

_INCIDENT_URL_RE = re.compile(r"for https?://\S*?/([a-zA-Z\-]+)-([A-Za-z]{3})-(\d{4})\b")
_COUNTRY_NAME_FIXUPS = {
    "sri-lanka": "Sri Lanka", "south-asia": "South Asia",
}


def _prettify_country(slug: str) -> str:
    fixed = _COUNTRY_NAME_FIXUPS.get(slug.lower())
    if fixed:
        return fixed
    return slug.replace("-", " ").title()


def translate(raw_message: str) -> str:
    """Return the plain-language version of a raw log/error message."""
    if not raw_message:
        return ""

    # Special case: SATP's "no structured incident rows parsed for <url>"
    # includes a country + month + year we can surface directly, instead of
    # showing an identical generic sentence for every country that failed.
    m = _INCIDENT_URL_RE.search(raw_message)
    if m and "No structured incident rows parsed" in raw_message:
        country, mon, year = m.group(1), m.group(2), m.group(3)
        return (
            f"No incident data found for {_prettify_country(country)} ({mon} {year}) — "
            f"may mean none were reported that month, or the page format changed."
        )

    for pattern, friendly in RULES:
        if pattern.search(raw_message):
            return friendly
    return GENERIC_FALLBACK


def translate_with_flag(raw_message: str):
    """Same as translate(), but also reports whether we recognized the pattern
    (useful so the UI can decide whether to show a 'Technical details' link)."""
    if not raw_message:
        return "", False
    for pattern, friendly in RULES:
        if pattern.search(raw_message):
            return friendly, True
    return GENERIC_FALLBACK, False
