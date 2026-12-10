"""Build geo/zones/adiz.geojson from the ADIZ reference datasets (India 6 zones from the AAI AIP ENR 5.2 + 15 other countries).

  python build_adiz.py "<path to adiz-measure-map/web/data>"

Needs shapely (data preparation only; the app itself has no shapely dependency). Each output feature carries a stable id,
country/ISO, the source citation, how the shape was built, whether it is DERIVED (no published coordinates), and the
result of re-checking the polygon against the vertices its own metadata says were published (vertices within 3 km).
"""
import ast
import json
import re
import sys
import unicodedata

from shapely.geometry import Point, shape

ISO3 = {"US": "USA", "CA": "CAN", "TH": "THA", "CN": "CHN", "BD": "BGD", "PK": "PAK", "KR": "KOR", "MM": "MMR", "ID": "IDN",
        "TW": "TWN", "LK": "LKA", "IR": "IRN", "PH": "PHL", "FI": "FIN", "BR": "BRA", "IN": "IND"}


def parse_pair(text):
    s = text.replace("′", "'").replace("″", '"').replace("°", " ").strip()
    parts = re.findall(r"(\d[\d\.\s'\"]*?)\s*([NSEW])\b", s)
    if len(parts) < 2:
        return None
    vals = []
    for num, h in parts[:2]:
        digits = re.sub(r"[^\d\.]", " ", num).split()
        if len(digits) == 1:
            d = digits[0]
            ip = d.split(".")[0]
            deg_len = 2 if h in "NS" else (2 if len(ip) in (4, 6) else 3)
            if len(ip) <= deg_len + 2:
                deg, mi, sec = int(ip[:deg_len]), float(d[deg_len:] or 0), 0.0
            else:
                deg, mi, sec = int(ip[:deg_len]), int(ip[deg_len:deg_len + 2]), float(d[deg_len + 2:])
        else:
            deg = float(digits[0]); mi = float(digits[1]) if len(digits) > 1 else 0.0; sec = float(digits[2]) if len(digits) > 2 else 0.0
        v = deg + mi / 60 + sec / 3600
        vals.append(-v if h in "SW" else v)
    return vals[0], vals[1]


def slug(text):
    t = unicodedata.normalize("NFKD", text).encode("ascii", "ignore").decode().lower()
    return re.sub(r"[^a-z0-9]+", "-", t).strip("-")


def verify(geom, published):
    if isinstance(published, str):
        try:
            published = ast.literal_eval(published)
        except Exception:
            published = None
    if not isinstance(published, list):
        return None
    total = ok = 0
    worst = 0.0
    for tok in published:
        if "(" in str(tok):
            continue
        pr = parse_pair(str(tok))
        if not pr:
            continue
        total += 1
        d = geom.boundary.distance(Point(pr[1], pr[0])) * 111.0
        worst = max(worst, d)
        ok += d < 3.0
    return {"checked": total, "matched": ok, "worst_km": round(worst, 1)} if total else None


def main(data_dir):
    out = []
    india = json.load(open(f"{data_dir}/india_adiz_6_zones_with_borders.geojson"))
    for ft in india["features"]:
        p = ft["properties"]
        out.append(("IN", "India", p["name"], ft["geometry"], {
            "source": p.get("source") or "AAI AIP India ENR 5.2", "basis": "published vertices + traced border edges",
            "derived": False, "published_vertices": p.get("published_vertices"), "notes": p.get("note") or p.get("border_edge_text")}))
    others = json.load(open(f"{data_dir}/countrywise_adiz_15_countries.geojson"))
    for ft in others["features"]:
        p = ft["properties"]
        basis = p.get("geometry_basis") or ""
        out.append((p["iso2"], p["country"], p["zone"], ft["geometry"], {
            "source": p.get("source"), "basis": basis, "derived": basis.upper().startswith("DERIVED"),
            "published_vertices": p.get("published_vertices"), "notes": p.get("notes"), "effective_date": p.get("effective_date")}))
    feats = []
    for iso2, country, zone, geometry, meta in out:
        geom = shape(geometry)
        v = verify(geom, meta.pop("published_vertices"))
        feats.append({"type": "Feature", "geometry": geometry, "properties": {
            "id": f"ADIZ:{iso2}:{slug(zone)}", "layer": "ADIZ", "name": zone, "zone": zone, "country": country, "iso": ISO3[iso2], "iso2": iso2,
            "valid_geometry": geom.is_valid, "vertex_check": v, **{k: x for k, x in meta.items() if x not in (None, "None")}}})
    json.dump({"type": "FeatureCollection", "features": feats}, open(sys.argv[0].rsplit("/", 1)[0] + "/adiz.geojson", "w"), separators=(",", ":"))
    print("zones:", len(feats), "derived:", sum(f["properties"]["derived"] for f in feats))


if __name__ == "__main__":
    main(sys.argv[1])
