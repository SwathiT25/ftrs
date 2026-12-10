"""
backend/adapters/base.py

The adapter contract. Every platform adapter (backend/adapters/platforms/)
and bespoke per-site adapter (backend/adapters/sites/) implements the same
shape: collect() is a generator that discovers AND extracts articles in one
pass (no separate HTML fetch step needed for API-driven tiers), yielding
fully-populated ArticleRecord objects the dispatcher can write straight to
CrawledURL rows.
"""
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any, Dict, Iterator, List, Optional


@dataclass
class ArticleRecord:
    """One article, ready to become a CrawledURL row. Fields map directly
    onto CrawledURL columns of the same name; see adapters/dispatch.py."""
    url: str
    title: str = "Untitled"
    full_content: str = ""
    description: str = ""
    author: str = "Unknown"
    language: Optional[str] = None
    image_url: Optional[str] = None
    published_date: Optional[datetime] = None
    matched_keywords: List[str] = field(default_factory=list)
    # Debug-only payload (e.g. the raw API JSON). Never persisted.
    raw: Optional[Dict[str, Any]] = None


class SiteAdapter:
    """Base class -- subclass and override collect(). Not using
    typing.Protocol/ABC on purpose: this is an in-house plugin surface with
    exactly one required method, and a plain class keeps the per-site files
    agents write short."""

    #: short identifier, e.g. "wordpress", "quintype", "declarative:sipri.org"
    name: str = "base"

    def collect(
        self,
        seed_url: str,
        keywords: List[str],
        since: Optional[datetime],
        until: Optional[datetime],
        full_dump: bool,
        cursor: Optional[Dict[str, Any]],
    ) -> Iterator[ArticleRecord]:
        """
        Discover + extract articles for one domain.

        seed_url:   the direct_urls entry that resolved to this adapter.
        keywords:   parsed keyword list. Empty when the run is keyword-free
                    (e.g. the Chinese-site full dump).
        since:      only articles published on/after this date should be
                    returned. None = no lower bound ("no cap" keyword runs).
        until:      only articles published on/before this date. Usually None.
        full_dump:  True for the Chinese 3-month full-dump mode: collect
                    EVERY article in the window regardless of keyword match,
                    tagging matched_keywords on each rather than filtering.
                    Implementations should stop paginating once results (which
                    must be newest-first) fall older than `since` -- see
                    plan.md Phase 1f ("stop-when-older-than-cutoff").
        cursor:     resume position from SearchQuery.adapter_cursor for this
                    domain, or None/{} on a fresh run. Whatever shape the
                    adapter wants -- round-tripped opaquely by the dispatcher.

        Must be a generator (use `yield`), not a function returning a list --
        callers may consume it lazily and a full_dump adapter is expected to
        stop yielding once it walks past the date window rather than reading
        the entire archive.
        """
        raise NotImplementedError

    def get_cursor(self) -> Dict[str, Any]:
        """Resume position after collect() has been fully consumed. Default:
        no resumability (every run starts fresh) -- override to support it."""
        return {}
