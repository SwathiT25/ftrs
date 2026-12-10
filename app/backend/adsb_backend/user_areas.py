"""User areas: circles and polygons a user draws or imports, with the alert settings that go with them.

Pure logic, no database: geometry checks, import parsers (CSV, XLSX, GeoJSON, KML), the downloadable templates, and
`AreaSet`, the runtime index the ingestor uses (containment and "approaching"). An area belongs to one user. Its alerts
are produced by an ordinary zone alert rule linked to it (zone id `area:<id>`), see zone_alerts.py.
"""
import csv
import io
import json
import math
import re
import xml.etree.ElementTree as ET
import zipfile

try:
    from .mil_airspace import _in_ring, _ring_dist_km
    from . import geofence_schedule as gsched
except ImportError:
    from mil_airspace import _in_ring, _ring_dist_km
    import geofence_schedule as gsched

MAX_VERTICES = 5000                 # per outline; imports above this are simplified, drawn shapes refused
MAX_PARTS = 100                     # separate polygons in one geofence (a KML placemark with several)
MAX_AREAS_PER_USER = 50
MAX_IMPORT_BYTES = 2_000_000
MAX_KMZ_UNPACKED = 20_000_000       # a KMZ is a zip: what it unpacks to is limited, not just its size
MAX_KMZ_ENTRIES = 20
MAX_IMPORT_AREAS = 50
MAX_AREA_KM2 = 20_000_000.0
MIN_RADIUS_KM, MAX_RADIUS_KM = 0.1, 500.0
APPROACH_BAND_KM = 25.0
AREA_PREFIX = "area:"
KM_PER_DEG = 111.195


class AreaError(ValueError):
    """A shape that cannot be used; the message is shown to the user."""


# ── geometry ─────────────────────────────────────────────────────────────────────────────────────────────────────────
def _num(v, what):
    try:
        f = float(v)
    except (TypeError, ValueError):
        raise AreaError(f"{what} is not a number: {v!r}")
    if f != f or f in (float("inf"), float("-inf")):
        raise AreaError(f"{what} is not a number: {v!r}")
    return f


def circle_ring(lat, lon, radius_km, n=64):
    """Closed ring [[lon, lat], ...] approximating the circle (for drawing and storage; containment uses distance)."""
    k_lon = KM_PER_DEG * max(0.05, math.cos(math.radians(lat)))
    ring = [[round(lon + (radius_km * math.sin(2 * math.pi * i / n)) / k_lon, 6),
             round(lat + (radius_km * math.cos(2 * math.pi * i / n)) / KM_PER_DEG, 6)] for i in range(n)]
    ring.append(list(ring[0]))
    return ring


def _orient(a, b, c):
    return (b[0] - a[0]) * (c[1] - a[1]) - (b[1] - a[1]) * (c[0] - a[0])


def _segments_cross(p1, p2, p3, p4):
    d1, d2 = _orient(p3, p4, p1), _orient(p3, p4, p2)
    d3, d4 = _orient(p1, p2, p3), _orient(p1, p2, p4)
    return ((d1 > 0) != (d2 > 0)) and ((d3 > 0) != (d4 > 0)) and d1 != 0 and d2 != 0 and d3 != 0 and d4 != 0


def self_intersects(ring):
    """Do two non-adjacent edges of a closed ring cross? Sweep over the edges' x-extent: fast enough for thousands of corners."""
    segs = list(zip(ring, ring[1:]))
    n = len(segs)
    order = sorted(range(n), key=lambda i: min(segs[i][0][0], segs[i][1][0]))
    for oi, i in enumerate(order):
        a0, a1 = segs[i]
        hi = max(a0[0], a1[0])
        for j in order[oi + 1:]:
            b0, b1 = segs[j]
            if min(b0[0], b1[0]) > hi:
                break
            if abs(i - j) == 1 or {i, j} == {0, n - 1}:
                continue                                   # neighbouring edges share a corner
            if min(a0[1], a1[1]) > max(b0[1], b1[1]) or min(b0[1], b1[1]) > max(a0[1], a1[1]):
                continue
            if _segments_cross(a0, a1, b0, b1):
                return True
    return False


def ring_area_km2(ring):
    lat0 = sum(p[1] for p in ring) / len(ring)
    kx = KM_PER_DEG * math.cos(math.radians(lat0))
    return abs(sum(a[0] * b[1] - b[0] * a[1] for a, b in zip(ring, ring[1:]))) / 2 * kx * KM_PER_DEG


def _point_seg_km(p, a, b, kx):
    ax, ay, bx, by, px, py = a[0] * kx, a[1] * KM_PER_DEG, b[0] * kx, b[1] * KM_PER_DEG, p[0] * kx, p[1] * KM_PER_DEG
    dx, dy = bx - ax, by - ay
    t = 0 if dx == dy == 0 else max(0, min(1, ((px - ax) * dx + (py - ay) * dy) / (dx * dx + dy * dy)))
    return math.hypot(px - (ax + t * dx), py - (ay + t * dy))


