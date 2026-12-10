"""Checks a website URL with the scraper's own validation before it is saved for scraping.

check(url) returns a short summary when the scraper reports the website as SUPPORTED.
It raises InvalidUrl(reason) with a plain-language reason otherwise, and
ValidationUnavailable when the scraper's validation could not be reached.
"""
from urllib.parse import urlparse

from . import trusted_source_client
from .trusted_source_client import TrustedSourceAPIError

VALIDATE_PATH = "/api/ts/website-setup/validate"
VALIDATE_TIMEOUT_SECONDS = 90  # the scraper fetches the site and extracts a sample article


class InvalidUrl(ValueError):
    """The URL is not valid to scrape. The message is the reason shown to the user."""


class ValidationUnavailable(Exception):
    """The scraper's validation service could not be reached."""


def _sentence(text: str) -> str:
    text = str(text).strip()
    return text if text.endswith((".", "!", "?")) else text + "."


def _reason_from(result: dict) -> str:
    diag = result.get("diagnostic_info") or {}
    reason = str(diag.get("reason") or result.get("reason") or "").strip()
    if "resolve host" in reason.lower():
        return "the website name could not be found (DNS lookup failed). Check the spelling of the address."
    if not reason:
        status = str(result.get("status") or "unknown")
        reason = f"the scraper does not support this website (status {status})"
    parts = [_sentence(reason)]
    if diag.get("recommendation"):
        parts.append(_sentence(diag["recommendation"]))
    if result.get("missing_fields"):
        parts.append("Missing: " + ", ".join(map(str, result["missing_fields"])) + ".")
    return " ".join(parts)


def _check_format(url: str) -> str:
    url = (url or "").strip()
    if not url:
        raise InvalidUrl("the URL is empty.")
    if any(c.isspace() for c in url):
        raise InvalidUrl("the URL contains spaces.")
    parsed = urlparse(url)
    if parsed.scheme not in ("http", "https") or not parsed.netloc:
        raise InvalidUrl("enter a full website address starting with http:// or https://")
    return url


def check(url: str) -> dict:
    url = _check_format(url)
    try:
        result = trusted_source_client._request(
            "POST", VALIDATE_PATH, body={"url": url}, read_timeout=VALIDATE_TIMEOUT_SECONDS
        )
    except TrustedSourceAPIError as exc:
        raise ValidationUnavailable(str(exc)) from exc
    if not isinstance(result, dict):
        raise ValidationUnavailable("the scraper returned an unexpected answer")

    if result.get("already_registered"):
        label = result.get("existing_source_label")
        raise InvalidUrl("this website is already added" + (f" as '{label}'." if label else "."))
    if str(result.get("status", "")).upper() != "SUPPORTED":
        raise InvalidUrl(_reason_from(result))

    sample = result.get("extracted_sample_article") or {}
    return {
        "domain": result.get("domain"),
        "normalized_url": result.get("normalized_url"),
        "adapter": result.get("adapter_type") or result.get("adapter_name"),
        "discovery": result.get("discovery_channel"),
        "links_found": result.get("discovered_links_count"),
        "sample_title": sample.get("title"),
        "sample_chars": sample.get("content_length"),
    }
