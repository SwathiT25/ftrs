"""One-off: turn Natural Earth downloads into the two compact GeoJSON files the map loads.

    python3 prepare_basemap.py            # reads static/vendor/ne_*.geojson, writes borders_*.geojson
    uv run --with pyproj python3 prepare_basemap.py   # only if the India override needs rebuilding

Natural Earth's admin-1 file is the only one that covers every country's states/provinces, and
it is 40 MB -- unusable in a browser as-is. This simplifies the rings (Ramer-Douglas-Peucker),
drops slivers, rounds coordinates to 3 decimals (~100 m, far finer than a border line drawn at
any zoom this map offers) and keeps only the two properties the labels need. Result is ~10x
smaller with no visible difference at map scale.

pyproj is only needed for the India override below, and only at prep time (never at runtime --
app.py has no new dependency). Without it, everything except the India merge still runs.

Re-run only if the source files change; the outputs are what ships.
"""

import json
import math
import urllib.request
from pathlib import Path

try:
    from pyproj import Transformer
except ImportError:
    Transformer = None

VENDOR = Path(__file__).resolve().parent / "static" / "vendor"
BASE = "https://raw.githubusercontent.com/nvkelso/natural-earth-vector/master/geojson"

# Kept at full source resolution -- never independently RDP-simplified. Originally five admin-1
# polygons tiling the disputed Kashmir cluster, all sharing hundreds of boundary vertices
# pairwise (confirmed: 46/28/38/99/etc. exactly-coincident points at 3-decimal rounding,
# straight from the Natural Earth source -- the topology IS clean there). RDP run independently
# per ring throws away a *different* subset of those shared points on each side, so the two
# rings no longer agree along what should be one continuous border -- visible as gaps/seams
# exactly where these pieces meet. A blanket "skip simplification below some span" threshold
# was measured and rejected: even a 3-degree cutoff hits 43% of ALL points in the world dataset
# (most admin-1 regions everywhere are small), which would balloon the file back toward the
# original 40 MB. Scoping the fix to the specific cluster with the problem is cheap instead.
#
# Only Gilgit-Baltistan and Azad Kashmir still need this: Ladakh and Jammu and Kashmir are now
# replaced entirely by the India override below (india_boundary.geojson's own versions), and
# Kashmir (the Siachen Glacier sliver, see REDUNDANT_WITH_INDIA below) is dropped outright.
NO_SIMPLIFY_NAMES = {"Gilgit-Baltistan", "Azad Kashmir"}

# Dropped outright when the India override is active, as (name, parent) pairs -- not simplified
# differently, not merged, just excluded from the output entirely. Natural Earth draws Siachen
# Glacier as its own neutral sliver between Ladakh and Gilgit-Baltistan; india_boundary.geojson
# (India's own official data) draws Ladakh as already including that area -- confirmed by
# point-in-polygon test, the sliver's centre sits inside the new Ladakh polygon. Drawing both
# means Ladakh's outline gets cut through by the old neutral sliver's boundary, which is exactly
# the visible notch reported at Siachen Glacier: not a gap in the data, a redundant second
# outline slicing through territory the newer, authoritative source already claims whole.
REDUNDANT_WITH_INDIA = {("Kashmir", "Siachen Glacier")}

# Country-level Siachen Glacier is the same problem one level up: Natural Earth draws it as its
# own neutral hexagon between India and Pakistan, and India's own country-level ring has a
# literal straight-line cut across its base (confirmed: raw source ring indices 233 and 239
# are adjacent-by-skip, jumping directly from one hexagon vertex to another with 5 intervening
# points -- 77.168555/77.292969/77.423437/77.571582/77.696973 -- dropped). Those 5 points are
# the hexagon's *near* side (the boundary between existing India territory and the neutral
# zone); the hexagon's *far* side (the other 13 points, which pass through the India-Pakistan
# junction at 76.766895,35.661719) is the edge that becomes India's new boundary once the zone
# is absorbed -- consistent with india_boundary.geojson (India's own data), which already draws
# Ladakh covering this area (confirmed by point-in-polygon test, see REDUNDANT_WITH_INDIA).
# Matched by proximity, not exact equality: the two files round differently.
SIACHEN_COUNTRY_JUNCTIONS = ((77.048633, 35.109912), (77.799414, 35.495898))
SIACHEN_COUNTRY_NAME = "Siachen Glacier"
SIACHEN_ABSORBED_BY = "India"