def _dp(points, tol_km, kx):
    """Douglas-Peucker on an open polyline (iterative), keeping both ends."""
    keep = [False] * len(points)
    keep[0] = keep[-1] = True
    stack = [(0, len(points) - 1)]
    while stack:
        i, j = stack.pop()
        far, idx = 0.0, -1
        for k in range(i + 1, j):
            d = _point_seg_km(points[k], points[i], points[j], kx)
            if d > far:
                far, idx = d, k
        if idx != -1 and far > tol_km:
            keep[idx] = True
            stack += [(i, idx), (idx, j)]
    return [p for p, k in zip(points, keep) if k]


def simplify_ring(ring, max_vertices):
    """Fewer corners for a very detailed outline: Douglas-Peucker with a tolerance that grows (50 m, 100 m, 200 m ...) until it fits.
    Returns (closed ring, tolerance_km or 0 when nothing was done). Raises AreaError when the result would cross itself."""
    pts = ring[:-1]
    if len(pts) <= max_vertices:
        return ring, 0.0
    kx = KM_PER_DEG * math.cos(math.radians(sum(p[1] for p in pts) / len(pts)))
    tol = 0.05
    while True:
        out = _dp(pts + [pts[0]], tol, kx)[:-1]
        if len(out) <= max_vertices or tol > 100:
            break
        tol *= 2
    if len(out) < 3 or len(out) > max_vertices:
        raise AreaError(f"The outline has {len(pts):,} corners and could not be reduced to {max_vertices:,}; split it into smaller areas")
    out = out + [out[0]]
    if self_intersects(out):
        raise AreaError(f"The outline has {len(pts):,} corners; reducing it would make it cross itself. Split it into smaller areas")
    return out, tol


def clean_ring(points, max_vertices=MAX_VERTICES, simplify=False):
    """[[lon, lat], ...] (or [lon, lat, alt]) -> (closed ring of floats, warnings). Raises AreaError with a plain message."""
    ring, warnings = [], []
    for p in points or []:
        if not isinstance(p, (list, tuple)) or len(p) < 2:
            raise AreaError("A vertex needs a longitude and a latitude")
        lon, lat = _num(p[0], "Longitude"), _num(p[1], "Latitude")
        if not -180 <= lon <= 180:
            raise AreaError(f"Longitude {lon} is outside -180..180")
        if not -90 <= lat <= 90:
            raise AreaError(f"Latitude {lat} is outside -90..90")
        q = [round(lon, 6), round(lat, 6)]
        if not ring or q != ring[-1]:
            ring.append(q)
    if len(ring) > 1 and ring[0] == ring[-1]:
        ring.pop()
    if len(ring) < 3:
        raise AreaError("A polygon needs at least 3 different corners")
    ring.append(list(ring[0]))
    if max(p[0] for p in ring) - min(p[0] for p in ring) > 180:
        raise AreaError("The shape crosses the date line; split it into two areas")
    if self_intersects(ring):
        raise AreaError("The outline crosses itself; redraw it so the edges do not cross")
    if len(ring) - 1 > max_vertices:
        if not simplify:
            raise AreaError(f"A polygon may have at most {max_vertices:,} corners (this one has {len(ring) - 1:,})")
        n0 = len(ring) - 1
        ring, tol = simplify_ring(ring, max_vertices)
        warnings.append(f"Simplified from {n0:,} to {len(ring) - 1:,} corners (tolerance about {tol * 1000:.0f} m)")
    return ring, warnings


def _in_ring_pts(lon, lat, ring):
    return _in_ring(lon, lat, ring)


def _normalize_parts(parts, simplify):
    """parts: [{"outer": [[lon,lat],...], "holes": [[...], ...]}] -> (cleaned parts, warnings). A hole that is not inside its outline is dropped."""
    out, warnings = [], []
    for pi, part in enumerate(parts, start=1):
        outer, w = clean_ring(part.get("outer"), MAX_VERTICES, simplify)
        warnings += w
        holes = []
        for hole in part.get("holes") or []:
            try:
                h, hw = clean_ring(hole, MAX_VERTICES, simplify)
            except AreaError as e:
                warnings.append(f"A hole was left out ({e})")
                continue
            if all(_in_ring_pts(x, y, outer) for x, y in h[:-1]):
                holes.append(h)
                warnings += hw
            else:
                warnings.append("A hole that is not inside its outline was left out")
        out.append({"outer": outer, "holes": holes})
    return out, warnings


def _parts_area(parts):
    return sum(ring_area_km2(p["outer"]) - sum(ring_area_km2(h) for h in p["holes"]) for p in parts)


def _geometry(parts):
    polys = [[p["outer"], *p["holes"]] for p in parts]
    return {"type": "Polygon", "coordinates": polys[0]} if len(polys) == 1 else {"type": "MultiPolygon", "coordinates": polys}


