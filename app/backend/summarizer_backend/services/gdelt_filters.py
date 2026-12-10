"""Filter option lists for the Daily Digest's Country / Thematic root code /
Thematic event code pickers.

Two independent, static-ish reference datasets, each cached in memory after
first use (neither changes at runtime):

* Countries -- FIPS 10-4 codes + display names, read once from ShaktiDB's
  shaktidb_news database (tmc.m_geo_metrics, grain='country'), the live table the
  S2 Grid's countries list reads. It holds the mode() dominant spelling per
  code, so there is no separate country-name lookup table to hand-maintain here.
  Eight small territories that have had no event since that pipeline's first
  build are added from ``_TERRITORIES_WITHOUT_EVENTS`` so the list stays complete.
* Root/event codes -- the CAMEO taxonomy, vendored as a static JSON file
  (data/gdelt_event_codes.json, copied from Gdelt/GDELT_Event_code_Filter/
  New_json_test_2.json) rather than queried live -- it is a fixed code
  table, not something that varies per query.
"""
from __future__ import annotations

import json
import os
import re
from pathlib import Path
from threading import Lock

import psycopg2
import psycopg2.extras

_DATA_DIR = Path(__file__).resolve().parent.parent.parent / "data"
_TAXONOMY_PATH = _DATA_DIR / "gdelt_event_codes.json"

_countries_cache: list[dict] | None = None
_taxonomy_cache: dict | None = None
_lock = Lock()


# FIPS code -> name of the territories the long-standing country list carries but tmc.m_geo_metrics does not
# (no event since the taxonomy pipeline's first build). Names are exactly the ones the old list used.
_TERRITORIES_WITHOUT_EVENTS = {
    "BQ": "Navassa Island",
    "FK": "Falkland Islands (Islas Malvinas)",
    "IO": "British Indian Ocean Territory",
    "JQ": "Johnston Atoll",
    "LQ": "Palmyra Atoll",
    "PF": "Paracel Islands",
    "TK": "Turks And Caicos Islands",
    "WQ": "Wake Island",
}


class FilterDataError(RuntimeError):
    """Raised when the ShaktiDB connection or taxonomy file is unusable."""


def _require_env(name: str) -> str:
    value = os.environ.get(name, "").strip()
    if not value:
        raise FilterDataError(f"{name} is not set in backend/.env")
    return value


def get_countries() -> list[dict]:
    """[{code, name}, ...] -- every country geo_dim carries, cached after
    the first call (this is reference data, not per-request state)."""
    global _countries_cache
    if _countries_cache is not None:
        return _countries_cache
    with _lock:
        if _countries_cache is not None:
            return _countries_cache
        dsn = {
            "host": _require_env("PRIMARY_POSTGRES_HOST"),
            "port": int(os.environ.get("PRIMARY_POSTGRES_PORT", "5432")),
            # shaktidb_news (NEWS_PG_DBNAME), not PRIMARY_POSTGRES_DB, which is the retired-schema gdelt database.
            "dbname": (os.environ.get("NEWS_PG_DBNAME") or "shaktidb_news").strip(),
            "user": _require_env("PRIMARY_POSTGRES_USER"),
            "password": _require_env("PRIMARY_POSTGRES_PASSWORD"),
        }
        try:
            with psycopg2.connect(**dsn) as conn:
                conn.set_session(readonly=True)
                with conn.cursor(cursor_factory=psycopg2.extras.RealDictCursor) as cur:
                    cur.execute(
                        # coalesce(name, geo_key): a handful of rows have no resolved name -- fall back to the
                        # code itself rather than a null the response schema would reject.
                        "SELECT geo_key AS code, coalesce(name, geo_key) AS name "
                        "  FROM tmc.m_geo_metrics "
                        " WHERE grain = 'country' AND geo_key <> '' "
                    )
                    rows = [dict(row) for row in cur.fetchall()]
        except psycopg2.Error as exc:
            raise FilterDataError(f"ShaktiDB shaktidb_news query failed: {exc}") from exc
        have = {r["code"] for r in rows}
        rows += [{"code": c, "name": n} for c, n in _TERRITORIES_WITHOUT_EVENTS.items() if c not in have]
        rows.sort(key=lambda r: r["name"] or r["code"])
        _countries_cache = rows
        return _countries_cache


def get_taxonomy() -> dict:
    """{"roots": [{code, label}], "events": [{code, root_code, label}]} from
    the vendored CAMEO taxonomy JSON, cached after the first read."""
    global _taxonomy_cache
    if _taxonomy_cache is not None:
        return _taxonomy_cache
    with _lock:
        if _taxonomy_cache is not None:
            return _taxonomy_cache
        if not _TAXONOMY_PATH.exists():
            raise FilterDataError(f"taxonomy file missing: {_TAXONOMY_PATH}")
        raw = json.loads(_TAXONOMY_PATH.read_text(encoding="utf-8"))
        roots = []
        events = []
        for entry in raw.get("gdelt_cameo_event_codes", []):
            root_code = entry["root_code"]
            roots.append({"code": root_code, "label": entry["action"]})
            for event in entry.get("event_codes", []):
                events.append({
                    "code": event["code"],
                    "root_code": root_code,
                    "label": event["description"],
                })
        _taxonomy_cache = {"roots": roots, "events": events}
        return _taxonomy_cache


_COUNTRY_PAREN_RE = re.compile(r"\s*\([^)]*\)")


def _clean_country_name(name: str) -> str:
    """"Serbia (general)," -> "Serbia": the country names occasionally carry a parenthetical or a
    stray trailing comma, which would otherwise end up inside every search query."""
    return _COUNTRY_PAREN_RE.sub("", name or "").strip(" ,").strip()


def get_country_options() -> list[dict]:
    """[{code, name}] for the country selectors -- get_countries() with junk rows dropped (a name
    that is empty, punctuation-only or just the code) and names cleaned for use in searches."""
    options = []
    for row in get_countries():
        name = _clean_country_name(row["name"])
        if len(name) < 3 or name.upper() == row["code"].upper() or not re.search(r"[A-Za-z]", name):
            continue
        options.append({"code": row["code"], "name": name})
    return options


def country_names(codes) -> list[str]:
    """Search names for the given country codes, in the given order; unknown codes are skipped."""
    if not codes:
        return []
    by_code = {c["code"]: c["name"] for c in get_country_options()}
    return [by_code[c] for c in codes or [] if c in by_code]


def unknown_country_codes(codes) -> list[str]:
    if not codes:
        return []
    known = {c["code"] for c in get_country_options()}
    return [c for c in codes or [] if c not in known]
