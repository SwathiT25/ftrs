"""Standalone embedding step (lean RAM): python -m group.emb_cli [items.parquet] -> fills store/group_emb_hs.npz for every item that has a primary domain."""
import sys, pathlib
import pandas as pd
ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
import config
from group.emb import embed_hs, hs_text

src = sys.argv[1] if len(sys.argv) > 1 else str(config.STORE / "items.parquet")
I = pd.read_parquet(src, columns=["item_uid", "headline", "event_summary", "primary_domain"])
I = I[I.primary_domain.notna()]
E = embed_hs(I.item_uid.tolist(), [hs_text(h, s) for h, s in zip(I.headline, I.event_summary)])
print("embedded", E.shape)
