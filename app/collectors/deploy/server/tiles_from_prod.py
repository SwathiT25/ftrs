#!/usr/bin/env python3
"""Make our tile server look exactly like production's (.241:8091 TileServer GL): the same two styles
("GEOINT Dark Matter" and "OpenStreetMap Carto", 8 world regions + the India boundary), the same sprites,
fonts and boundary file, served from OUR copies and the NAS mbtiles (read-only). Production is only read (HTTP GET).

    python3 tiles_from_prod.py <TILES_DIR> [prod_base]     # prod_base default http://10.10.180.241:8091

Writes <TILES_DIR>/config.json, styles/<id>/{style.json,sprite*}, files/india_boundary.geojson, fonts/<stack>/*.pbf.
The previous folder content is kept in <TILES_DIR>/_before-<date>/. Then: docker restart fc-tiles-tiles-1.
Chaisvr 08/12/2026: TILES_SKIP=central-america TILES_LAYERS_FROM=<TILES_DIR>/_prod_raw (production's newer style files).
"""
import json, os, re, shutil, sys, time, urllib.parse, urllib.request

TILES = os.path.abspath(sys.argv[1])
PROD = (sys.argv[2] if len(sys.argv) > 2 else "http://10.10.180.241:8091").rstrip("/")
STYLES = ["dark-preview", "basic-preview"]
# Regions to leave out (comma list), e.g. TILES_SKIP=central-america when the NAS cannot open that file: TileServer GL
# refuses to start if ANY mbtiles of the config is missing, so one unreadable region would take the whole map down.
SKIP = {s for s in os.environ.get("TILES_SKIP", "").split(",") if s}
MBTILES_DIR = "/nas/Common_Team/OSM Tiles/mbtiles"   # inside the tiles container (NAS volume, read-only)
# Production's SERVED styles can lag behind its style files (08/12/2026: the files had English-first label fallbacks the server
# did not serve yet). TILES_LAYERS_FROM=<dir with production's raw style.json + dark-style.json> takes the layers from those
# files instead (sources, sprite and glyphs still come from the served style, rewritten to ours).
LAYERS_FROM = os.environ.get("TILES_LAYERS_FROM", "")
RAW_NAME = {"basic-preview": "style.json", "dark-preview": "dark-style.json"}   # names in production's config.json


def get(url, binary=True):
    with urllib.request.urlopen(url, timeout=60) as r:
        b = r.read()
    return b if binary else b.decode()


def save(path, data):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "wb") as f:
        f.write(data)


stamp = time.strftime("%Y%m%d-%H%M")
backup = os.path.join(TILES, f"_before-{stamp}")
os.makedirs(backup)
for name in ("config.json", "styles", "files", "fonts"):
    p = os.path.join(TILES, name)
    if os.path.exists(p):
        shutil.move(p, os.path.join(backup, name))
print("backup:", backup)

regions, fonts = set(), set()
for sid in STYLES:
    style = json.loads(get(f"{PROD}/styles/{sid}/style.json", False))
    dropped = {n for n, s in style["sources"].items()
               if any(s.get("url", "").endswith(f"/data/{r}.json") for r in SKIP)}
    for n in dropped:
        del style["sources"][n]
    style["layers"] = [l for l in style["layers"] if l.get("source") not in dropped]
    if dropped:
        print(f"  {sid}: left out {sorted(dropped)}")
    for name, src in style["sources"].items():
        url = src.get("url", "")
        m = re.match(r"https?://[^/]+/data/([A-Za-z0-9_-]+)\.json$", url)
        if m:
            regions.add(m.group(1))
            src["url"] = "mbtiles://{%s}" % m.group(1)
        data = src.get("data")
        if isinstance(data, str) and "/files/" in data:
            fname = data.rsplit("/files/", 1)[1]
            save(os.path.join(TILES, "files", fname), get(data))
            src["data"] = "file://" + fname
    for scale in ("", "@2x"):
        for ext in ("json", "png"):
            save(os.path.join(TILES, "styles", sid, f"sprite{scale}.{ext}"), get(f"{PROD}/styles/{sid}/sprite{scale}.{ext}"))
    if LAYERS_FROM:
        raw = json.load(open(os.path.join(LAYERS_FROM, RAW_NAME[sid]), encoding="utf-8"))
        style["layers"] = [l for l in raw["layers"] if l.get("source") is None or l["source"] in style["sources"]]
        print(f"  {sid}: layers from {RAW_NAME[sid]} ({len(style['layers'])})")
    style["sprite"] = "{styleJsonFolder}/sprite"
    style["glyphs"] = "{fontstack}/{range}.pbf"
    save(os.path.join(TILES, "styles", sid, "style.json"), json.dumps(style).encode())
    print(f"style {sid}: {style.get('name')!r}, {len(style['layers'])} layers")

for font in json.loads(get(f"{PROD}/fonts.json", False)):
    for start in range(0, 65536, 256):
        rng = f"{start}-{start + 255}"
        save(os.path.join(TILES, "fonts", font, f"{rng}.pbf"),
             get(f"{PROD}/fonts/{urllib.parse.quote(font)}/{rng}.pbf"))
    print("font", font)

config = {
    "options": {
        "paths": {"root": "", "styles": "/cfg/styles", "sprites": "/cfg/styles", "fonts": "/cfg/fonts",
                  "files": "/cfg/files", "mbtiles": MBTILES_DIR},
        "serveAllFonts": True, "serveStaticMaps": False, "maxSize": 1024,
    },
    "styles": {sid: {"style": f"{sid}/style.json", "tilejson": {"bounds": [-180, -85, 180, 85]}} for sid in STYLES},
    "data": {r: {"mbtiles": f"{r}.mbtiles"} for r in sorted(regions)},
}
save(os.path.join(TILES, "config.json"), json.dumps(config, indent=1).encode())
print("regions:", ", ".join(sorted(regions)))
