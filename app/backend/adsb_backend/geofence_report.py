"""Excel report of one geofence (user area): every observation of aircraft inside it during the time it was effective, a per-aircraft
summary, and the anomalies those aircraft raised in the same periods.

Pure logic. The caller supplies the area, the active periods (already cut at "now"), the history rows that fall inside the geofence,
the registry rows and the anomaly rows. Timestamps stay ISO 8601 UTC (platform rule for exports).
"""
import io
from datetime import datetime, timezone

try:
    from .area_export import _scalar, _safe_cell, LEAD, REGISTRY_COLS
except ImportError:
    from area_export import _scalar, _safe_cell, LEAD, REGISTRY_COLS

MAX_OBSERVATIONS = 150_000
ANOMALY_COLS = ["detected_at", "hex", "callsign", "registration", "anomaly_type", "rule_code", "rule_name", "severity_level", "description",
                "detected_lat", "detected_lon", "altitude_ft", "inside_geofence", "audience", "source_api"]


def _iso(t):
    return t.astimezone(timezone.utc).isoformat() if isinstance(t, datetime) else t


def period_of(periods, ts):
    """The index of the active period a timestamp (datetime) falls in, or None."""
    for i, (a, b) in enumerate(periods):
        if a <= ts < b:
            return i
    return None


def observation_table(rows, periods):
    """-> (columns, rows): the history row as stored, plus period (1-based) and the period's start."""
    out, keys = [], set()
    for r in rows:
        row = {k: _scalar(v) for k, v in dict(r).items()}
        ts = r.get("timestamp")
        i = period_of(periods, ts) if isinstance(ts, datetime) else None
        row["period"] = None if i is None else i + 1
        row["period_start"] = None if i is None else _iso(periods[i][0])
        keys |= row.keys()
        out.append(row)
    cols = ([c for c in LEAD if c in keys] + sorted(k for k in keys if k not in LEAD and k not in ("period", "period_start", "id"))
            + [c for c in ("period", "period_start") if c in keys])
    return cols, out


def aircraft_summary(obs_rows, registry):
    """One row per aircraft: when it was first and last inside, how many observations, altitude and speed range, plus registry columns."""
    reg = {str(k).upper(): v for k, v in (registry or {}).items()}
    by = {}
    for r in obs_rows:
        by.setdefault(str(r.get("hex") or "").upper(), []).append(r)
    rows = []
    for hx, items in sorted(by.items()):
        ts = sorted(x.get("timestamp") for x in items if x.get("timestamp"))
        alts = [x["alt_baro"] for x in items if isinstance(x.get("alt_baro"), (int, float))]
        spd = [x["ground_speed"] for x in items if isinstance(x.get("ground_speed"), (int, float))]
        first = items[0]
        row = {"hex": hx, "callsign": next((x.get("callsign") for x in items if x.get("callsign")), None),
               "registration": next((x.get("registration") for x in items if x.get("registration")), None),
               "aircraft_category": first.get("aircraft_category"), "aircraft_subcategory": first.get("aircraft_subcategory"),
               "icao_type_code": next((x.get("icao_type_code") for x in items if x.get("icao_type_code")), None),
               "aircraft_model": next((x.get("aircraft_model") for x in items if x.get("aircraft_model")), None),
               "reg_country": next((x.get("reg_country") for x in items if x.get("reg_country")), None),
               "first_seen_inside": ts[0] if ts else None, "last_seen_inside": ts[-1] if ts else None, "observations": len(items),
               "min_alt_ft": min(alts) if alts else None, "max_alt_ft": max(alts) if alts else None, "max_speed_kts": max(spd) if spd else None}
        r2 = reg.get(hx) or {}
        for c in REGISTRY_COLS:
            row[f"registry_{c}"] = r2.get(c)
        rows.append({k: _scalar(v) for k, v in row.items()})
    cols = list(rows[0].keys()) if rows else []
    return cols, rows


def build_xlsx(summary, periods_info, ac_cols, ac_rows, obs_cols, obs_rows, anomalies):
    """Streaming workbook: Summary, Active periods, Aircraft, Observations, Anomalies."""
    from openpyxl import Workbook
    from openpyxl.cell import WriteOnlyCell
    from openpyxl.styles import Font, PatternFill
    from openpyxl.utils import get_column_letter
    wb = Workbook(write_only=True)
    head_font, head_fill, bold = Font(bold=True, color="FFFFFF"), PatternFill("solid", fgColor="1F4E8C"), Font(bold=True)

    def header(ws, names):
        row = []
        for n in names:
            c = WriteOnlyCell(ws, value=n)
            c.font, c.fill = head_font, head_fill
            row.append(c)
        ws.append(row)

    def table(title, names, data, freeze="B2"):
        ws = wb.create_sheet(title)
        for i, c in enumerate(names, start=1):
            width = max([len(str(c))] + [len(str(r.get(c))) for r in data[:200] if r.get(c) is not None])
            ws.column_dimensions[get_column_letter(i)].width = min(max(width + 2, 8), 50)
        if names:
            ws.freeze_panes = freeze
            if data:
                ws.auto_filter.ref = f"A1:{get_column_letter(len(names))}{len(data) + 1}"
        header(ws, names)
        for r in data:
            ws.append([_safe_cell(r.get(c)) for c in names])

    ws = wb.create_sheet("Summary")
    ws.column_dimensions["A"].width = 32
    ws.column_dimensions["B"].width = 90
    for k, v in summary:
        a = WriteOnlyCell(ws, value=k)
        a.font = bold
        ws.append([a, _safe_cell(_scalar(v))])
    pcols = ["period", "from_utc", "to_utc", "effective", "observations", "aircraft"]
    table("Active periods", pcols, periods_info, "A2")
    table("Aircraft", ac_cols, ac_rows, "C2")
    table("Observations", obs_cols, obs_rows, "C2")
    table("Anomalies", ANOMALY_COLS, anomalies, "C2")
    out = io.BytesIO()
    wb.save(out)
    return out.getvalue()
