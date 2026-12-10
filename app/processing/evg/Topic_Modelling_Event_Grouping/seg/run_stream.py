"""Run the T1 segmenter over the demo stream -> store/stream_items_seg.parquet
(item_uid, article_id, item_id, ranges, text, headline, seg_conf, needs_gemma_seg). Device: auto (GPU if >=5 GB free else CPU, 4 threads).
headline = first non-empty line/unit of the item (or article title for item 1); needs_gemma_seg = article confidence < conf_thr (route to Gemma stage 1)."""
import os
os.environ.setdefault("OMP_NUM_THREADS", "4"); os.environ.setdefault("MKL_NUM_THREADS", "4"); os.environ["TOKENIZERS_PARALLELISM"] = "false"
import sys, json, pathlib, time
import pandas as pd, torch
torch.set_num_threads(4)
sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))
import config
from seg.predict import Segmenter, prepare_units

seg = Segmenter(device=os.environ.get("SEG_DEVICE", "auto")); print("device", seg.device, flush=True)
S = pd.read_parquet(config.STORE / "stream_articles.parquet", columns=["article_id", "title", "text", "published_date", "source"])
rows, t0 = [], time.time()
for k, a in enumerate(S.itertuples()):
    prepared, units = prepare_units(a.text or "")
    if not units:
        continue
    r = seg.predict(units)
    for j, it in enumerate(r["items"], 1):
        us = [units[u - 1] for s, e in it["ranges"] for u in range(s, e + 1)]
        text = " ".join(u["text"] for u in us)
        head = (a.title if j == 1 and a.title else us[0]["text"])[:200].lstrip("# ").strip()
        rows.append({"item_uid": f"{a.article_id}#{j}", "article_id": a.article_id, "item_id": j, "ranges": json.dumps(it["ranges"]), "text": text,
                     "headline": head, "seg_conf": round(it["confidence"], 4), "needs_gemma_seg": bool(r["low_confidence"]),
                     "published_date": a.published_date, "source": a.source})
    if (k + 1) % 50 == 0:
        print(f"{k+1}/{len(S)} articles, {len(rows)} items, {time.time()-t0:.0f}s", flush=True)
df = pd.DataFrame(rows); df.to_parquet(config.STORE / "stream_items_seg.parquet", index=False)
print("items", len(df), "articles", df.article_id.nunique(), "needs_gemma_seg", int(df.groupby("article_id").needs_gemma_seg.first().sum()), "multi-item articles", int((df.groupby("article_id").size() > 1).sum()))