def geometry_parts(geom):
    """GeoJSON Polygon / MultiPolygon -> [{"outer", "holes"}] (as stored)."""
    polys = [geom["coordinates"]] if geom.get("type") == "Polygon" else geom.get("coordinates") or []
    return [{"outer": [list(p) for p in poly[0]], "holes": [[list(p) for p in h] for h in poly[1:]]} for poly in polys if poly]


def _describe(shape, parts, lat, lon, radius, warnings=()):
    outer_pts = [p for part in parts for p in part["outer"]]
    lons, lats = [p[0] for p in outer_pts], [p[1] for p in outer_pts]
    area = math.pi * radius * radius if shape == "circle" else _parts_area(parts)
    if area <= 0.0001:
        raise AreaError("The area has no size (all corners on one line)")
    if area > MAX_AREA_KM2:
        raise AreaError(f"The area is too large ({area:,.0f} km2; the limit is {MAX_AREA_KM2:,.0f} km2)")
    return {"shape": shape, "geometry": _geometry(parts),
            "center_lat": round(lat, 6), "center_lon": round(lon, 6), "radius_km": radius if shape == "circle" else None,
            "bbox": [min(lons), min(lats), max(lons), max(lats)], "area_km2": round(area, 3),
            "parts": len(parts), "holes": sum(len(p["holes"]) for p in parts), "warnings": list(warnings)}


def normalize_area(d, simplify=False):
    """{shape:'circle', lat, lon, radius_km} | {shape:'polygon', coordinates:[[lon,lat],...]} | {shape:'polygon', parts:[{outer, holes}]} -> stored fields.
    `simplify` reduces a very detailed outline (imports); drawn shapes over the corner limit are refused instead."""
    shape = str((d or {}).get("shape") or "").lower()
    if shape == "circle":
        lat, lon = _num(d.get("lat"), "Latitude"), _num(d.get("lon"), "Longitude")
        r = _num(d.get("radius_km"), "Radius")
        if not -90 <= lat <= 90 or not -180 <= lon <= 180:
            raise AreaError("The centre is outside the valid latitude/longitude range")
        if not MIN_RADIUS_KM <= r <= MAX_RADIUS_KM:
            raise AreaError(f"The radius must be between {MIN_RADIUS_KM} and {MAX_RADIUS_KM:g} km")
        return _describe("circle", [{"outer": circle_ring(lat, lon, r), "holes": []}], lat, lon, round(r, 3))
    if shape == "polygon":
        raw = d.get("parts") or [{"outer": d.get("coordinates"), "holes": d.get("holes") or []}]
        if len(raw) > MAX_PARTS:
            raise AreaError(f"A geofence may have at most {MAX_PARTS} separate parts (this one has {len(raw)})")
        parts, warnings = _normalize_parts(raw, simplify)
        pts = [p for part in parts for p in part["outer"][:-1]]
        return _describe("polygon", parts, sum(p[1] for p in pts) / len(pts), sum(p[0] for p in pts) / len(pts), None, warnings)
    raise AreaError("The shape must be 'circle' or 'polygon'")


# ── import ───────────────────────────────────────────────────────────────────────────────────────────────────────────
SCHEDULE_COLUMNS = ["effective_dates", "start_time", "end_time", "timezone"]
CSV_COLUMNS = ["name", "type", "center_lat", "center_lon", "radius_km", "polygon"] + SCHEDULE_COLUMNS
_POLY_SPLIT = re.compile(r"[;|\n]+")


def _parse_polygon_text(text):
    """'lat lon; lat lon; ...' (separators ; | or newline; lat and lon by space, comma or tab) -> [[lon, lat], ...]."""
    out = []
    for part in _POLY_SPLIT.split(str(text or "")):
        part = part.strip()
        if not part:
            continue
        bits = [b for b in re.split(r"[\s,]+", part) if b]
        if len(bits) < 2:
            raise AreaError(f"Cannot read the corner {part!r}; write 'latitude longitude'")
        out.append([_num(bits[1], "Longitude"), _num(bits[0], "Latitude")])
    return out


def _schedule_from(props, default_tz="IST"):
    """effective_dates / start_time / end_time / timezone (any capitalisation, spaces or underscores) -> clean schedule or None."""
    g = {re.sub(r"[\s_\-]+", "_", str(k or "").strip().lower()): v for k, v in (props or {}).items()}
    dates = g.get("effective_dates", g.get("effective_date", g.get("dates")))
    start, end, tz = g.get("start_time", g.get("start")), g.get("end_time", g.get("end")), g.get("timezone", g.get("time_zone", g.get("tz")))
    blank = lambda v: v is None or str(v).strip() == ""
    if blank(dates) and blank(start) and blank(end):
        return None
    if blank(dates):
        raise AreaError("A start/end time needs effective_dates as well (the dates it applies to)")
    try:
        return gsched.clean({"dates": dates if not isinstance(dates, (list, tuple)) else list(dates), "start": start, "end": end, "tz": tz if not blank(tz) else default_tz})
    except gsched.ScheduleError as e:
        raise AreaError(str(e))


