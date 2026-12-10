"""Smoke test: lanes -> per-article stages on a small real sample (Gemma flag via env EVG_GEMMA=1)."""
import json, os, sys, time
from datetime import datetime, timezone
from pathlib import Path
HERE = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(HERE))
import pandas as pd
import lanes, stages

ws = datetime(2026, 11, 17, 18, tzinfo=timezone.utc)
parts = []
for ls, t0, t1, cap in [(("gdelt",), datetime(2026,11,24,17,0), datetime(2026,11,24,17,30), 25),
                        (("trusted",), datetime(2026,11,24,18,0), datetime(2026,11,24,18,40), 25),
                        (("satp",), datetime(2026,11,24,23,0), datetime(2026,11,25,2,0), 25)]:
    A, D, st = lanes.fetch_slice(ls, t0, t1, cap_per_lane=cap, window_start=ws)
    parts.append(A)
A = pd.concat(parts, ignore_index=True)
print("articles", len(A), A.lane.value_counts().to_dict(), flush=True)
out = HERE / "state" / "smoke1"
t = time.time()
r = stages.process_articles(A, out, use_gemma=os.environ.get("EVG_GEMMA") == "1", use_hybrid=True)
X = r["X"]
print(f"TOTAL {time.time()-t:.0f}s | items {len(X)} | zones {X.zone.value_counts().to_dict()}")
print("timing:", json.dumps(r["timing"], default=str))
print("notes:", r["notes"])
print("with frame:", int(X.frame.notna().sum()), "| is_event:", int(X.is_event.sum()), "| emb", r["E"].shape)
lane = A.set_index("article_id").lane
X["lane"] = X.article_id.map(lane)
print(X.groupby("lane").agg(items=("item_uid", "size"), is_event=("is_event", "sum")).to_dict())
