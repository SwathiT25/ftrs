#!/usr/bin/env python3
"""Live RSS-flatness check for the API. Hits read-only endpoints SEQUENTIALLY for several rounds and fails if the
server's RSS keeps growing. Deliberately low-impact (no parallel load) - run it against a test instance, never prod:

    PYTHONPATH=service systemd-run --user --scope -p MemoryMax=6G -p MemoryHigh=4500M \
        common_venv/bin/uvicorn jpss_live.api:app --host 127.0.0.1 --port 8199 &
    python3 tools/rss_flat_check.py --base http://127.0.0.1:8199 --pid <uvicorn pid> --rounds 6 --max-growth-mb 150
"""
import argparse
import json
import sys
import urllib.request


def rss_mb(pid):
    for line in open(f"/proc/{pid}/status"):
        if line.startswith("VmRSS"):
            return int(line.split()[1]) / 1024


def get(base, path, body=None):
    req = urllib.request.Request(base + path, data=json.dumps(body).encode() if body is not None else None,
                                 headers={"Content-Type": "application/json"}, method="POST" if body is not None else "GET")
    try:
        urllib.request.urlopen(req, timeout=300).read()
    except Exception:
        pass  # 4xx for a missing night is fine; we only watch memory


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--base", default="http://127.0.0.1:8199")
    ap.add_argument("--pid", type=int, required=True)
    ap.add_argument("--rounds", type=int, default=6)
    ap.add_argument("--max-growth-mb", type=float, default=150.0, help="allowed RSS growth between round 2 and the last round")
    a = ap.parse_args()
    box = {"geometry": {"type": "Polygon", "coordinates": [[[77.2, 28.6], [77.38, 28.6], [77.38, 28.78], [77.2, 28.78], [77.2, 28.6]]]}}
    paths = ["/table", "/analysis/map", "/analysis/summary", "/api/v1/maritime/mpa", "/api/download/status"]
    series = []
    for r in range(a.rounds):
        for p in paths:
            get(a.base, p)
        get(a.base, "/api/v1/aoi/intensity-timeline", box)
        series.append(rss_mb(a.pid))
        print(f"round {r + 1}: rss {series[-1]:.0f} MB", flush=True)
    growth = series[-1] - series[1]
    print(f"growth round2 -> round{a.rounds}: {growth:+.0f} MB (limit {a.max_growth_mb:.0f})")
    sys.exit(0 if growth <= a.max_growth_mb else 1)


if __name__ == "__main__":
    main()
