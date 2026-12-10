"""Builds geo/zones/asr.geojson (air safety / ATS routes) from official AIP publications.

Inputs (downloaded by the fetch scripts next to this file):
  in_routes_raw.json  India eAIP ENR 3.x (in_fetch.py, AIRAC 10/2026)
  us_routes.json      FAA ATS_Route feature service (us_fetch.py)
  lt3_*.txt, vt3.*.txt  pdftotext -layout of Turkey (DHMI) and Thailand (CAAT) AIP ENR 3 PDFs
Each route becomes one feature (id ASR:<iso2>:<designator>) with its source and the published route width.
"""
import json, math, re, statistics, sys
OUT = sys.argv[1]
JUMP_KM = 1500
COORD = re.compile(r"(\d{2})(\d{2})(\d{2}(?:\.\d+)?)\s*([NS])?\s*-?\s*(\d{3})(\d{2})(\d{2}(?:\.\d+)?)\s*([EW])")
DESIG = re.compile(r"^\s{0,3}([A-Z]{1,2}\d{1,3}[A-Z]?)(?:\s*\(.*\))?\s*$")


def hav(a, b):
    la1, lo1, la2, lo2 = map(math.radians, (a[0], a[1], b[0], b[1]))
    h = math.sin((la2 - la1) / 2) ** 2 + math.cos(la1) * math.cos(la2) * math.sin((lo2 - lo1) / 2) ** 2
    return 12742 * math.asin(math.sqrt(h))


def dd(d, m, s, h):
    v = int(d) + int(m) / 60 + float(s) / 3600
    return -v if h in ("S", "W") else v


def clean(points):
    out, dropped = [], 0
    for p in points:
        if out and p == out[-1]:
            continue
        if out and hav(out[-1], p) > JUMP_KM:
            dropped += 1
            continue
        out.append(p)
    return out, dropped


def feat(iso2, iso3, country, desig, name, coords, source, basis, width=None, extra=None, multi=False):
    props = {"id": f"ASR:{iso2}:{desig}", "layer": "ASR", "name": name, "zone": desig, "designator": desig, "country": country, "iso": iso3,
             "iso2": iso2, "source": source, "basis": basis, "width_nm": width}
    props.update(extra or {})
    geom = {"type": "MultiLineString", "coordinates": coords} if multi else {"type": "LineString", "coordinates": coords}
    return {"type": "Feature", "geometry": geom, "properties": props}


feats, report = [], {}

# ── India ────────────────────────────────────────────────────────────────────────────────────
raw = json.load(open("in_routes_raw.json"))
n_ok = n_drop = 0
seen = set()
for r in raw:
    if r.get("error"):
        continue
    m = re.search(r"ENR 3\.\d+(.+?)-en-GB", r["file"])
    desig = m.group(1).strip() if m else None
    if not desig:
        continue
    pts, dropped = clean([(la, lo) for la, lo in r["points"]])
    n_drop += dropped
    if len(pts) < 2:
        continue
    w = [int(x) for x in r.get("widths_nm") or []]
    label = next((b for a, b in r["designators"] if a == desig), None)
    sec = re.search(r"ENR (3\.\d+)", r["file"]).group(1)
    fid = desig
    while ("IN", fid) in seen:
        fid += "_2"
    seen.add(("IN", fid))
    feats.append(feat("IN", "IND", "India", fid, f"{desig} ({label})" if label else desig, [[round(lo, 4), round(la, 4)] for la, lo in pts],
                      f"AAI eAIP India (AIRAC 10/2026), ENR {sec}", "route centreline from the published significant-point coordinates",
                      statistics.median(w) if w else None, {"section": sec}))
    n_ok += 1
report["IN"] = {"routes": n_ok, "points_dropped_as_jumps": n_drop}

# ── United States (FAA) ─────────────────────────────────────────────────────────────────────
us = json.load(open("us_routes.json"))
n = 0
for f in us["features"]:
    p = f["properties"]
    if not p.get("ident"):
        continue
    n += 1
    feats.append(feat("US", "USA", "United States", f"{p['ident']}" + (f"_{p['type_code']}" if p.get("type_code") and False else ""),
                      p["ident"], f["geometry"]["coordinates"], "FAA Aeronautical Information Services, ATS_Route (NASR)",
                      "route centreline from FAA data (public domain)", None, {"route_type": p.get("type_code"), "level": p.get("level")}, multi=True))
dup = {}
for f in feats:
    if f["properties"]["iso2"] == "US":
        dup.setdefault(f["properties"]["id"], []).append(f)
for k, v in dup.items():
    if len(v) > 1:
        for i, f in enumerate(v):
            f["properties"]["id"] = f"{k}#{f['properties'].get('route_type') or ''}{i}"
report["US"] = {"routes": n}


# ── PDF-based AIPs ──────────────────────────────────────────────────────────────────────────
def parse_pdf(paths, iso2, iso3, country, source):
    routes, order = {}, []
    for path, sec in paths:
        cur = None
        for line in open(path, encoding="utf-8", errors="replace"):
            m = DESIG.match(line)
            if m and not COORD.search(line):
                cur = m.group(1)
                if cur not in routes:
                    routes[cur] = {"pts": [], "sec": sec}
                    order.append(cur)
                continue
            if cur is None:
                continue
            for c in COORD.finditer(line):
                if c.start() > 45:
                    continue                      # remarks column
                h1, h2 = c.group(4) or "N", c.group(8)
                routes[cur]["pts"].append((round(dd(c[1], c[2], c[3], h1), 5), round(dd(c[5], c[6], c[7], h2), 5)))
    out, drops = [], 0
    for d in order:
        pts, dropped = clean(routes[d]["pts"])
        drops += dropped
        if len(pts) >= 2:
            out.append(feat(iso2, iso3, country, d, d, [[round(lo, 4), round(la, 4)] for la, lo in pts], source,
                            "route centreline from the published significant-point coordinates", None, {"section": routes[d]["sec"]}))
    report[iso2] = {"routes": len(out), "points_dropped_as_jumps": drops}
    return out


feats += parse_pdf([("lt31.txt", "3.1"), ("lt3_2.txt", "3.2")], "TR", "TUR", "Türkiye", "DHMI AIP Türkiye (27 Nov 2025 edition), ENR 3.1/3.2")
feats += parse_pdf([("vt3.1.txt", "3.1")], "TH", "THA", "Thailand", "CAAT AIP Thailand (AIRAC 01 Oct 2026), ENR 3.1")
json.dump({"type": "FeatureCollection", "features": feats}, open(OUT, "w"), separators=(",", ":"))
print(json.dumps(report), len(feats))
