"""One picture, one date.

A live mosaic is saved as ``.../mosaic_<YYYY-MM-DD>_zoom15.png``; the date in the file name is the date people see on the NAS. A scan could
also register the same file under the satellite scene's own (earlier) date, which made a day appear in the catalogue that has no picture at
all, and made the assistant "compare" a picture with itself. These helpers keep only the row whose date matches the file name.
"""
from __future__ import annotations

import re
from datetime import date
from typing import Any, Optional

_FILE_DATE = re.compile(r"mosaic_(\d{4})-(\d{2})-(\d{2})")


def file_date(path: Any) -> Optional[date]:
    """The date embedded in a mosaic file name, or ``None`` when it has none."""
    m = _FILE_DATE.search(str(path or ""))
    if not m:
        return None
    try:
        return date(int(m.group(1)), int(m.group(2)), int(m.group(3)))
    except ValueError:
        return None


def phantom_row_sql(alias: str = "m", table: str = "mosaics") -> str:
    """SQL predicate that is TRUE for a row that is only an alias: its own file name carries a different date and another row of the same
    location already holds this file under that date."""
    return (
        f"(regexp_matches({alias}.mosaic_path, 'mosaic_[0-9]{{4}}-[0-9]{{2}}-[0-9]{{2}}') "
        f"AND TRY_CAST(regexp_extract({alias}.mosaic_path, 'mosaic_([0-9]{{4}}-[0-9]{{2}}-[0-9]{{2}})', 1) AS DATE) <> {alias}.acquisition_date "
        f"AND EXISTS (SELECT 1 FROM {table} o WHERE o.location_id = {alias}.location_id AND o.mosaic_path = {alias}.mosaic_path "
        f"AND o.acquisition_date = TRY_CAST(regexp_extract({alias}.mosaic_path, 'mosaic_([0-9]{{4}}-[0-9]{{2}}-[0-9]{{2}})', 1) AS DATE)))"
    )


def drop_phantom_rows(rows: "list[dict[str, Any]]") -> "list[dict[str, Any]]":
    """The same rule in Python, for catalogue rows already in memory (dicts with location_id, mosaic_path, acquisition_date)."""
    canonical = {(r.get("location_id"), r.get("mosaic_path")) for r in rows
                 if file_date(r.get("mosaic_path")) is not None and str(file_date(r.get("mosaic_path"))) == str(r.get("acquisition_date"))}
    out = []
    for r in rows:
        fd = file_date(r.get("mosaic_path"))
        if fd is not None and str(fd) != str(r.get("acquisition_date")) and (r.get("location_id"), r.get("mosaic_path")) in canonical:
            continue
        out.append(r)
    return out
