"""ZIP export of an AREA-tool polygon: the polygon (GeoJSON), one Excel workbook, and the aircraft as GeoJSON points.

The workbook has the current position of every listed aircraft with all its metadata (sheet 1), every observation of those aircraft
on that UTC day (sheet 2, each marked inside / outside the polygon), a polygon summary and the vertices.

Pure logic: the caller supplies the polygon, the aircraft rows exactly as the map holds them (the observation shown at that moment),
the registry rows to enrich them with, and the day's observation rows. Excel keeps ISO timestamps (platform rule for exports).
"""
import io
import json
import math
import re
import zipfile
from datetime import datetime, timezone

MAX_FLIGHTS = 5000
MAX_OBSERVATIONS = 150_000          # rows of the day's observations sheet; beyond this the sheet is cut and the summary says so
SHEET_CURRENT, SHEET_OBS = "Current position", "Observations today"
KM_PER_NM = 1.852
# shown first, in this order; everything else the row carries follows alphabetically, then the registry columns
LEAD = ["hex", "callsign", "registration", "aircraft_category", "aircraft_subcategory", "category", "aircraft_type", "icao_type_code", "aircraft_model",
        "manufacturer", "reg_country", "registered_owner", "operator_code", "lat", "lon", "alt_baro", "alt_geom", "ground_speed", "heading", "vertical_rate",
        "squawk", "emergency", "origin_airport_icao", "origin_airport_name", "destination_airport_icao", "destination_airport_name", "flight_number",
        "timestamp", "updated_at", "last_seen_source"]
REGISTRY_COLS = ["registration", "manufacturer", "model", "typecode", "serial_number", "owner", "operator", "icao_aircraft_type", "category", "year_built",
                 "registered_until", "status", "source", "country", "is_vip", "is_user_verified", "verified_by", "verified_at", "verification_notes",
                 "category_source", "category_updated_at", "last_seen_date"]


def safe_name(name, default="polygon"):
    s = re.sub(r"[^\w.-]+", "_", str(name or "").strip()).strip("._")
    return (s or default)[:60]


def _signed_area(ring):
    return sum(a[0] * b[1] - b[0] * a[1] for a, b in zip(ring, ring[1:] + ring[:1])) / 2


def polygon_feature(name, points, area_km2, perimeter_km, created, counts=None):
    ring = [[float(lon), float(lat)] for lat, lon in points]
    if _signed_area(ring) < 0:
        ring.reverse()
    ring.append(ring[0])
    props = {"name": name, "area_km2": round(float(area_km2 or 0), 2), "area_nm2": round(float(area_km2 or 0) / (KM_PER_NM ** 2), 2),
             "perimeter_km": round(float(perimeter_km or 0), 2), "vertices": len(points), "created_at": created}
    if counts is not None:
        props["aircraft_inside"] = counts
    return {"type": "Feature", "properties": props, "geometry": {"type": "Polygon", "coordinates": [ring]}}


def _scalar(v):
    if v is None:
        return None
    if isinstance(v, bool) or isinstance(v, (int, str)):
        return v
    if isinstance(v, float):
        return None if math.isnan(v) or math.isinf(v) else v
    if isinstance(v, (dict, list, tuple)):
        return json.dumps(v, ensure_ascii=False, default=str)
    if isinstance(v, datetime):
        return v.astimezone(timezone.utc).isoformat() if v.tzinfo else v.isoformat()
    return str(v)


def _safe_cell(v):
    """Stop a text cell from being read as a formula by Excel: = and @ always, + or - when followed by something that is not a number."""
    if isinstance(v, str) and v:
        if v[0] in "=@" or (v[0] in "+-" and len(v) > 1 and v[1] not in "0123456789.-+ "):
            return "'" + v
    return v