def _rows_to_areas(rows, tz="IST"):
    """rows: iterable of dicts keyed by CSV_COLUMNS (case-insensitive). Returns (areas, errors)."""
    areas, errors = [], []
    for i, raw in enumerate(rows, start=2):                  # row 1 is the header
        r = {str(k or "").strip().lower(): v for k, v in raw.items()}
        if not any(str(v or "").strip() for v in r.values()):
            continue
        if len(areas) + len(errors) >= MAX_IMPORT_AREAS * 4:
            errors.append({"item": f"row {i}", "message": "Too many rows; stopped reading"})
            break
        name = str(r.get("name") or "").strip() or f"Imported area {len(areas) + 1}"
        try:
            typ = str(r.get("type") or "").strip().lower()
            poly = str(r.get("polygon") or "").strip()
            if not typ:
                typ = "polygon" if poly else "circle"
            if typ == "circle":
                a = normalize_area({"shape": "circle", "lat": r.get("center_lat"), "lon": r.get("center_lon"), "radius_km": r.get("radius_km")})
            elif typ == "polygon":
                a = normalize_area({"shape": "polygon", "coordinates": _parse_polygon_text(poly)}, simplify=True)
            else:
                raise AreaError(f"Type must be 'circle' or 'polygon', not {typ!r}")
            a["name"] = name[:120]
            a["schedule"] = _schedule_from(r, tz)
            areas.append(a)
        except AreaError as e:
            errors.append({"item": f"row {i} ({name})", "message": str(e)})
    return areas, errors


def _parse_csv(data, tz="IST"):
    text = data.decode("utf-8-sig", errors="replace")
    first = text.splitlines()[0] if text.strip() else ""
    delim = ","
    if first.count("\t") > first.count(","):
        delim = "\t"
    elif first.count(";") > 0 and first.count(",") == 0:
        delim = ";"                                         # semicolon-separated export (some locales); polygons then need | between corners
    rdr = csv.DictReader(io.StringIO(text), delimiter=delim)
    if not rdr.fieldnames or "name" not in [f.strip().lower() for f in rdr.fieldnames if f]:
        raise AreaError("The file needs a header row with the columns: " + ", ".join(CSV_COLUMNS[:6]) + " (and optionally " + ", ".join(SCHEDULE_COLUMNS) + ")")
    return _rows_to_areas(rdr, tz)


def _parse_xlsx(data, tz="IST"):
    try:
        from openpyxl import load_workbook
    except ImportError:
        raise AreaError("Excel import is not available on this server; use CSV, GeoJSON or KML")
    try:
        wb = load_workbook(io.BytesIO(data), read_only=True, data_only=True)
    except Exception:
        raise AreaError("This is not a readable Excel (.xlsx) file")
    ws = wb[wb.sheetnames[0]]
    rows = ws.iter_rows(values_only=True)
    head = next(rows, None)
    if not head or "name" not in [str(h or "").strip().lower() for h in head]:
        raise AreaError("The first sheet needs a header row with the columns: " + ", ".join(CSV_COLUMNS[:6]) + " (and optionally " + ", ".join(SCHEDULE_COLUMNS) + ")")
    keys = [str(h or "").strip() for h in head]
    dicts = []
    for n, row in enumerate(rows):
        if n >= 500:
            break
        cells = {}
        for k, v in zip(keys, row):
            if hasattr(v, "strftime") and str(k).strip().lower().endswith("time") and not hasattr(v, "year"):
                v = v.strftime("%H:%M")                      # an Excel time cell
            elif hasattr(v, "strftime"):
                v = v.strftime("%H:%M") if str(k).strip().lower().endswith("time") else v.strftime("%d/%m/%Y")   # a date / datetime cell
            cells[k] = "" if v is None else v
        dicts.append(cells)
    return _rows_to_areas(dicts, tz)


def _geojson_geoms(obj, props=None):
    t = (obj or {}).get("type")
    if t == "FeatureCollection":
        for f in obj.get("features") or []:
            yield from _geojson_geoms(f)
    elif t == "Feature":
        yield from _geojson_geoms(obj.get("geometry") or {}, obj.get("properties") or {})
    elif t == "GeometryCollection":
        for g in obj.get("geometries") or []:
            yield from _geojson_geoms(g, props)
    elif t in ("Polygon", "MultiPolygon", "Point", "LineString", "MultiLineString", "MultiPoint"):
        yield obj, props or {}


