"""Daily values table serialization (CSV and multi-sheet Excel) for monitored regions and drawn/point AOIs."""
from __future__ import annotations

import csv
import io
import math
from datetime import datetime, timezone
from typing import Any, Optional, Sequence

CSV_MEDIA = "text/csv; charset=utf-8"
XLSX_MEDIA = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"

DAILY_COLS = (
    "date",
    "region_id",
    "region",
    "satellite",
    "state",
    "observed_cells",
    "total_cells",
    "observed_percent",
    "mean_nw",
    "median_nw",
    "p90_nw",
    "max_nw",
    "sum_nw",
    "low_cells",
    "average_cells",
    "high_cells",
    "change_percent",
)

SUMMARY_COLS = (
    "region_id",
    "region",
    "kind",
    "shape",
    "lat",
    "lon",
    "watched",
    "nights_measured",
    "mean_avg_nw",
    "peak_max_nw",
)


def _stamp() -> str:
    return datetime.now(timezone.utc).strftime("%Y%m%d_%H%M%S")


def shape_label(geometry: dict[str, Any]) -> str:
    ring = (geometry.get("coordinates") or [[]])[0]
    if len(ring) >= 12:
        xs = [p[0] for p in ring]
        ys = [p[1] for p in ring]
        clat = sum(ys) / len(ys)
        r_km = (max(xs) - min(xs)) / 2 * 111.32 * max(0.05, math.cos(math.radians(clat)))
        return "point" if r_km < 0.8 else f"circle ({r_km:.1f} km)"
    if len(ring) == 5 and len({round(p[0], 6) for p in ring}) == 2 and len({round(p[1], 6) for p in ring}) == 2:
        return "box"
    return "polygon"


def _row_values(region_id: Any, region_name: str, p: dict[str, Any]) -> list[Any]:
    return [
        p.get("date", ""),
        region_id if region_id is not None else "",
        region_name,
        p.get("satellite", ""),
        p.get("state", "accepted" if (p.get("observed_cells") or 0) > 0 else "no_light"),
        p.get("observed_cells", 0),
        p.get("total_cells", 0),
        p.get("observed_percent", 0.0),
        p.get("mean") if p.get("mean") is not None else "",
        p.get("median") if p.get("median") is not None else "",
        p.get("p90") if p.get("p90") is not None else "",
        p.get("max") if p.get("max") is not None else "",
        p.get("sum") if p.get("sum") is not None else "",
        p.get("low", 0),
        p.get("average", 0),
        p.get("high", 0),
        p.get("change_percent") if p.get("change_percent") is not None else "",
    ]


def summarize_regions(region_rows: Sequence[dict[str, Any]], stats_by_region: dict[int, list[dict[str, Any]]]) -> list[list[Any]]:
    out: list[list[Any]] = []
    for r in region_rows:
        rid = int(r["region_id"])
        pts = stats_by_region.get(rid, [])
        means = [float(p["mean"]) for p in pts if p.get("mean") is not None]
        maxs = [float(p["max"]) for p in pts if p.get("max") is not None]
        out.append([
            rid,
            r["name"],
            r["kind"],
            shape_label(r["geometry"]),
            r["lat"],
            r["lon"],
            "yes" if r.get("watched") else "no",
            len(pts),
            round(sum(means) / len(means), 3) if means else "",
            round(max(maxs), 3) if maxs else "",
        ])
    return out


def serialize_daily_values(
    items: Sequence[tuple[Any, str, dict[str, Any]]],
    *,
    fmt: str = "csv",
    summary_rows: Optional[list[list[Any]]] = None,
    prefix: str = "nightlight-daily",
) -> tuple[bytes, str, str]:
    """Serialize `(region_id, region_name, point)` items to UTF-8 CSV or styled multi-sheet Excel."""
    rows = [_row_values(rid, rname, p) for rid, rname, p in items]
    stamp = _stamp()
    if fmt == "xlsx":
        from openpyxl import Workbook
        from openpyxl.styles import Font, PatternFill

        wb = Workbook()
        ws = wb.active
        ws.title = "Daily values"
        ws.append(list(DAILY_COLS))
        for cell in ws[1]:
            cell.font = Font(bold=True)
            cell.fill = PatternFill("solid", fgColor="DDE6F7")
        for r in rows:
            ws.append(r)
        widths = (12, 10, 26, 11, 10, 14, 12, 15, 11, 11, 10, 10, 12, 10, 13, 10, 14)
        for idx, width in enumerate(widths, start=1):
            ws.column_dimensions[ws.cell(row=1, column=idx).column_letter].width = width
        ws.freeze_panes = "A2"

        if summary_rows is not None:
            sm = wb.create_sheet("Region summary")
            sm.append(list(SUMMARY_COLS))
            for cell in sm[1]:
                cell.font = Font(bold=True)
                cell.fill = PatternFill("solid", fgColor="DDE6F7")
            for sr in summary_rows:
                sm.append(sr)
            for idx, width in enumerate((10, 28, 10, 16, 12, 12, 10, 15, 14, 14), start=1):
                sm.column_dimensions[sm.cell(row=1, column=idx).column_letter].width = width
            sm.freeze_panes = "A2"

        out = io.BytesIO()
        wb.save(out)
        return out.getvalue(), XLSX_MEDIA, f"{prefix}_{stamp}.xlsx"

    buf = io.StringIO()
    w = csv.writer(buf)
    w.writerow(DAILY_COLS)
    w.writerows(rows)
    return buf.getvalue().encode("utf-8"), CSV_MEDIA, f"{prefix}_{stamp}.csv"
