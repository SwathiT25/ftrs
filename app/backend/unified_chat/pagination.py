"""Opaque, server-side pagination cursors for the unified-chat source adapters.

A cursor travels from one adapter page to the next *inside the server only*: it is stored on
``BranchResult.continuation`` (excluded from every serialization) and handed back to the adapter
as the optional ``cursor`` argument of ``retrieve`` / ``_author_listing``. It is never put in a
prompt, trace, API response or history payload.

Two kinds:
* ``keyset``  - time-ordered listings. ``positions`` holds the last returned ``(timestamp, pk)`` per
  ``"<subquery id>|<table>"`` (ordering is ``timestamp DESC, pk DESC``); the next page is the rows
  strictly after that key. ``authors`` (author as matched), ``strict/start/end`` (time window) and
  ``total`` (estimate taken on page one) are the listing parameters.
* ``exclude`` - semantic/keyword retrieval. ``ids`` are the native ids already returned (newest
  ``MAX_EXCLUDED_IDS`` kept) and ``offset`` is the rank window start; the next page skips ``ids``.

Encoding is base64url(JSON) plus a short checksum; ``decode_cursor`` validates strictly and returns
None for anything malformed, foreign (other source/kind) or tampered - never an exception.
"""

from __future__ import annotations

import base64
import binascii
import hashlib
import json
from datetime import datetime
from typing import Literal

from pydantic import Field, ValidationError, field_validator, model_validator

from .contracts import ContractModel

CURSOR_VERSION = 1
MAX_EXCLUDED_IDS = 100
MAX_OFFSET = 300
MAX_CURSOR_CHARS = 16000
_CHECK_LEN = 12


class PageCursor(ContractModel):
    v: Literal[1] = CURSOR_VERSION
    kind: Literal["keyset", "exclude"]
    source: Literal["news", "social"]
    # keyset
    strict: bool = False
    start: datetime | None = None
    end: datetime | None = None
    authors: dict[str, str] = Field(default_factory=dict, max_length=8)
    positions: dict[str, tuple[datetime, str]] = Field(default_factory=dict, max_length=64)
    total: int | None = Field(default=None, ge=0)
    # exclude
    ids: tuple[str, ...] = Field(default=(), max_length=MAX_EXCLUDED_IDS)
    offset: int = Field(default=0, ge=0, le=MAX_OFFSET)

    @field_validator("start", "end")
    @classmethod
    def _aware(cls, value: datetime | None) -> datetime | None:
        if value is not None and (value.tzinfo is None or value.utcoffset() is None):
            raise ValueError("cursor datetimes must be timezone-aware")
        return value

    @model_validator(mode="after")
    def _kind_fields(self) -> "PageCursor":
        if self.kind == "keyset" and (self.ids or self.offset):
            raise ValueError("keyset cursor carries no exclude fields")
        if self.kind == "exclude" and (self.positions or self.authors or self.total is not None):
            raise ValueError("exclude cursor carries no keyset fields")
        if any(not i or len(i) > 300 for i in self.ids):
            raise ValueError("bad excluded id")
        return self


def _check(body: str) -> str:
    return hashlib.sha256(body.encode("ascii")).hexdigest()[:_CHECK_LEN]


def encode_cursor(cursor: PageCursor) -> str:
    raw = json.dumps(cursor.model_dump(mode="json", exclude_defaults=False), separators=(",", ":"), sort_keys=True)
    body = base64.urlsafe_b64encode(raw.encode("utf-8")).decode("ascii").rstrip("=")
    return body + _check(body)


def decode_cursor(raw: object, *, source: str, kind: str | None = None) -> PageCursor | None:
    """Parse a cursor for ``source`` (and ``kind`` when given); None when absent, invalid or foreign."""
    if not isinstance(raw, str) or not (_CHECK_LEN < len(raw) <= MAX_CURSOR_CHARS) or not raw.isascii():
        return None
    body, check = raw[:-_CHECK_LEN], raw[-_CHECK_LEN:]
    if check != _check(body):
        return None
    try:
        data = json.loads(base64.urlsafe_b64decode(body + "=" * (-len(body) % 4)))
        cursor = PageCursor.model_validate(data)
    except (ValueError, TypeError, binascii.Error, ValidationError):
        return None
    if cursor.source != source or (kind is not None and cursor.kind != kind):
        return None
    return cursor


def exclude_cursor(source: str, ids: list[str] | tuple[str, ...], offset: int) -> str:
    """Build an ``exclude`` cursor (newest ``MAX_EXCLUDED_IDS`` ids; offset clamped)."""
    unique = tuple(dict.fromkeys(ids))[-MAX_EXCLUDED_IDS:]
    return encode_cursor(PageCursor(kind="exclude", source=source, ids=unique,
                                    offset=max(0, min(int(offset), MAX_OFFSET))))


def trim_cursor(cursor: str | None, *, source: str, previous: str | None, kept: list | tuple,
                dropped: list | tuple) -> str | None:
    """Re-aim ``cursor`` at only the evidence that was actually kept after the service capped a page.

    ``kept``/``dropped`` are EvidenceItem-likes (``native_id``, ``subquery_id``, ``published_at``). An
    ``exclude`` cursor forgets the dropped ids and winds its rank window back; a ``keyset`` cursor restarts from
    ``previous`` (the cursor this page was fetched with) advanced only past the kept rows. Unreadable -> unchanged.
    """
    page = decode_cursor(cursor, source=source)
    if page is None:
        return cursor
    if page.kind == "exclude":
        gone = {item.native_id for item in dropped}
        ids = tuple(i for i in page.ids if i not in gone)
        return exclude_cursor(source, ids, page.offset - (len(page.ids) - len(ids)))
    before = decode_cursor(previous, source=source, kind="keyset")
    positions = dict(before.positions) if before else {}
    for item in kept:
        table, _, pk = item.native_id.partition(":")
        if item.published_at is not None and pk:
            positions[f"{item.subquery_id}|{table}"] = (item.published_at, pk)
    return encode_cursor(page.model_copy(update={"positions": positions}))


def merge_cursors(first: str | None, second: str | None, *, source: str) -> str | None:
    """Cursor for a branch built from two retrievals (an original page plus a targeted retry).

    Two ``exclude`` cursors combine (union of returned ids, the further rank window), so neither page repeats;
    otherwise the first readable one wins (keyset positions cannot be merged), else the other.
    """
    a, b = decode_cursor(first, source=source), decode_cursor(second, source=source)
    if a is not None and b is not None and a.kind == b.kind == "exclude":
        return exclude_cursor(source, (*a.ids, *b.ids), max(a.offset, b.offset))
    return first if a is not None else second if b is not None else (first or second)


__all__ = ["PageCursor", "merge_cursors", "trim_cursor", "MAX_EXCLUDED_IDS", "MAX_OFFSET", "decode_cursor", "encode_cursor", "exclude_cursor"]