def flatten(flights, registry, polygon_name):
    """-> (columns, rows). One row per aircraft (first sighting of a hex wins), raw row fields + registry_* + export fields."""
    reg = {str(k).upper(): v for k, v in (registry or {}).items()}
    rows, seen = [], set()
    for f in flights[:MAX_FLIGHTS]:
        if not isinstance(f, dict):
            continue
        hx = str(f.get("hex") or "").strip().upper()
        if hx and hx in seen:
            continue
        seen.add(hx)
        row = {k: _scalar(v) for k, v in f.items()}
        r = reg.get(hx) or {}
        for c in REGISTRY_COLS:
            row[f"registry_{c}"] = _scalar(r.get(c))
        row["export_polygon"] = polygon_name
        row["export_observed_at"] = row.get("timestamp") or row.get("updated_at")
        rows.append(row)
    keys = set().union(*[r.keys() for r in rows]) if rows else set()
    reg_cols = [f"registry_{c}" for c in REGISTRY_COLS]
    tail = ["export_polygon", "export_observed_at"]
    middle = sorted(k for k in keys if k not in LEAD and k not in reg_cols and k not in tail)
    cols = [c for c in LEAD if c in keys] + middle + [c for c in reg_cols if c in keys] + [c for c in tail if c in keys]
    return cols, rows


def point_in_polygon(lat, lon, points):
    """Ray casting over [[lat, lon], ...] (the polygon is small; observations can be many)."""
    inside = False
    j = len(points) - 1
    for i in range(len(points)):
        yi, xi = points[i]
        yj, xj = points[j]
        if (yi > lat) != (yj > lat) and lon < (xj - xi) * (lat - yi) / (yj - yi) + xi:
            inside = not inside
        j = i
    return inside


def observation_table(obs, points):
    """-> (columns, rows) for the day's observations: the history row as stored + inside_polygon."""
    rows, keys = [], set()
    for o in obs:
        row = {k: _scalar(v) for k, v in dict(o).items()}
        try:
            row["inside_polygon"] = point_in_polygon(float(row.get("lat")), float(row.get("lon")), points)
        except (TypeError, ValueError):
            row["inside_polygon"] = None
        keys |= row.keys()
        rows.append(row)
    cols = [c for c in LEAD if c in keys] + sorted(k for k in keys if k not in LEAD and k not in ("inside_polygon",)) + (["inside_polygon"] if "inside_polygon" in keys else [])
    return cols, rows


def to_xlsx(cols, rows, summary, points, obs_cols=(), obs_rows=(), obs_note=""):
    """Streaming (write-only) workbook: the observations sheet can hold >100k rows."""
    from openpyxl import Workbook
    from openpyxl.cell import WriteOnlyCell
    from openpyxl.styles import Font, PatternFill
    from openpyxl.utils import get_column_letter
    wb = Workbook(write_only=True)
    head_font, head_fill, bold = Font(bold=True, color="FFFFFF"), PatternFill("solid", fgColor="1F4E8C"), Font(bold=True)

    def header(ws, names):
        out = []
        for n in names:
            c = WriteOnlyCell(ws, value=n)
            c.font, c.fill = head_font, head_fill
            out.append(c)
        ws.append(out)

    def table(title, names, data, freeze):
        ws = wb.create_sheet(title)
        for i, c in enumerate(names, start=1):
            width = max([len(str(c))] + [len(str(r.get(c))) for r in data[:200] if r.get(c) is not None])
            ws.column_dimensions[get_column_letter(i)].width = min(max(width + 2, 8), 45)
        ws.freeze_panes = freeze
        if data:
            ws.auto_filter.ref = f"A1:{get_column_letter(len(names))}{len(data) + 1}"
        header(ws, names)
        for r in data:
            ws.append([_safe_cell(r.get(c)) for c in names])

    table(SHEET_CURRENT, cols, rows, "C2")
    table(SHEET_OBS, list(obs_cols), obs_rows if isinstance(obs_rows, list) else list(obs_rows), "C2")
    ws = wb.create_sheet("Polygon")
    ws.column_dimensions["A"].width = 28
    ws.column_dimensions["B"].width = 80
    for k, v in summary + ([("Observations note", obs_note)] if obs_note else []):
        a = WriteOnlyCell(ws, value=k)
        a.font = bold
        ws.append([a, v])
    ws = wb.create_sheet("Vertices")
    header(ws, ["#", "latitude", "longitude"])
    for i, (la, lo) in enumerate(points, start=1):
        ws.append([i, la, lo])
    out = io.BytesIO()
    wb.save(out)
    return out.getvalue()