def splice_siachen_into_india(data, name_keys):
    """Mutates the raw ne_50m_admin_0_countries.geojson feature list in place: extends India's
    ring through the Siachen Glacier hexagon's far side instead of cutting straight across its
    base, then drops the standalone Siachen Glacier feature so it isn't drawn a second time as
    a competing neutral wedge. No-ops (with a warning) if the source's structure has changed
    since this was written, rather than silently splicing something wrong."""
    feats = data["features"]
    india = next((f for f in feats if first_prop(f["properties"], name_keys) == SIACHEN_ABSORBED_BY), None)
    siachen = next((f for f in feats if first_prop(f["properties"], name_keys) == SIACHEN_COUNTRY_NAME), None)
    if india is None or siachen is None:
        print(f"  Siachen splice: '{SIACHEN_ABSORBED_BY}' or '{SIACHEN_COUNTRY_NAME}' "
              f"not found in source, skipping")
        return

    s_geom = siachen["geometry"]
    s_polys = s_geom["coordinates"] if s_geom["type"] == "MultiPolygon" else [s_geom["coordinates"]]
    hexagon = s_polys[0][0]
    tol = 1e-3

    def close(p, q):
        return abs(p[0] - q[0]) < tol and abs(p[1] - q[1]) < tol

    j0, j1 = SIACHEN_COUNTRY_JUNCTIONS
    h0 = next((i for i, p in enumerate(hexagon) if close(p, j0)), None)
    h1 = next((i for i, p in enumerate(hexagon) if close(p, j1)), None)
    if h0 is None or h1 is None:
        print("  Siachen splice: junction points not found on the hexagon, skipping")
        return
    far_side = hexagon[h0:h1 + 1] if h0 < h1 else hexagon[h1:h0 + 1][::-1]

    i_geom = india["geometry"]
    i_polys = i_geom["coordinates"] if i_geom["type"] == "MultiPolygon" else [i_geom["coordinates"]]
    for poly in i_polys:
        ring = poly[0]
        idx0 = next((i for i, p in enumerate(ring) if close(p, j0)), None)
        idx1 = next((i for i, p in enumerate(ring) if close(p, j1)), None)
        if idx0 is None or idx1 is None:
            continue
        lo, hi = (idx0, idx1) if idx0 < idx1 else (idx1, idx0)
        poly[0] = ring[:lo] + far_side + ring[hi + 1:]
        feats.remove(siachen)
        print(f"  Siachen splice: replaced India ring[{lo}:{hi+1}] ({hi - lo + 1} pts) with "
              f"the hexagon's far side ({len(far_side)} pts), dropped the standalone entity")
        return
    print("  Siachen splice: junction points not found on India's own ring, skipping")


SOURCES = [
    # (source file, output, name property, parent property, RDP tolerance in degrees,
    #  minimum ring bounding-box size to keep)
    ("ne_50m_admin_0_countries.geojson", "borders_countries.geojson",
     ("NAME_EN", "NAME", "ADMIN"), None, 0.02, 0.05),
    ("ne_10m_admin_1_states_provinces.geojson", "borders_states.geojson",
     ("name_en", "name"), "admin", 0.03, 0.05),
]

