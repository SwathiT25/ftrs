"""Evidence-share gate: apply the membership head to each unit's BGE-M3 vector; a domain's evidence share = fraction of the item's units whose membership prob >= tau_u."""
import sys, json, pathlib
import numpy as np, pandas as pd, torch
sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))
import config
from cls import heads as H


def load_nets(path):
    sds = torch.load(path, map_location=H.DEV)
    nets = []
    for sd in sds:
        n = H.Heads(np.zeros(1024, np.float32), np.ones(1024, np.float32)).to(H.DEV)
        n.load_state_dict(sd); nets.append(n.eval())
    return nets


class UnitIndex:
    def __init__(self):
        S = config.STORE
        self.E = np.load(S / "emb_units.npy").astype(np.float32)
        idx = pd.read_parquet(S / "emb_units_index.parquet")
        self.row = {(a, int(u)): i for i, (a, u) in enumerate(zip(idx.article_id, idx.unit_id))}

    def item_rows(self, article_id, ranges):
        return [self.row[(article_id, u)] for s, e in ranges for u in range(s, e + 1) if (article_id, u) in self.row]


def unit_mem(nets, X):
    P = [H.predict(n, X)["mem"] for n in nets]
    return np.mean(P, 0)


def evidence_share(UI, nets, article_id, ranges, tau_u=0.5):
    rows = UI.item_rows(article_id, ranges)
    if not rows:
        return np.zeros(9), 0
    m = unit_mem(nets, UI.E[rows])
    return (m >= tau_u).mean(0), len(rows)
