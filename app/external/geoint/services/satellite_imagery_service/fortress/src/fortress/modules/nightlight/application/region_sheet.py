"""Night-light regions as an Excel sheet: export (or an empty template), and an import that is previewed first and saved only when confirmed (same flow as the satellite places sheet).

Columns: name, latitude, longitude, half_width_km, watched. A name that already exists updates that region's place; a new name adds one. Coordinates may be decimal or degrees-minutes-seconds."""
from __future__ import annotations

import io
import re
import secrets
import time
from typing import Any, Optional

from fortress.modules.nightlight.infrastructure import regions

COLUMNS = ("name", "latitude", "longitude", "half_width_km", "watched")
MAX_ROWS = 2000
KEEP_SECONDS = 1800
_pending: dict[str, dict[str, Any]] = {}


def parse_coordinate(value: Any, axis: str) -> float:
    """Decimal degrees, or degrees-minutes-seconds / degrees-decimal-minutes with an optional N/S/E/W."""
    text = str(value if value is not None else "").strip().replace("º", "°").replace("′", "'").replace("″", '"')
    if not text:
        raise ValueError(f"missing {axis}")
    limit = 90 if axis == "latitude" else 180
    try:
        v = float(text)
    except ValueError:
        m = re.fullmatch(r"([+-]?\d+(?:\.\d+)?)\s*(?:°|deg)\s*(?:(\d+(?:\.\d+)?)\s*(?:'|min)\s*)?(?:(\d+(?:\.\d+)?)\s*(?:\"|sec)\s*)?([NSEW])?", text, flags=re.I)
        if not m:
            raise ValueError(f"invalid {axis}")
        deg, mins, secs = float(m.group(1)), float(m.group(2) or 0), float(m.group(3) or 0)
        if mins >= 60 or secs >= 60:
            raise ValueError(f"invalid {axis}")
        v = abs(deg) + mins / 60 + secs / 3600
        if deg < 0 or (m.group(4) or "").upper() in ("S", "W"):
            v = -v
    if not -limit <= v <= limit:
        raise ValueError(f"{axis} must be between {-limit} and {limit}")
    return v


def _truthy(v: Any) -> bool:
    return str(v if v is not None else "").strip().lower() in {"1", "true", "yes", "y", "on"}


def workbook(rows: list[dict[str, Any]], template: bool) -> bytes:
    from openpyxl import Workbook
    from openpyxl.styles import Font, PatternFill

    wb = Workbook()
    ws = wb.active
    ws.title = "Regions"
    ws.append(list(COLUMNS) + ([] if template else ["region_id", "kind", "added_by", "added_on"]))
    for cell in ws[1]:
        cell.font = Font(bold=True)
        cell.fill = PatternFill("solid", fgColor="DDE6F7")
    if template:
        ws.append(["Example region (delete this row)", 28.6139, 77.209, 25, "no"])
    for r in rows:
        half = round(_half_width_km(r), 1)
        shape = "circle" if len((r["geometry"]["coordinates"][0] or [])) >= 12 else "box"
        if shape == "circle" and half < 1.0:
            shape = "point"
        ws.append([r["name"], r["lat"], r["lon"], half, "yes" if r["watched"] else "no", r["region_id"], r["kind"], (r.get("created_by") or "").replace("user:", ""), str(r.get("created_at") or "")[:19], shape])
    for col, width in zip("ABCDEFGHIJ", (34, 12, 12, 14, 10, 11, 10, 30, 20, 10)):
        ws.column_dimensions[col].width = width
    ws.freeze_panes = "A2"
    guide = wb.create_sheet("How to fill")
    for line in ("One region per row on the 'Regions' sheet. Keep the first row (the column names).",
                 "name: required. A name that already exists moves that region to the new point; a new name adds a region.",
                 "latitude, longitude: decimal degrees (28.6139, 77.209) or degrees-minutes-seconds (28°36'50\"N). Required.",
                 "half_width_km: how far the square reaches from the point, 1 to 500 km. Empty means 20.",
                 "watched: yes or no (default no). A watched region is judged every night and raises alerts.",
                 "The columns after 'watched' are for information; you can leave them out.",
                 "Upload the file under Regions > Import from Excel. You see what will be added before anything is saved."):
        guide.append([line])
    guide.column_dimensions["A"].width = 110
    out = io.BytesIO()
    wb.save(out)
    return out.getvalue()


def _half_width_km(r: dict[str, Any]) -> float:
    ring = r["geometry"]["coordinates"][0]
    xs = [p[0] for p in ring]
    import math
    return (max(xs) - min(xs)) / 2 * 111.32 * max(0.05, math.cos(math.radians(r["lat"])))