# India-specific override: a much higher-resolution source (1.44 M points across 40 states/UTs,
# vs. Natural Earth's much coarser admin-1 entries for the same 40 regions) replaces Natural
# Earth's India rows in borders_states.geojson entirely -- merged in by main(), not a separate
# SOURCES entry, because the app loads exactly one states file and this one needs a different
# (finer) tolerance: India is this project's region of interest, so it earns visibly better
# fidelity than the 0.03 deg world default, not just parity with it.
#
# The source file's coordinates are NOT WGS84 lon/lat despite being plain GeoJSON (no "crs"
# member, which per RFC 7946 is supposed to mean WGS84 -- it doesn't here). Values are in the
# millions (e.g. 4781266.86, 4372350.18): a *projected* CRS in metres. Confirmed by
# Shape_Area (7,837,275,699 for Andaman & Nicobar = 7,837 km2, matching its real ~8,249 km2
# area) and by reprojection sanity-check: EPSG:7755 (WGS 84 / India NSF LCC -- the standard
# projection for India's LGD/Survey-of-India boundary data, consistent with the source's
# State_LGD property) puts Andaman & Nicobar at 93.95E/6.93N and West Bengal at 88.03E/27.22N,
# both correct. RDP with a degrees-scaled epsilon against un-reprojected million-magnitude
# coordinates is a no-op in effect (measured: eps=1.0 *degree* only dropped one ring's point
# count by 35%, because 1.0 is negligible against values in the millions) -- reprojection has
# to happen before simplification, not after.
INDIA_SOURCE = Path("/home/sherya/Conflict_and_trend_Analysis/Geo_json/india_boundary.geojson")
INDIA_SOURCE_CRS = "EPSG:7755"
INDIA_EPS = 0.008       # ~900 m -- finer than the world default (0.03 deg / ~3.3 km)
INDIA_MIN_SPAN = 0.01

# The source's STATE property has real character-encoding corruption -- 'A' and 'I' come
# through as '>' and '|' in about half the names (e.g. "BIH>R", "CHAND|GARH"). Confirmed by
# inspecting every one of the 40 values; this is a fixed, exhaustive lookup, not a guessed
# substitution rule, since a rule risks over-correcting a name that legitimately contains
# those characters.
INDIA_NAME_FIX = {
    "ANDAMAN & NICOBAR": "Andaman & Nicobar",
    "ANDHRA PRADESH": "Andhra Pradesh",
    "ARUN>CHAL PRADESH": "Arunachal Pradesh",
    "ASSAM": "Assam",
    "BIH>R": "Bihar",
    "CHAND|GARH": "Chandigarh",
    "CHHAtT|SGARH": "Chhattisgarh",
    "D>DRA & NAGAR HAVELI & DAM>N & DIU": "Dadra & Nagar Haveli & Daman & Diu",
    "DELHI": "Delhi",
    "DISPUTED (MADHYA PRADESH & GUJAR>T)": "Disputed (Madhya Pradesh & Gujarat)",
    "DISPUTED (MADHYA PRADESH & R>JASTH>N)": "Disputed (Madhya Pradesh & Rajasthan)",
    "DISPUTED (R>JATH>N & GUJAR>T)": "Disputed (Rajasthan & Gujarat)",
    "DISPUTED (WEST BENGAL , BIH>R & JH>RKHAND)": "Disputed (West Bengal, Bihar & Jharkhand)",
    "GOA": "Goa",
    "GUJAR>T": "Gujarat",
    "HARY>NA": "Haryana",
    "HIM>CHAL PRADESH": "Himachal Pradesh",
    "JAMMU AND KASHM|R": "Jammu and Kashmir",
    "JH>RKHAND": "Jharkhand",
    "KARN>TAKA": "Karnataka",
    "KERALA": "Kerala",
    "LAD>KH": "Ladakh",
    "LAKSHADWEEP": "Lakshadweep",
    "MADHYA PRADESH": "Madhya Pradesh",
    "MAH>R>SHTRA": "Maharashtra",
    "MANIPUR": "Manipur",
    "MEGH>LAYA": "Meghalaya",
    "MIZORAM": "Mizoram",
    "N>G>LAND": "Nagaland",
    "ODISHA": "Odisha",
    "PUDUCHERRY": "Puducherry",
    "PUNJAB": "Punjab",
    "R>JASTH>N": "Rajasthan",
    "SIKKIM": "Sikkim",
    "TAMIL N>DU": "Tamil Nadu",
    "TELANG>NA": "Telangana",
    "TRIPURA": "Tripura",
    "UTTAR PRADESH": "Uttar Pradesh",
    "UTTAR>KHAND": "Uttarakhand",
    "WEST BENGAL": "West Bengal",
}


