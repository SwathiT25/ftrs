"""The News "Source" filter: which source families a Report Generator search or an Alert Session draws on.

Three families, plus an explicit "all":

* ``gdelt``   -- ``scraped_articles`` in the ``full-articles`` index (articles discovered through GDELT)
* ``trusted`` -- ``scraped_articles_trusted`` in the same index (the trusted-site crawler)
* ``satp``    -- the South Asia Terrorism Portal tables ``raw.satp_*`` in shaktidb_news (services/satp_lane.py)

The stored/API form (``normalize_sources``) is ``["all"]`` or a subset of the three in a fixed order. ``[]``, ``None``
and "all three ticked" all normalise to ``["all"]``, so old sessions and old clients (which never sent a source)
read as "All" and nothing needs migrating.
"""
from __future__ import annotations

from typing import Iterable

ALL = "all"
SOURCE_IDS = ("gdelt", "satp", "trusted")
_VALID = frozenset(SOURCE_IDS) | {ALL}

# source_table value of each OpenSearch-backed family.
OS_SOURCE_TABLES = {"gdelt": "scraped_articles", "trusted": "scraped_articles_trusted"}
SATP_TABLE_PREFIX = "satp_"


def normalize_sources(values: Iterable[str] | None) -> list[str]:
    """``["all"]`` or a subset of SOURCE_IDS (fixed order, no duplicates). Raises ValueError on an unknown id."""
    picked = {str(v).strip().lower() for v in (values or []) if str(v).strip()}
    unknown = picked - _VALID
    if unknown:
        raise ValueError(f"unknown source(s): {', '.join(sorted(unknown))}")
    if not picked or ALL in picked or picked >= set(SOURCE_IDS):
        return [ALL]
    return [s for s in SOURCE_IDS if s in picked]


def effective_sources(values: Iterable[str] | None) -> frozenset[str]:
    """The families a normalised selection stands for (``["all"]`` -> all three)."""
    norm = normalize_sources(values)
    return frozenset(SOURCE_IDS) if norm == [ALL] else frozenset(norm)


def source_kind(source_table: str | None) -> str:
    """``gdelt`` | ``trusted`` | ``satp`` for a document's ``source_table`` (anything else is the GDELT lane)."""
    table = (source_table or "").strip()
    if table.startswith(SATP_TABLE_PREFIX):
        return "satp"
    if table == OS_SOURCE_TABLES["trusted"]:
        return "trusted"
    return "gdelt"


def os_source_tables(selected: frozenset[str]) -> list[str]:
    """The ``source_table`` values to restrict the OpenSearch lane to. Empty when no restriction is needed
    (both OpenSearch families selected, or SATP only -- in which case the lane is not run at all)."""
    tables = [OS_SOURCE_TABLES[s] for s in ("gdelt", "trusted") if s in selected]
    return tables if len(tables) == 1 else []


# GDELT/FIPS country code -> the ``country`` values SATP uses. SATP only covers South Asia; its India rows carry a
# region suffix ("India - Manipur"), so India matches by prefix.
SATP_COUNTRIES: dict[str, str] = {
    "AF": "Afghanistan", "BG": "Bangladesh", "BT": "Bhutan", "CE": "Sri Lanka",
    "IN": "India", "MV": "Maldives", "NP": "Nepal", "PK": "Pakistan",
}


def satp_country_patterns(codes: Iterable[str] | None) -> tuple[list[str], list[str]] | None:
    """(exact names, LIKE patterns) for SATP's ``country`` column given FIPS codes, or None for "no country focus".
    Codes SATP does not cover contribute nothing, so a non-South-Asian selection yields ([], []) = no SATP match."""
    wanted = [c.strip().upper() for c in (codes or []) if c and c.strip()]
    if not wanted:
        return None
    names = [SATP_COUNTRIES[c] for c in wanted if c in SATP_COUNTRIES]
    return sorted(set(names)), sorted({f"{n} - %" for n in names})