def _parse_geojson(data, tz="IST"):
    try:
        obj = json.loads(data.decode("utf-8-sig"))
    except (ValueError, UnicodeDecodeError):
        raise AreaError("This is not valid JSON / GeoJSON")
    areas, errors = [], []
    for n, (g, props) in enumerate(_geojson_geoms(obj), start=1):
        name = str(props.get("name") or props.get("Name") or "").strip() or f"Imported area {len(areas) + 1}"
        try:
            if g["type"] == "Point":
                c = g.get("coordinates") or []
                if len(c) < 2:
                    raise AreaError("A point needs coordinates")
                r = props.get("radius_km", props.get("radius"))
                if r in (None, ""):
                    raise AreaError("A point needs a 'radius_km' property to become a circle")
                a = normalize_area({"shape": "circle", "lat": c[1], "lon": c[0], "radius_km": r})
            elif g["type"] in ("Polygon", "MultiPolygon"):
                polys = g["coordinates"] if g["type"] == "MultiPolygon" else [g["coordinates"]]
                a = normalize_area({"shape": "polygon", "parts": [{"outer": poly[0], "holes": poly[1:]} for poly in polys if poly]}, simplify=True)
            else:
                raise AreaError(f"A {g['type']} cannot be a geofence; use a polygon, or a point with a radius_km property")
            a["name"] = name[:120]
            a["schedule"] = _schedule_from(props, tz)
            areas.append(a)
        except (AreaError, TypeError, KeyError, IndexError) as e:
            errors.append({"item": f"feature {n} ({name})", "message": str(e) if isinstance(e, AreaError) else "Unreadable geometry"})
    if not areas and not errors:
        errors.append({"item": "file", "message": "No polygons or points were found"})
    return areas, errors


def _strip_ns(tag):
    return tag.rsplit("}", 1)[-1]


def _kml_ring(el):
    """The <coordinates> text under a LinearRing element -> [[lon, lat], ...] (altitude ignored)."""
    for c in el.iter():
        if _strip_ns(c.tag) == "coordinates":
            return [[float(x) for x in t.split(",")[:2]] for t in (c.text or "").split() if t.strip()]
    return []


def _parse_kml(data, tz="IST"):
    head = data[:4096].lower()
    if b"<!doctype" in head or b"<!entity" in head or b"<!entity" in data.lower():
        raise AreaError("This KML contains a DOCTYPE/ENTITY declaration, which is not allowed")
    try:
        root = ET.fromstring(data)
    except ET.ParseError:
        raise AreaError("This is not a valid KML file")
    areas, errors = [], []
    for n, pm in enumerate([e for e in root.iter() if _strip_ns(e.tag) == "Placemark"], start=1):
        name, extra, span = "", {}, {}
        for e in pm.iter():
            tg = _strip_ns(e.tag)
            if tg == "name" and not name:
                name = (e.text or "").strip()
            elif tg == "Data":
                v = [x.text for x in e if _strip_ns(x.tag) == "value"]
                extra[(e.get("name") or "").strip().lower()] = (v[0] if v else "")
            elif tg == "SimpleData":
                extra[(e.get("name") or "").strip().lower()] = e.text
            elif tg in ("begin", "end", "when"):
                span[tg] = (e.text or "").strip()
        name = name or f"Imported area {len(areas) + 1}"
        try:
            polys = [e for e in pm.iter() if _strip_ns(e.tag) == "Polygon"]
            points = [e for e in pm.iter() if _strip_ns(e.tag) == "Point"]
            lines = [e for e in pm.iter() if _strip_ns(e.tag) in ("LineString", "gx:Track")]
            if not polys and not points:
                raise AreaError("A line cannot be a geofence; use a polygon, or a point with a radius_km value" if lines
                                else "Only polygons and points (with a radius_km value) are supported")
            # a schedule: the placemark's own ExtendedData columns win; otherwise a KML TimeSpan / TimeStamp
            sched_tz = extra.get("timezone", extra.get("time_zone", tz))
            schedule = _schedule_from(extra, tz)
            if schedule is None and (span.get("begin") or span.get("end") or span.get("when")):
                try:
                    schedule = gsched.from_kml_span(span.get("begin") or span.get("when"), span.get("end") or span.get("when"), sched_tz or tz)
                except gsched.ScheduleError as e:
                    raise AreaError(str(e))
            if polys:
                parts = []
                for poly in polys:
                    outer, holes = [], []
                    for e in poly:
                        t = _strip_ns(e.tag)
                        if t == "outerBoundaryIs":
                            outer = _kml_ring(e)
                        elif t == "innerBoundaryIs":
                            holes.append(_kml_ring(e))
                    if not outer:
                        outer = _kml_ring(poly)
                    parts.append({"outer": outer, "holes": holes})
                a = normalize_area({"shape": "polygon", "parts": parts}, simplify=True)
                if points:
                    a["warnings"].append("Points in the same placemark were ignored")
                a["name"], a["schedule"] = name[:120], schedule
                areas.append(a)
            else:
                for k, pt in enumerate(points, start=1):
                    c = [x.text for x in pt.iter() if _strip_ns(x.tag) == "coordinates"]
                    lon, lat = [float(x) for x in (c[0] or "").strip().split(",")[:2]]
                    r = extra.get("radius_km", extra.get("radius"))
                    if r in (None, ""):
                        raise AreaError("A point needs a 'radius_km' value (ExtendedData) to become a circle")
                    a = normalize_area({"shape": "circle", "lat": lat, "lon": lon, "radius_km": r})
                    a["name"], a["schedule"] = (name if len(points) == 1 else f"{name} ({k})")[:120], schedule
                    areas.append(a)
        except (AreaError, ValueError, IndexError, TypeError) as e:
            errors.append({"item": f"placemark {n} ({name})", "message": str(e) if isinstance(e, AreaError) else "Unreadable coordinates"})
    if not areas and not errors:
        errors.append({"item": "file", "message": "No placemarks were found"})
    return areas, errors


