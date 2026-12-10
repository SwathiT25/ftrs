"""Daily values table serialization (CSV and multi-sheet Excel) for monitored regions and drawn/point AOIs."""
from __future__ import annotations

import csv
import io
from datetime import datetime, timezone
from typing import Any, Optional

CSV_MEDIA = "text/csv; charset=utf-8"
XLSX_MEDIA = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"

DAILY_COLS = (
    "region_id",
    "region",
    "date",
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
    "nights",
    "latest_date",
    "latest_mean_nw",
    "latest_observed_percent",
)


def _stamp() -> str:
    return datetime.now(timezone.utc).strftime("%Y%m%d_%H%M%S")


def shape_label(geometry: dict[str, Any]) -> str:
    """Classify Polygon coordinates as square box, circle, or custom drawn shape."""
    pts = (geometry.get("coordinates") or [[]])[0]
    if len(pts) == 5 and len({round(p[0], 6) for p in pts}) == 2 and len({round(p[1], 6) for p in pts}) == 2:
        return "box"
    return "circle" if len(pts) >= 24 else "drawn"


def _row_values(p: dict[str, Any], region_id: Any, region_name: str) -> list[Any]:
    return [
        region_id if region_id is not None else "",
        region_name,
        p.get("date", ""),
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


def summarize_regions(region_rows: list[dict[str, Any]], stats_by_region: dict[int, list[dict[str, Any]]]) -> list[list[Any]]:
    """Build per-region summary rows matching `SUMMARY_COLS` for Excel workbooks."""
    out: list[list[Any]] = []
    for r in region_rows:
        rid = int(r["region_id"])
        pts = sorted(stats_by_region.get(rid, []), key=lambda x: str(x.get("date") or ""))
        last = pts[-1] if pts else None
        out.append([
            rid,
            r.get("name", ""),
            r.get("kind", ""),
            shape_label(r.get("geometry") or {}),
            r.get("lat"),
            r.get("lon"),
            bool(r.get("watched")),
            len(pts),
            last.get("date", "") if last else "",
            last.get("mean") if last and last.get("mean") is not None else "",
            last.get("observed_percent") if last else "",
        ])
    return out


def to_csv(rows: list[list[Any]]) -> bytes:
    buf = io.StringIO()
    w = csv.writer(buf)
    w.writerow(DAILY_COLS)
    w.writerows(rows)
    return buf.getvalue().encode("utf-8")


def _style_header(ws: Any, widths: tuple[int, ...]) -> None:
    from openpyxl.styles import Font, PatternFill

    for cell in ws[1]:
        cell.font = Font(bold=True)
        cell.fill = PatternFill("solid", fgColor="DDE6F7")
    for idx, width in enumerate(widths, start=1):
        ws.column_dimensions[ws.cell(row=1, column=idx).column_letter].width = width
    ws.freeze_panes = "A2"


def to_xlsx(rows: list[list[Any]], title: str, summary_rows: Optional[list[list[Any]]] = None) -> bytes:
    from openpyxl import Workbook

    wb = Workbook()
    ws = wb.active
    ws.title = "Daily Values"
    ws.append(list(DAILY_COLS))
    for r in rows:
        ws.append(r)
    _style_header(ws, (10, 26, 12, 11, 10, 14, 12, 15, 11, 11, 10, 10, 12, 10, 13, 10, 14))

    meta = wb.create_sheet("Summary")
    if summary_rows is not None:
        meta.append(list(SUMMARY_COLS))
        for sr in summary_rows:
            meta.append(sr)
        _style_header(meta, (10, 26, 10, 10, 11, 11, 10, 10, 12, 16, 20))
    else:
        meta.append(["Report", title])
        meta.append(["Generated (UTC)", datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S")])
        meta.append(["Rows", len(rows)])
        meta.append(["Units", "nW/cm^2/sr"])
        meta.column_dimensions["A"].width = 20
        meta.column_dimensions["B"].width = 48

    out = io.BytesIO()
    wb.save(out)
    return out.getvalue()


def serialize_daily_values(
    items: list[tuple[Optional[int], str, dict[str, Any]]],
    *,
    fmt: str = "csv",
    summary_rows: Optional[list[list[Any]]] = None,
    prefix: str = "nightlight-daily",
) -> tuple[bytes, str, str]:
    """Serialize `(region_id, region_name, point_dict)` tuples to CSV or multi-sheet XLSX."""
    rows = [_row_values(p, rid, name) for rid, name, p in items]
    ext = "xlsx" if fmt == "xlsx" else "csv"
    payload = to_xlsx(rows, f"Night-light daily values ({prefix})", summary_rows) if ext == "xlsx" else to_csv(rows)
    media = XLSX_MEDIA if ext == "xlsx" else CSV_MEDIA
    return payload, media, f"{prefix}_{_stamp()}.{ext}"