def rdp(pts, eps):
    """Ramer-Douglas-Peucker. Iterative, because a 40 MB file has rings deep enough to blow
    the recursion limit."""
    if len(pts) < 3:
        return pts
    keep = [False] * len(pts)
    keep[0] = keep[-1] = True
    stack = [(0, len(pts) - 1)]
    while stack:
        lo, hi = stack.pop()
        ax, ay = pts[lo]
        bx, by = pts[hi]
        dx, dy = bx - ax, by - ay
        norm = math.hypot(dx, dy)
        worst, wi = 0.0, -1
        for k in range(lo + 1, hi):
            px, py = pts[k]
            if norm == 0:
                d = math.hypot(px - ax, py - ay)
            else:
                d = abs(dy * px - dx * py + bx * ay - by * ax) / norm
            if d > worst:
                worst, wi = d, k
        if worst > eps and wi > 0:
            keep[wi] = True
            stack += [(lo, wi), (wi, hi)]
    return [p for p, k in zip(pts, keep) if k]


def ring_span(ring):
    xs = [p[0] for p in ring]
    ys = [p[1] for p in ring]
    return max(max(xs) - min(xs), max(ys) - min(ys))


def clean_ring(ring, eps, min_span, no_simplify=False):
    if ring_span(ring) < min_span:
        return None
    pts = [(round(x, 3), round(y, 3)) for x, y in ring]
    # NO_SIMPLIFY_NAMES: skip RDP entirely, keep every source vertex. Only rounding is
    # applied -- which is exactly what preserves the exact point-coincidence a shared border
    # with a neighboring polygon already has in the source data (see NO_SIMPLIFY_NAMES).
    out = pts if no_simplify else rdp(pts, eps)
    # RDP can collapse a ring below the 4 points a closed polygon needs.
    if len(out) < 4:
        return None
    if out[0] != out[-1]:
        out.append(out[0])
    return [[x, y] for x, y in out]


def clean_geometry(geom, eps, min_span, no_simplify=False):
    polys = geom["coordinates"] if geom["type"] == "MultiPolygon" else [geom["coordinates"]]
    out = []
    for poly in polys:
        rings = [r for r in (clean_ring(ring, eps, min_span, no_simplify) for ring in poly) if r]
        if rings:
            out.append(rings)
    if not out:
        return None
    return {"type": "MultiPolygon", "coordinates": out}


def first_prop(props, keys):
    for k in keys:
        v = props.get(k)
        if v:
            return v
    return "?"


def reproject_geometry(geom, transformer):
    """EPSG:7755 (metres) -> EPSG:4326 (lon/lat degrees), coordinate by coordinate. Must run
    before clean_geometry -- RDP's epsilon is in degrees and is meaningless against raw
    projected-metre values (see the INDIA_SOURCE_CRS comment above)."""
    polys = geom["coordinates"] if geom["type"] == "MultiPolygon" else [geom["coordinates"]]
    out_polys = []
    for poly in polys:
        out_poly = []
        for ring in poly:
            xs = [p[0] for p in ring]
            ys = [p[1] for p in ring]
            lons, lats = transformer.transform(xs, ys)
            out_poly.append(list(zip(lons, lats)))
        out_polys.append(out_poly)
    return {"type": "MultiPolygon", "coordinates": out_polys}