def _parse_kmz(data, tz="IST"):
    """A KMZ is a zip holding doc.kml (or another .kml) and usually images: read the KML, ignore everything else, limit what it unpacks to."""
    try:
        z = zipfile.ZipFile(io.BytesIO(data))
    except zipfile.BadZipFile:
        raise AreaError("This is not a valid KMZ file (a zip archive)")
    infos = z.infolist()
    if len(infos) > MAX_KMZ_ENTRIES:
        raise AreaError(f"The KMZ holds {len(infos)} files; at most {MAX_KMZ_ENTRIES} are accepted")
    if sum(i.file_size for i in infos) > MAX_KMZ_UNPACKED:
        raise AreaError(f"The KMZ unpacks to more than {MAX_KMZ_UNPACKED // 1_000_000} MB")
    kmls = [i for i in infos if i.filename.lower().endswith(".kml") and not i.is_dir()]
    if not kmls:
        raise AreaError("This KMZ contains no .kml file")
    kmls.sort(key=lambda i: (i.filename.lower() != "doc.kml", i.filename.count("/"), i.filename))
    areas, errors = [], []
    for info in kmls[:5]:                                    # the main file, and a few more if the archive carries several
        with z.open(info) as fh:
            raw = fh.read(MAX_KMZ_UNPACKED + 1)
        if len(raw) > MAX_KMZ_UNPACKED:
            raise AreaError(f"{info.filename} is larger than {MAX_KMZ_UNPACKED // 1_000_000} MB unpacked")
        a, e = _parse_kml(raw, tz)
        areas += a
        errors += e
    return areas, errors


def parse_import(filename, data, tz="IST"):
    """-> {"areas": [...normalized, name, schedule], "errors": [{item, message}], "format": str}. Raises AreaError for an unusable file.
    `tz` is the zone assumed for dates/times in the file that name none (and for a KML TimeSpan)."""
    if not data:
        raise AreaError("The file is empty")
    if len(data) > MAX_IMPORT_BYTES:
        raise AreaError(f"The file is larger than {MAX_IMPORT_BYTES // 1_000_000} MB")
    ext = (filename or "").lower().rsplit(".", 1)[-1] if "." in (filename or "") else ""
    try:
        gsched._tz(tz)
    except gsched.ScheduleError as e:
        raise AreaError(str(e))
    if ext == "csv" or ext == "txt":
        areas, errors = _parse_csv(data, tz)
    elif ext == "xlsx":
        areas, errors = _parse_xlsx(data, tz)
    elif ext in ("geojson", "json"):
        areas, errors = _parse_geojson(data, tz)
    elif ext == "kml":
        areas, errors = _parse_kml(data, tz)
    elif ext == "kmz":
        areas, errors = _parse_kmz(data, tz)
    else:
        raise AreaError("Use a .csv, .xlsx, .geojson, .kml or .kmz file")
    if len(areas) > MAX_IMPORT_AREAS:
        errors.append({"item": "file", "message": f"Only the first {MAX_IMPORT_AREAS} areas are kept (the file has {len(areas)})"})
        areas = areas[:MAX_IMPORT_AREAS]
    return {"areas": areas, "errors": errors, "format": ext}


# ── templates ────────────────────────────────────────────────────────────────────────────────────────────────────────
_SAMPLE_RING = [(41.80, 86.10), (41.80, 86.35), (41.60, 86.35), (41.60, 86.10)]


_SAMPLE_SCHEDULE = {"effective_dates": "20/10/2026, 21/10/2026", "start_time": "10:00", "end_time": "13:00", "timezone": "IST"}


def template_csv():
    poly = "; ".join(f"{la} {lo}" for la, lo in _SAMPLE_RING)
    rows = [CSV_COLUMNS,
            ["Example circle (always active)", "circle", "41.70", "86.27", "10", "", "", "", "", ""],
            ["Example polygon (20 and 21 Oct, 10:00-13:00 IST)", "polygon", "", "", "", poly, *[_SAMPLE_SCHEDULE[c] for c in SCHEDULE_COLUMNS]]]
    buf = io.StringIO()
    csv.writer(buf).writerows(rows)
    return buf.getvalue().encode("utf-8")


