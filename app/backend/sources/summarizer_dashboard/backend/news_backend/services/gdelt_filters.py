"""Filter option lists for the Daily Digest's Country / Thematic root code /
Thematic event code pickers.

Two independent, static-ish reference datasets, each cached in memory after
first use (neither changes at runtime):

* Countries -- FIPS 10-4 codes + display names, read once from ShaktiDB's
  gdelt database (filtered_ecv2_prod_metrics.geo_dim, grain='country').
  Same table S2_Grid's api_countries() reads, for the same reason: it
  already holds the mode() dominant spelling per code, so there is no
  separate country-name lookup table to hand-maintain here.
* Root/event codes -- the CAMEO taxonomy, vendored as a static JSON file
  (data/gdelt_event_codes.json, copied from Gdelt/GDELT_Event_code_Filter/
  New_json_test_2.json) rather than queried live -- it is a fixed code
  table, not something that varies per query.
"""
from __future__ import annotations

import json
import os
from pathlib import Path
from threading import Lock

import psycopg2
import psycopg2.extras

_DATA_DIR = Path(__file__).resolve().parent.parent.parent / "data"
_TAXONOMY_PATH = _DATA_DIR / "gdelt_event_codes.json"

_countries_cache: list[dict] | None = None
_taxonomy_cache: dict | None = None
_lock = Lock()


class FilterDataError(RuntimeError):
    """Raised when the ShaktiDB gdelt connection or taxonomy file is unusable."""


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
            "dbname": _require_env("PRIMARY_POSTGRES_DB"),
            "user": _require_env("PRIMARY_POSTGRES_USER"),
            "password": _require_env("PRIMARY_POSTGRES_PASSWORD"),
        }
        try:
            with psycopg2.connect(**dsn) as conn:
                with conn.cursor(cursor_factory=psycopg2.extras.RealDictCursor) as cur:
                    cur.execute(
                        # coalesce(name, geo_key): a handful of geo_dim rows have no
                        # resolved name (same reason S2_Grid's api_countries() does
                        # coalesce(gd.name, b.countrycode)) -- fall back to the code
                        # itself rather than a null the response schema would reject.
                        "SELECT geo_key AS code, coalesce(name, geo_key) AS name "
                        "  FROM filtered_ecv2_prod_metrics.geo_dim "
                        " WHERE grain = 'country' AND geo_key <> '' "
                        " ORDER BY coalesce(name, geo_key)"
                    )
                    rows = [dict(row) for row in cur.fetchall()]
        except psycopg2.Error as exc:
            raise FilterDataError(f"ShaktiDB gdelt query failed: {exc}") from exc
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