def build_india_features():
    """The higher-resolution India override -- simplified the same way as everything else,
    just at INDIA_EPS instead of the world admin-1 tolerance, with names corrected via
    INDIA_NAME_FIX. Returns a list of {"n", "p": "India"} features ready to replace Natural
    Earth's India rows in borders_states.geojson.

    CRS is auto-detected, not assumed: this exact file has shipped both as EPSG:7755 projected
    metres (values in the millions -- confirmed live, that version needed the reprojection
    below) and, later, already as WGS84 degrees (confirmed live too: coordinates landed
    correctly with NO transform applied, and applying the metres->degrees transform to
    already-degrees input silently produced nonsense near Madagascar). Neither version
    declares a "crs" member, so the only reliable signal is coordinate magnitude: WGS84 lon/lat
    never exceeds +-180/+-90, EPSG:7755 values are in the millions."""
    data = json.loads(INDIA_SOURCE.read_text())
    sample = data["features"][0]["geometry"]["coordinates"][0][0][0]
    needs_reproject = abs(sample[0]) > 180 or abs(sample[1]) > 90

    transformer = None
    if needs_reproject:
        if Transformer is None:
            print("  pyproj not installed -- skipping India override "
                  "(run: uv run --with pyproj python3 prepare_basemap.py)")
            return None
        transformer = Transformer.from_crs(INDIA_SOURCE_CRS, "EPSG:4326", always_xy=True)
        print(f"  India source is projected ({INDIA_SOURCE_CRS}) -- reprojecting")
    else:
        print("  India source is already WGS84 -- no reprojection needed")

    feats = []
    for f in data["features"]:
        raw_name = f["properties"].get("STATE", "?")
        name = INDIA_NAME_FIX.get(raw_name, raw_name)
        geom = reproject_geometry(f["geometry"], transformer) if needs_reproject else f["geometry"]
        geom = clean_geometry(geom, INDIA_EPS, INDIA_MIN_SPAN)
        if not geom:
            continue
        feats.append({"type": "Feature", "properties": {"n": name, "p": "India"},
                      "geometry": geom})
    return feats


def main():
    VENDOR.mkdir(parents=True, exist_ok=True)
    for src, dst, name_keys, parent_key, eps, min_span in SOURCES:
        path = VENDOR / src
        if not path.exists():
            print(f"downloading {src} …")
            urllib.request.urlretrieve(f"{BASE}/{src}", path)
        data = json.loads(path.read_text())
        if dst == "borders_countries.geojson":
            splice_siachen_into_india(data, name_keys)
        feats = []
        for f in data["features"]:
            name = first_prop(f["properties"], name_keys)
            no_simplify = name in NO_SIMPLIFY_NAMES
            geom = clean_geometry(f["geometry"], eps, min_span, no_simplify)
            if not geom:
                continue
            props = {"n": name}
            if parent_key:
                props["p"] = f["properties"].get(parent_key) or ""
            feats.append({"type": "Feature", "properties": props, "geometry": geom})

        if dst == "borders_states.geojson" and INDIA_SOURCE.exists():
            india_feats = build_india_features()
            if india_feats is not None:
                before = len(feats)
                feats = [f for f in feats
                         if f["properties"].get("p") != "India"
                         and (f["properties"].get("n"), f["properties"].get("p"))
                             not in REDUNDANT_WITH_INDIA]
                dropped = before - len(feats)
                feats += india_feats
                print(f"  India override: dropped {dropped} Natural Earth rows "
                      f"(incl. redundant Siachen sliver), added {len(india_feats)} "
                      f"from {INDIA_SOURCE.name}")

        out = VENDOR / dst
        out.write_text(json.dumps({"type": "FeatureCollection", "features": feats},
                                  separators=(",", ":")))
        print(f"{src} {path.stat().st_size/1e6:.1f} MB "
              f"-> {dst} {out.stat().st_size/1e6:.1f} MB, {len(feats)} features")


if __name__ == "__main__":
    main()