def aircraft_geojson(cols, rows):
    feats = []
    for r in rows:
        try:
            lat, lon = float(r.get("lat")), float(r.get("lon"))
        except (TypeError, ValueError):
            continue
        feats.append({"type": "Feature", "properties": {c: r.get(c) for c in cols if r.get(c) is not None and c not in ("lat", "lon")},
                      "geometry": {"type": "Point", "coordinates": [lon, lat]}})
    return {"type": "FeatureCollection", "features": feats}


def build_zip(name, points, area_km2, perimeter_km, flights, registry=None, observations=None, day=None, obs_note="", now=None):
    """-> (zip bytes, file name stem). points: [[lat, lon], ...]; observations: the day's history rows of the listed aircraft (dicts)."""
    now = now or datetime.now(timezone.utc)
    stem = safe_name(name)
    created = now.isoformat()
    cols, rows = flatten(flights or [], registry, str(name or "Polygon"))
    counts = {}
    for r in rows:
        k = str(r.get("aircraft_category") or r.get("category") or "unknown").lower()
        counts[k] = counts.get(k, 0) + 1
    feat = polygon_feature(str(name or "Polygon"), points, area_km2, perimeter_km, created, {"total": len(rows), **counts})
    obs_cols, obs_rows = observation_table(observations or [], points)
    summary = [("Polygon", str(name or "Polygon")), ("Exported (UTC)", created), ("Area km2", feat["properties"]["area_km2"]), ("Area NM2", feat["properties"]["area_nm2"]),
               ("Perimeter km", feat["properties"]["perimeter_km"]), ("Vertices", len(points)), ("Aircraft listed", len(rows))] + [(f"  {k}", n) for k, n in sorted(counts.items())]
    summary += [("Observations day (UTC)", day or ""), ("Observations listed", len(obs_rows)),
                ("Observations inside polygon", sum(1 for r in obs_rows if r.get("inside_polygon") is True))]
    readme = (
        f"Area export: {name}\nExported (UTC): {created}\n\n"
        f"{stem}_polygon.geojson   the polygon (GeoJSON, longitude/latitude order) with its area, perimeter and aircraft counts\n"
        f"{stem}_aircraft.xlsx     Excel workbook:\n"
        f"                           Current position     one row per aircraft listed in the AREA panel: every field the platform holds for the observation shown on the\n"
        f"                                                map (position, altitude, speed, heading, squawk, route, zone and border fields ...) plus registry_* columns\n"
        f"                           Observations today   every observation of those aircraft on {day or 'the day'} (UTC), all columns, with inside_polygon (true/false)\n"
        f"                           Polygon / Vertices   the summary and the corners\n"
        f"{stem}_aircraft.geojson  the current position of the aircraft as points with the same properties (for GIS tools)\n\n"
        "The current position is the aircraft's latest position at the moment the map showed (live, or the time-travel moment). Timestamps are ISO 8601, UTC.\n"
        "The category of an aircraft comes from the data source and the registry; a label is only as good as its source (see registry_category_source).\n"
        + (f"\nNote: {obs_note}\n" if obs_note else ""))
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as z:
        z.writestr("README.txt", readme)
        z.writestr(f"{stem}_polygon.geojson", json.dumps(feat, indent=2))
        z.writestr(f"{stem}_aircraft.xlsx", to_xlsx(cols, rows, summary, points, obs_cols, obs_rows, obs_note))
        z.writestr(f"{stem}_aircraft.geojson", json.dumps(aircraft_geojson(cols, rows), indent=2, default=str))
    return out.getvalue(), stem
