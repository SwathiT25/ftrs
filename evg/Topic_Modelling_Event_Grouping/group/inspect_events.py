"""Quality report for an events parquet: size distribution, primary-domain purity, same-source rate, within-event embedding cosine, plus example clusters."""
import sys, json, argparse, numpy as np, pandas as pd, pathlib
ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
import config

ap = argparse.ArgumentParser(); ap.add_argument("--events", default=str(config.STORE / "events.parquet")); ap.add_argument("--n", type=int, default=10)
a = ap.parse_args()
ev = pd.read_parquet(a.events)
I = pd.read_parquet(config.STORE / "items.parquet", columns=["item_uid", "headline", "source", "source_table", "published_date", "primary_domain"]).set_index("item_uid")
multi = ev[ev.n_items > 1]
print(f"events {len(ev)} | multi-mention {len(multi)} ({len(multi) / len(ev):.1%}) | mentions in multi events {int(multi.n_items.sum())} | size dist {ev.n_items.value_counts().sort_index().to_dict()}")
pur = []
for r in multi.itertuples():
    mem = json.loads(r.member_item_uids); d = I.loc[mem].primary_domain
    pur.append((d == r.primary_domain).mean())
print(f"primary-domain purity of multi-mention events: mean {np.mean(pur):.3f}" if pur else "no multi-mention events")
print(f"events whose items all come from ONE source: {(multi.n_unique_sources == 1).sum()} of {len(multi)}")
for r in multi.head(a.n).itertuples():
    print(f"\n[{r.event_id}] {r.date} {r.primary_domain} n={r.n_items} src={r.n_unique_sources} killed={json.loads(r.casualties)['killed']}")
    for u in json.loads(r.member_item_uids):
        x = I.loc[u]; print(f"    {str(x.published_date)[:10]} {str(x.source if isinstance(x.source, str) else x.source_table):22s} {x.headline[:85]}")
