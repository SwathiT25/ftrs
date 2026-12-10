"""Reads and writes of the registered nights (table `nightlight_nights`, DDL in db.py). Plain SQL, no business rules; the same columns and the same row shape as the Fotress repository."""
from __future__ import annotations

from datetime import date, datetime, timezone
from typing import Any, Iterable, Optional

from .db import nl_read, nl_write

NIGHT_COLS = "night_date, satellite, version, tif_path, granules, valid_cells, mean_radiance, west, south, east, north, display_png, cloud_png, quality_png, qa_path, registered_at"


def _now() -> datetime:
    return datetime.now(timezone.utc).replace(tzinfo=None, microsecond=0)


def _iso(v: Any) -> Any:
    return v.isoformat() if isinstance(v, (date, datetime)) else v


def _night_row(r: tuple) -> dict[str, Any]:
    return {"date": _iso(r[0]), "satellite": r[1], "version": r[2], "tif": r[3], "granules": r[4], "valid_cells": r[5], "mean_radiance": r[6],
            "bounds": None if r[7] is None else {"west": r[7], "south": r[8], "east": r[9], "north": r[10]},
            "display_png": r[11], "cloud_png": r[12], "quality_png": r[13], "qa": r[14], "registered_at": _iso(r[15])}


def known_versions() -> dict[str, dict[str, str]]:
    """{date: {satellite: version}}: what is registered, so a re-scan registers only what changed."""
    rows = nl_read(lambda c: c.execute("SELECT night_date, satellite, version FROM nightlight_nights").fetchall())
    out: dict[str, dict[str, str]] = {}
    for d, sat, ver in rows:
        out.setdefault(_iso(d), {})[sat] = ver
    return out


def upsert_night(day: date, version: str, products: Iterable[dict[str, Any]], bounds: Optional[dict[str, tuple[float, float, float, float]]] = None,
                 display_png: Optional[str] = None, cloud_png: Optional[str] = None, quality_png: Optional[str] = None) -> list[str]:
    """Store every satellite product of a night (replacing an older version of the same night and satellite). Each product: {satellite, tif, granules, valid_cells, mean_radiance, qa}."""
    products = list(products)
    bounds = bounds or {}

    def write(c: Any) -> list[str]:
        written = []
        for p in products:
            b = bounds.get(p["satellite"])
            c.execute("DELETE FROM nightlight_nights WHERE night_date = ? AND satellite = ?", [day, p["satellite"]])
            c.execute(f"INSERT INTO nightlight_nights ({NIGHT_COLS}) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                      [day, p["satellite"], version, p["tif"], int(p.get("granules") or 0), int(p.get("valid_cells") or 0), float(p.get("mean_radiance") or 0.0),
                       *(b if b else (None,) * 4), display_png, cloud_png, quality_png, p.get("qa"), _now()])
            written.append(p["satellite"])
        return written
    return nl_write(write)


def list_nights(since: Optional[date] = None, until: Optional[date] = None) -> list[dict[str, Any]]:
    q, args = f"SELECT {NIGHT_COLS} FROM nightlight_nights WHERE 1=1", []
    if since:
        q += " AND night_date >= ?"
        args.append(since)
    if until:
        q += " AND night_date <= ?"
        args.append(until)
    return [_night_row(r) for r in nl_read(lambda c: c.execute(q + " ORDER BY night_date DESC, satellite", args).fetchall())]


def get_night(day: date, satellite: Optional[str] = None) -> list[dict[str, Any]]:
    q, args = f"SELECT {NIGHT_COLS} FROM nightlight_nights WHERE night_date = ?", [day]
    if satellite:
        q += " AND satellite = ?"
        args.append(satellite)
    return [_night_row(r) for r in nl_read(lambda c: c.execute(q + " ORDER BY satellite", args).fetchall())]


def best_product(rows: list[dict[str, Any]]) -> Optional[dict[str, Any]]:
    """The satellite whose file represents the night: the one that saw more cells; a tie goes to NOAA-21 (the Fotress rule)."""
    return max(rows, key=lambda r: (r["valid_cells"], r["satellite"] == "noaa21"), default=None)