def template_geojson():
    ring = [[lo, la] for la, lo in _SAMPLE_RING]
    ring.append(ring[0])
    return json.dumps({"type": "FeatureCollection", "features": [
        {"type": "Feature", "properties": {"name": "Example polygon (20 and 21 Oct, 10:00-13:00 IST)", **_SAMPLE_SCHEDULE}, "geometry": {"type": "Polygon", "coordinates": [ring]}},
        {"type": "Feature", "properties": {"name": "Example circle (always active)", "radius_km": 10}, "geometry": {"type": "Point", "coordinates": [86.27, 41.70]}},
    ]}, indent=2).encode("utf-8")


def template_kml():
    coords = " ".join(f"{lo},{la},0" for la, lo in _SAMPLE_RING + [_SAMPLE_RING[0]])
    data = "".join(f'<Data name="{k}"><value>{v}</value></Data>' for k, v in _SAMPLE_SCHEDULE.items())
    return f"""<?xml version="1.0" encoding="UTF-8"?>
<kml xmlns="http://www.opengis.net/kml/2.2">
  <Document>
    <name>Areas template</name>
    <!-- Effective dates and times: the ExtendedData below (dates dd/mm/yyyy, times 24-hour, timezone IST or UTC), or a standard KML
         <TimeSpan><begin>2026-10-20T04:30:00Z</begin><end>2026-10-20T07:30:00Z</end></TimeSpan> inside the Placemark.
         Leave both out and the area is always active. Polygons may have holes (innerBoundaryIs) and a Placemark may hold several polygons. -->
    <Placemark>
      <name>Example polygon (20 and 21 Oct, 10:00-13:00 IST)</name>
      <ExtendedData>{data}</ExtendedData>
      <Polygon><outerBoundaryIs><LinearRing><coordinates>{coords}</coordinates></LinearRing></outerBoundaryIs></Polygon>
    </Placemark>
    <Placemark>
      <name>Example circle (a point with a radius, always active)</name>
      <ExtendedData><Data name="radius_km"><value>10</value></Data></ExtendedData>
      <Point><coordinates>86.27,41.70,0</coordinates></Point>
    </Placemark>
  </Document>
</kml>
""".encode("utf-8")


def template_kmz():
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as z:
        z.writestr("doc.kml", template_kml())
    return out.getvalue()


def template_xlsx():
    from openpyxl import Workbook
    from openpyxl.styles import Alignment, Font, PatternFill
    wb = Workbook()
    ws = wb.active
    ws.title = "Areas"
    ws.append(CSV_COLUMNS)
    ws.append(["Example circle (always active)", "circle", 41.70, 86.27, 10, None, None, None, None, None])
    ws.append(["Example polygon (20 and 21 Oct, 10:00-13:00 IST)", "polygon", None, None, None, "; ".join(f"{la} {lo}" for la, lo in _SAMPLE_RING),
               *[_SAMPLE_SCHEDULE[c] for c in SCHEDULE_COLUMNS]])
    for c in ws[1]:
        c.font = Font(bold=True, color="FFFFFF")
        c.fill = PatternFill("solid", fgColor="1F4E8C")
    for col, w in zip("ABCDEFGHIJ", (46, 10, 12, 12, 10, 70, 26, 11, 11, 10)):
        ws.column_dimensions[col].width = w
    ws.freeze_panes = "A2"
    notes = wb.create_sheet("How to fill")
    for line in (
        "One row per area. Delete the two example rows before importing your own.",
        "name: any text, up to 120 characters.",
        "type: circle or polygon (empty = polygon when 'polygon' is filled, otherwise circle).",
        "circle: fill center_lat, center_lon (decimal degrees) and radius_km (0.1 to 500).",
        "polygon: write the corners as 'latitude longitude' pairs separated by semicolons, in order around the outline.",
        f"A polygon needs 3 to {MAX_VERTICES:,} corners and must not cross itself or the date line. A more detailed outline in a KML/KMZ/GeoJSON file is simplified automatically.",
        "effective_dates (optional): dates dd/mm/yyyy separated by commas, or a range 'dd/mm/yyyy to dd/mm/yyyy'. Empty = the area is always active.",
        "start_time / end_time (optional): 24-hour times, for example 10:00 and 13:00 (also 1000). Both or neither. Empty = active for the whole of each date. An end before the start runs past midnight.",
        "timezone: IST or UTC (empty = the zone chosen in the import dialog). The same time window applies on every date.",
        f"Up to {MAX_IMPORT_AREAS} areas per file. The same columns work in CSV.",
        "GeoJSON (properties with the same names), KML and KMZ files are also accepted: polygons (holes and multi-part kept), points with a radius_km value become circles.",
        "In KML, effective dates can come from a standard TimeSpan, or from ExtendedData named like the columns above.",
    ):
        notes.append([line])
    notes.column_dimensions["A"].width = 130
    for row in notes.iter_rows():
        row[0].alignment = Alignment(wrap_text=True)
    out = io.BytesIO()
    wb.save(out)
    return out.getvalue()


