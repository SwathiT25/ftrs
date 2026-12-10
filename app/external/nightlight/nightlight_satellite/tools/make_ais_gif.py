"""Draw an animated GIF of real recorded AIS ship movement (outputs/maritime/ais_tracks.jsonl).

Positions between two real reports are linearly interpolated so motion looks smooth; trails
show the real report points. The map auto-zooms to where most ships are.
Usage: python tools/make_ais_gif.py [out.gif]
"""
import json, math, sys
from collections import defaultdict
from pathlib import Path
import numpy as np
from PIL import Image, ImageDraw, ImageFont
from shapely.geometry import box, shape

ROOT = Path(__file__).resolve().parents[1]
TRACKS = ROOT / "outputs/maritime/ais_tracks.jsonl"
OUT = Path(sys.argv[1]) if len(sys.argv) > 1 else ROOT / "frontend/assets/ais_movement.gif"
W, H = 880, 620
STEP_S, FRAME_MS, TRAIL_S = 5, 90, 240
COLORS = {"fishing": "#22c55e", "cargo": "#38bdf8", "tanker": "#f97316", "passenger": "#a78bfa", "tug": "#eab308", "other": "#94a3b8", "unknown": "#e2e8f0"}

rows = [json.loads(x) for x in TRACKS.read_text().splitlines() if x.strip()]
tracks = defaultdict(list)
for r in rows:
    tracks[r["mmsi"]].append(r)
for v in tracks.values():
    v.sort(key=lambda r: r["t"])
t0 = min(r["t"] for r in rows); t1 = max(r["t"] for r in rows)
moving = {m: v for m, v in tracks.items() if len(v) >= 2}
if not moving or t1 - t0 < 60:
    sys.exit("Not enough recorded movement yet (need ships with 2+ reports over a few minutes)")

# zoom to where the moving ships are
la = np.array([r["lat"] for v in moving.values() for r in v]); lo = np.array([r["lon"] for v in moving.values() for r in v])
s, n = np.percentile(la, [4, 96]); w, e = np.percentile(lo, [4, 96])
cy, cx = (s + n) / 2, (w + e) / 2
kx = math.cos(math.radians(cy))
half_h = max((n - s) / 2 * 1.25, 0.15); half_w = max((e - w) / 2 * 1.25, 0.15 / kx)
aspect = W / H
if half_w * kx / half_h < aspect: half_w = half_h * aspect / kx
else: half_h = half_w * kx / aspect
S, N, Wd, E = cy - half_h, cy + half_h, cx - half_w, cx + half_w
px = lambda lon: (lon - Wd) / (E - Wd) * W
py = lambda lat: (N - lat) / (N - S) * H

land = []
view = box(Wd, S, E, N)
for f in json.loads((ROOT / "frontend/assets/world-administrative-boundaries.geojson").read_text())["features"]:
    g = shape(f["geometry"])
    if g.intersects(view):
        g = g.intersection(view)
        for p in (g.geoms if hasattr(g, "geoms") else [g]):
            if p.geom_type == "Polygon" and not p.is_empty:
                land.append([(px(x), py(y)) for x, y in p.exterior.coords])

font = ImageFont.load_default()
def pos_at(v, t):
    if t <= v[0]["t"]: return None
    if t >= v[-1]["t"]: return v[-1]["lat"], v[-1]["lon"]
    for a, b in zip(v, v[1:]):
        if a["t"] <= t <= b["t"]:
            k = (t - a["t"]) / max(b["t"] - a["t"], 1)
            return a["lat"] + k * (b["lat"] - a["lat"]), a["lon"] + k * (b["lon"] - a["lon"])

frames = []
for t in range(int(t0), int(t1) + 1, STEP_S):
    im = Image.new("RGB", (W, H), "#0b1220"); d = ImageDraw.Draw(im)
    for poly in land: d.polygon(poly, fill="#1f2937", outline="#334155")
    for i in range(1, 5):
        d.line([(W * i / 5, 0), (W * i / 5, H)], fill="#111c2e"); d.line([(0, H * i / 5), (W, H * i / 5)], fill="#111c2e")
    live = 0
    for v in tracks.values():
        p = pos_at(v, t)
        if not p: continue
        col = COLORS.get(v[-1]["class"], "#e2e8f0")
        pts = [(px(r["lon"]), py(r["lat"])) for r in v if t - TRAIL_S <= r["t"] <= t]
        if len(pts) >= 2: d.line(pts, fill="#475569", width=1)
        x, y = px(p[1]), py(p[0])
        if 0 <= x < W and 0 <= y < H:
            d.ellipse([x - 3.5, y - 3.5, x + 3.5, y + 3.5], fill=col, outline="#0b1220"); live += 1
    d.rectangle([0, 0, W, 26], fill="#0b1220")
    d.text((10, 8), f"LIVE AIS SHIP MOVEMENT  ·  {Wd:.2f}-{E:.2f}E  {S:.2f}-{N:.2f}N", fill="#e2e8f0", font=font)
    clock = __import__("time").strftime("%H:%M:%S UTC", __import__("time").gmtime(t))
    d.text((W - 300, 8), f"{clock}  ·  {live} ships  ·  {int((t1 - t0) / (len(range(int(t0), int(t1) + 1, STEP_S)) * FRAME_MS / 1000))}x speed", fill="#fbbf24", font=font)
    d.text((10, H - 14), "Source: AISStream (terrestrial AIS) · real reports, positions between reports interpolated", fill="#94a3b8", font=font)
    frames.append(im.quantize(colors=64, method=Image.MEDIANCUT, dither=Image.NONE))
OUT.parent.mkdir(parents=True, exist_ok=True)
frames[0].save(OUT, save_all=True, append_images=frames[1:], duration=FRAME_MS, loop=0, optimize=True, disposal=2)
print(f"{OUT}  {len(frames)} frames  {OUT.stat().st_size // 1024} KB  ships={len(moving)}  span={int(t1 - t0)}s  region=({Wd:.2f},{S:.2f},{E:.2f},{N:.2f})")
