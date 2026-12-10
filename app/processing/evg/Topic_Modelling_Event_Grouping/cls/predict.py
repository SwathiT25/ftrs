"""T2 inference: item embeddings -> primary path, secondary paths (evidence-gated), D00 three-zone decision. Used by the daily runner and by the evaluation."""
import sys, json, pathlib
import numpy as np, pandas as pd, torch
sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))
import config
from cls import heads as H, catheads as CH, evidence as EV, veto as VT, legacy as LG

GATE_HI, GATE_LO = 0.95, 0.10          # auto-D00 if score >= HI and no security veto; auto in-scope if <= LO; else review (Gemma)
SEC_TAU, SEC_EVID, SEC_TAU_U = 0.30, 0.25, 0.40
MAX_SECONDARY = 2


class T2:
    def __init__(self, nets_path=None, cat_path=None):
        S = config.STORE
        self.nets = EV.load_nets(nets_path or S / "t2_final_nets.pt")
        leg_meta = np.load(config.LEGACY_NPZ, allow_pickle=True)
        self.cats = [str(c) for c in leg_meta["cats"]]; self.subs = [str(s) for s in leg_meta["subs"]]
        z = torch.load(cat_path or S / "t2_cat_net.pt", map_location=H.DEV)
        self.cat = CH.CatNet(np.zeros(1024, np.float32), np.ones(1024, np.float32), len(self.cats), len(self.subs)).to(H.DEV); self.cat.load_state_dict(z); self.cat.eval()
        keep = np.load(S / "legacy_keep.npz")["keep"]; y_sub = leg_meta["y_sub"].astype(int)
        cnt = np.bincount(y_sub[keep], minlength=len(self.subs)); self.sub_ok = cnt >= CH.MIN_SUB

    def predict(self, items, E, unit_embs=None):
        """items: DataFrame with headline, text; E: [n,1024] item embeddings; unit_embs: optional list (len n) of [k_i,1024] unit embeddings of each item's units (for the evidence gate)."""
        P = [H.predict(n, E) for n in self.nets]
        ens = {k: np.mean([p[k] for p in P], 0) for k in ("prim", "mem", "gate", "topic")}
        n = len(E)
        score = (ens["gate"] + ens["prim"][:, 0]) / 2
        prim_in = 1 + ens["prim"][:, 1:].argmax(1)                        # best in-scope domain
        prim_idx = np.where(ens["prim"].argmax(1) == 0, 0, ens["prim"].argmax(1))
        vet = [VT.veto(t, h) for h, t in zip(items.headline, items.text)]
        zone = np.where((score >= GATE_HI) & ~np.array([v[0] for v in vet]), "auto_d00", np.where(score <= GATE_LO, "in_scope", "review"))
        # provisional primary: D00 only when auto_d00; review items keep the best in-scope domain as a suggestion
        prim = np.where(zone == "auto_d00", 0, np.where(prim_idx == 0, prim_in, prim_idx))
        tidx, tconf = H.best_topic(ens, np.where(prim == 0, 0, prim))
        cidx, ccf, sidx, scf = CH.predict(self.cat, E, tidx, self.cats, self.subs)
        rows = []
        for i in range(n):
            d = H.DOMS[prim[i]]
            sub = self.subs[sidx[i]] if (self.sub_ok[sidx[i]] and scf[i] >= 0.5) else None
            paths = []
            if d != "D00":
                es = np.zeros(9)
                if unit_embs is not None and unit_embs[i] is not None and len(unit_embs[i]):
                    m = EV.unit_mem(self.nets, unit_embs[i]); es = (m >= SEC_TAU_U).mean(0)
                cand = [(ens["mem"][i, k - 1], k) for k in range(1, 10) if k != prim[i] and ens["mem"][i, k - 1] >= SEC_TAU and (unit_embs is None or es[k - 1] >= SEC_EVID)]
                for p, k in sorted(cand, reverse=True)[:MAX_SECONDARY]:
                    t2, tc2 = H.best_topic({"topic": ens["topic"][i:i + 1]}, np.array([k]))
                    c2, cc2, s2, sc2 = CH.predict(self.cat, E[i:i + 1], t2, self.cats, self.subs)
                    paths.append({"domain": H.DOMS[k], "topic_id": H.TOP[t2[0]], "category_id": self.cats[c2[0]], "prob": round(float(p), 3), "evidence_share": round(float(es[k - 1]), 3), "role": "secondary"})
            rows.append({"primary_domain": d, "primary_prob": float(ens["prim"][i, prim[i]]), "topic_id": H.TOP[tidx[i]], "topic_conf": float(tconf[i]), "category_id": self.cats[cidx[i]],
                         "category_conf": float(ccf[i]), "subtopic_id": sub, "gate_score": float(score[i]), "zone": zone[i], "veto": ",".join(vet[i][1]), "secondary": json.dumps(paths)})
        return pd.DataFrame(rows)