TEMPLATES = {
    "csv": (template_csv, "text/csv", "areas_template.csv"),
    "geojson": (template_geojson, "application/geo+json", "areas_template.geojson"),
    "kml": (template_kml, "application/vnd.google-earth.kml+xml", "areas_template.kml"),
    "kmz": (template_kmz, "application/vnd.google-earth.kmz", "areas_template.kmz"),
    "xlsx": (template_xlsx, "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet", "areas_template.xlsx"),
}


# ── runtime index ────────────────────────────────────────────────────────────────────────────────────────────────────
def _haversine_km(lat1, lon1, lat2, lon2):
    p1, p2 = math.radians(lat1), math.radians(lat2)
    a = math.sin((p2 - p1) / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(math.radians(lon2 - lon1) / 2) ** 2
    return 12742.0 * math.asin(math.sqrt(a))


def _bearing(lat1, lon1, lat2, lon2):
    dlon = math.radians(lon2 - lon1)
    l1, l2 = math.radians(lat1), math.radians(lat2)
    x = math.sin(dlon) * math.cos(l2)
    y = math.cos(l1) * math.sin(l2) - math.sin(l1) * math.cos(l2) * math.cos(dlon)
    return (math.degrees(math.atan2(x, y)) + 360) % 360


class AreaSet:
    """Areas by zone id ('area:<id>'). rows: dicts with id, name, shape, geometry (Polygon / MultiPolygon, holes allowed), center_lat,
    center_lon, radius_km, bbox. An aircraft is inside when it is in the outline of a part and not in one of that part's holes."""

    def __init__(self, rows=()):
        self.by_id = {}
        for r in rows:
            geom = r["geometry"] if isinstance(r["geometry"], dict) else json.loads(r["geometry"])
            parts = []
            for part in geometry_parts(geom):
                outer = [tuple(p) for p in part["outer"]]
                lons, lats = [p[0] for p in outer], [p[1] for p in outer]
                parts.append({"outer": outer, "holes": [[tuple(p) for p in h] for h in part["holes"]], "bbox": (min(lats), max(lats), min(lons), max(lons))})
            bbox = r["bbox"] if isinstance(r["bbox"], (list, tuple)) else json.loads(r["bbox"])
            self.by_id[f"{AREA_PREFIX}{r['id']}"] = {
                "name": r["name"], "shape": r["shape"], "parts": parts, "bbox": [float(x) for x in bbox],
                "clat": float(r["center_lat"]), "clon": float(r["center_lon"]),
                "radius": float(r["radius_km"]) if r.get("radius_km") is not None else None, "owner": r.get("owner_email")}

    def meta(self, zid):
        a = self.by_id.get(zid)
        return {"name": a["name"], "layer": "AREA", "iso": None} if a else None

    def _inside(self, a, lat, lon):
        if a["shape"] == "circle":
            return _haversine_km(lat, lon, a["clat"], a["clon"]) <= a["radius"]
        mn_lo, mn_la, mx_lo, mx_la = a["bbox"]
        if not (mn_la <= lat <= mx_la and mn_lo <= lon <= mx_lo):
            return False
        for part in a["parts"]:
            b0, b1, b2, b3 = part["bbox"]
            if b0 <= lat <= b1 and b2 <= lon <= b3 and _in_ring(lon, lat, part["outer"]) and not any(_in_ring(lon, lat, h) for h in part["holes"]):
                return True
        return False

    def containing(self, lat, lon, ids):
        return [z for z in ids if z in self.by_id and self._inside(self.by_id[z], lat, lon)]

    def boundary_km(self, a, lat, lon):
        """Distance in km from a point outside the area to its edge (an outline or a hole's rim)."""
        if a["shape"] == "circle":
            return max(0.0, _haversine_km(lat, lon, a["clat"], a["clon"]) - a["radius"])
        return min(_ring_dist_km(lat, lon, ring) for part in a["parts"] for ring in [part["outer"], *part["holes"]])

    def approaching(self, lat, lon, heading, vrate, ids, band_km=APPROACH_BAND_KM):
        """Areas the aircraft is outside of but within `band_km` of AND closing in (heading within 45 deg of the centre,
        or descending steeply). Same idea as GEO-001's 'heading towards'."""
        out = []
        for z in ids:
            a = self.by_id.get(z)
            if not a or self._inside(a, lat, lon):
                continue
            mn_lo, mn_la, mx_lo, mx_la = a["bbox"]
            pad = band_km / KM_PER_DEG * 1.5
            if not (mn_la - pad <= lat <= mx_la + pad and mn_lo - pad / max(0.2, math.cos(math.radians(lat))) <= lon <= mx_lo + pad / max(0.2, math.cos(math.radians(lat)))):
                continue
            if self.boundary_km(a, lat, lon) > band_km:
                continue
            try:
                diff = abs((float(heading or 0) - _bearing(lat, lon, a["clat"], a["clon"]) + 180) % 360 - 180)
            except (TypeError, ValueError):
                diff = 180
            try:
                vr = float(vrate or 0)
            except (TypeError, ValueError):
                vr = 0.0
            if diff <= 45.0 or vr < -150:
                out.append(z)
        return out
