"""Build our TileServer GL config: asia.mbtiles from the NAS (read-only), styles basic-preview + a dark-preview made from it
(lightness inverted), the same style ids the app already asks for (/adsb-tiles/styles/<id>/z/x/y.png)."""
import colorsys, copy, json, re, sys
root = sys.argv[1]
base = json.load(open(f"{root}/styles/basic-preview/style.json"))
base["sources"]["openmaptiles"]["url"] = "mbtiles://{asia}"
json.dump(base, open(f"{root}/styles/basic-preview/style.json", "w"))

def parse(c):
    c = c.strip()
    m = re.fullmatch(r"#([0-9a-fA-F]{3}|[0-9a-fA-F]{6})", c)
    if m:
        h = m.group(1); h = "".join(x * 2 for x in h) if len(h) == 3 else h
        return [int(h[i:i + 2], 16) / 255 for i in (0, 2, 4)] + [1.0]
    m = re.fullmatch(r"rgba?\(([^)]*)\)", c)
    if m:
        p = [float(x) for x in m.group(1).split(",")]
        return [p[0] / 255, p[1] / 255, p[2] / 255, p[3] if len(p) > 3 else 1.0]
    m = re.fullmatch(r"hsla?\(([^)]*)\)", c)
    if m:
        p = [x.strip().rstrip("%") for x in m.group(1).split(",")]
        r, g, b = colorsys.hls_to_rgb(float(p[0]) / 360, float(p[2]) / 100, float(p[1]) / 100)
        return [r, g, b, float(p[3]) if len(p) > 3 else 1.0]
    return None

def dark(c):
    v = parse(c)
    if v is None:
        return c
    h, l, s = colorsys.rgb_to_hls(*v[:3])
    l = 0.08 + (1 - l) * 0.55          # light land -> dark, dark text -> light
    r, g, b = colorsys.hls_to_rgb(h, l, s * 0.6)
    return f"rgba({round(r*255)},{round(g*255)},{round(b*255)},{v[3]:g})"

def walk(x):
    if isinstance(x, str):
        return dark(x)
    if isinstance(x, list):
        return [walk(i) for i in x]
    if isinstance(x, dict):
        return {k: walk(v) for k, v in x.items()}
    return x

d = copy.deepcopy(base); d["name"] = "Dark preview (from basic, Fortress V.2)"
for layer in d["layers"]:
    for k, v in list(layer.get("paint", {}).items()):
        if "color" in k:
            layer["paint"][k] = walk(v)
import os; os.makedirs(f"{root}/styles/dark-preview", exist_ok=True)
json.dump(d, open(f"{root}/styles/dark-preview/style.json", "w"))
cfg = {"options": {"paths": {"root": "", "styles": "/cfg/styles", "fonts": "/usr/src/app/node_modules/tileserver-gl-styles/fonts",
                             "mbtiles": "/nas/Common_Team/OSM Tiles/mbtiles"},
                   "serveAllFonts": True, "serveStaticMaps": False, "maxSize": 1024},
       "styles": {"basic-preview": {"style": "basic-preview/style.json", "tilejson": {"bounds": [-180, -85, 180, 85]}},
                  "dark-preview": {"style": "dark-preview/style.json", "tilejson": {"bounds": [-180, -85, 180, 85]}}},
       "data": {"asia": {"mbtiles": "asia.mbtiles"}}}
json.dump(cfg, open(f"{root}/config.json", "w"), indent=1)
print("config + 2 styles written")
