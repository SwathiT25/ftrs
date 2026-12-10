"""The area an alert watches: whole countries UNION hand-picked S2 cells (pure stdlib, no new dependency).

* A country is watched completely: any event whose ``countrycode`` is that country matches, wherever it lies.
* A picked cell adds its own area. A cell that lies entirely inside a selected country adds nothing (the country already
  covers it), so it is dropped when the rule is saved; a cell that is only partly inside (a border cell) or outside stays.
* "Inside" is decided with the country outlines shipped with the map (data/borders_countries.geojson, keyed by name).
  A country whose outline cannot be matched by name is never used to drop a cell, so the union stays correct either way
  (an event is matched by country code OR by cell, so a redundant cell is harmless).
"""

import json
from functools import lru_cache
from pathlib import Path

from . import s2

BORDERS_PATH = Path(__file__).resolve().parent / "data" / "borders_countries.geojson"

# Pipeline (GDELT / FIPS) country name -> outline name, for the countries whose two spellings differ.
COUNTRY_ALIASES = {
    "China": "People's Republic of China", "United States": "United States of America",
    "Bosnia-Herzegovina": "Bosnia and Herzegovina", "Congo": "Republic of the Congo",
    "Democratic Republic Of The Congo": "Democratic Republic of the Congo", "Cote D'ivoire": "Ivory Coast",
    "Slovak Republic": "Slovakia", "Macedonia": "North Macedonia", "Gambia": "The Gambia", "The": "The Bahamas",
    "Trinidad And Tobago": "Trinidad and Tobago", "Antigua And Barbuda": "Antigua and Barbuda",
    "Saint Kitts And Nevis": "Saint Kitts and Nevis", "Saint Vincent And The Grenadines": "Saint Vincent and the Grenadines",
    "Falkland Islands (Islas Malvinas)": "Falkland Islands", "Micronesia": "Federated States of Micronesia",
    "Isle Of Man": "Isle of Man", "Saint Pierre And Miquelon": "Saint Pierre and Miquelon",
}


@lru_cache(maxsize=1)
def _outlines():
    """{outline name: [(bbox, polygon)]}; polygon = [outer ring, *hole rings], rings are [(lon, lat), ...]."""
    out = {}
    for f in json.loads(BORDERS_PATH.read_text(encoding="utf-8"))["features"]:
        g = f["geometry"]
        polys = g["coordinates"] if g["type"] == "MultiPolygon" else [g["coordinates"]]
        parts = []
        for poly in polys:
            rings = [[(float(x), float(y)) for x, y in ring] for ring in poly]
            xs = [x for x, _ in rings[0]]
            ys = [y for _, y in rings[0]]
            parts.append(((min(xs), min(ys), max(xs), max(ys)), rings))
        out[f["properties"]["n"]] = parts
    return out


def _in_ring(x, y, ring):
    inside = False
    j = len(ring) - 1
    for i in range(len(ring)):
        xi, yi = ring[i]
        xj, yj = ring[j]
        if (yi > y) != (yj > y) and x < (xj - xi) * (y - yi) / (yj - yi) + xi:
            inside = not inside
        j = i
    return inside


def point_in_parts(lon, lat, parts):
    for (x0, y0, x1, y1), rings in parts:
        if x0 <= lon <= x1 and y0 <= lat <= y1 and _in_ring(lon, lat, rings[0]) \
                and not any(_in_ring(lon, lat, h) for h in rings[1:]):
            return True
    return False


def country_parts(name, outlines=None):
    """The outline parts of a country given its pipeline name, or None when no outline can be matched."""
    outlines = _outlines() if outlines is None else outlines
    return outlines.get(name) or outlines.get(COUNTRY_ALIASES.get(name, ""))


def _sample_points(token):
    """(lon, lat) points that must all lie in a country for the cell to count as inside it: the 4 corners, the 4 edge
    middles and the centre."""
    cell = s2.cell_from_token(token)
    corners = cell.corners()
    pts = list(corners)
    for a, b in zip(corners, corners[1:] + corners[:1]):
        pts.append(((a[0] + b[0]) / 2, (a[1] + b[1]) / 2))
    pts.append(cell.center())
    return [(lon, lat) for lat, lon in pts]


def cell_inside(token, parts_list):
    """True when every sample point of the cell lies inside ONE of the given countries (a cell spanning the date line
    or two countries is never 'inside')."""
    try:
        pts = _sample_points(token)
    except ValueError:
        return False
    lons = [x for x, _ in pts]
    if max(lons) - min(lons) > 180:
        return False
    return any(all(point_in_parts(x, y, parts) for x, y in pts) for parts in parts_list)


def normalise_region(countries, tokens, names=None, outlines=None):
    """-> (kept tokens, dropped tokens): the picked cells minus those entirely inside a selected country.

    ``names`` maps a country code to the pipeline's name for it (tmc.m_geo_metrics). Without a name or an outline for any
    selected country nothing is dropped."""
    names = names or {}
    parts_list = [p for p in (country_parts(names.get(c, ""), outlines) for c in countries or []) if p]
    if not parts_list:
        return list(tokens), []
    kept, dropped = [], []
    for t in tokens:
        (dropped if cell_inside(t, parts_list) else kept).append(t)
    return kept, dropped


def bbox_of_tokens(tokens):
    """(north, south, east, west) of the picked cells' corners, or None for no cells."""
    lats, lons = [], []
    for t in tokens:
        for lat, lon in s2.cell_from_token(t).corners():
            lats.append(lat)
            lons.append(lon)
    if not lats:
        return None
    return max(lats), min(lats), max(lons), min(lons)
