"""Record live AIS positions from the running server so a movement GIF can be drawn.

Usage: python tools/collect_ais_track.py [minutes] [interval_s]
Polls /api/v1/maritime/ais-live (which also keeps the AISStream listener alive) and appends
every NEW report (per vessel) to outputs/maritime/ais_tracks.jsonl.
"""
import json, sys, time, urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / "outputs/maritime/ais_tracks.jsonl"
URL = "http://localhost:8099/api/v1/maritime/ais-live"
minutes = float(sys.argv[1]) if len(sys.argv) > 1 else 10
interval = float(sys.argv[2]) if len(sys.argv) > 2 else 15
OUT.parent.mkdir(parents=True, exist_ok=True)
last = {}
end = time.time() + minutes * 60
n = 0
with OUT.open("a", encoding="utf-8") as f:
    while time.time() < end:
        try:
            d = json.load(urllib.request.urlopen(URL, timeout=20))
            now = time.time()
            for v in d.get("vessels", []):
                seen = int(now - v["age_s"])
                if last.get(v["mmsi"]) == seen:
                    continue
                last[v["mmsi"]] = seen
                f.write(json.dumps({"t": seen, "mmsi": v["mmsi"], "name": v["name"], "lat": v["lat"], "lon": v["lon"],
                                    "sog": v["sog"], "class": v["class"]}) + "\n"); n += 1
            f.flush()
            print(f"{time.strftime('%H:%M:%S')} vessels={d.get('total')} new_reports={n}", flush=True)
        except Exception as e:
            print("poll failed:", e, flush=True)
        time.sleep(interval)