def _read(raw: bytes, filename: str) -> list[list[Any]]:
    if filename.lower().endswith(".csv"):
        import csv
        text = raw.decode("utf-8-sig", errors="replace")
        return [list(row) for row in csv.reader(io.StringIO(text))]
    from openpyxl import load_workbook
    wb = load_workbook(io.BytesIO(raw), read_only=True, data_only=True)
    ws = wb["Regions"] if "Regions" in wb.sheetnames else wb.worksheets[0]
    return [list(r) for r in ws.iter_rows(values_only=True)]


def preview(raw: bytes, filename: str, existing: list[dict[str, Any]]) -> dict[str, Any]:
    try:
        table = _read(raw, filename)
    except Exception as exc:  # noqa: BLE001 - a broken file is a sentence, not a crash
        raise regions.BadRegion("The file could not be read. Use the template (.xlsx) or a .csv with the same columns.") from exc
    if not table:
        raise regions.BadRegion("The file is empty.")
    head = [str(h or "").strip().lower().replace(" ", "_") for h in table[0]]
    missing = [c for c in ("name", "latitude", "longitude") if c not in head]
    if missing:
        raise regions.BadRegion(f"The first row must name the columns; missing: {', '.join(missing)}.")
    idx = {c: head.index(c) for c in (*COLUMNS, "shape") if c in head}
    by_name = {r["name"].strip().lower(): r for r in existing}
    seen: set[str] = set()
    rows: list[dict[str, Any]] = []
    counts = {"new": 0, "update": 0, "problem": 0}
    for n, line in enumerate(table[1:MAX_ROWS + 1], start=2):
        cell = lambda c: line[idx[c]] if c in idx and idx[c] < len(line) else None
        if all(v is None or str(v).strip() == "" for v in line):
            continue
        row: dict[str, Any] = {"row_number": n, "name": " ".join(str(cell("name") or "").split())}
        try:
            row["name"] = regions.clean_name(row["name"])
            if row["name"].lower().startswith("example region"):
                continue
            if row["name"].lower() in seen:
                raise ValueError("the name appears twice in the file")
            seen.add(row["name"].lower())
            lat, lon = parse_coordinate(cell("latitude"), "latitude"), parse_coordinate(cell("longitude"), "longitude")
            shape_raw = str(cell("shape") or "box").strip().lower()
            shape = shape_raw if shape_raw in regions.SHAPES else "box"
            default_r = regions.POINT_RADIUS_KM if shape == "point" else regions.RADIUS_KM
            half = float(cell("half_width_km")) if str(cell("half_width_km") or "").strip() else default_r
            regions.valid_centre(lat, lon, half)
            row.update(lat=lat, lon=lon, half_width_km=half, shape=shape, watched=_truthy(cell("watched")), status="update" if row["name"].lower() in by_name else "new")
            if row["status"] == "update":
                row["region_id"] = by_name[row["name"].lower()]["region_id"]
        except (ValueError, regions.BadRegion) as exc:
            row.update(status="problem", error=str(exc))
        counts[row["status"]] += 1
        rows.append(row)
    now = time.time()
    for k in [k for k, v in _pending.items() if now - v["at"] > KEEP_SECONDS]:
        _pending.pop(k, None)
    import_id = secrets.token_urlsafe(12)
    _pending[import_id] = {"at": now, "rows": [r for r in rows if r["status"] != "problem"]}
    return {"import_id": import_id, "filename": filename, "counts": counts, "rows": rows, "requires_commit": bool(_pending[import_id]["rows"])}


def commit(import_id: str, actor: Optional[str]) -> dict[str, Any]:
    job = _pending.pop(import_id, None)
    if not job:
        raise regions.BadRegion("This preview has expired. Choose the file again.")
    added = changed = skipped = 0
    skipped_rows: list[dict[str, Any]] = []
    for r in job["rows"]:
        try:
            shape = r.get("shape", "box")
            if r["status"] == "update":
                regions.update(r["region_id"], watched=r["watched"], centre=(r["lat"], r["lon"], r["half_width_km"]), shape=shape)
                changed += 1
            else:
                regions.add_box(r["name"], r["lat"], r["lon"], r["half_width_km"], actor, r["watched"], shape=shape)
                added += 1
        except regions.BadRegion as exc:
            skipped += 1
            skipped_rows.append({"row_number": r["row_number"], "name": r["name"], "error": str(exc)})
    return {"added": added, "changed": changed, "skipped": skipped, "skipped_rows": skipped_rows}
