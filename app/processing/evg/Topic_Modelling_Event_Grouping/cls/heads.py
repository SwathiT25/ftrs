"""T2: classifier heads on frozen BGE-M3 item embeddings.
 - primary : softmax D00..D09, soft targets = Gemma primary-vote distribution
 - member  : sigmoid D01..D09 (multi-label), soft targets = fraction of Gemma samples that carried the domain (primary or additional)
 - gate    : binary D00 (out of scope) vs in-scope; HuffPost lifestyle headlines added as extra low-weight D00 positives
 - topic   : 38-way logits, masked per domain (a path for domain d only competes among the topics of d); trained on every (item, domain, topic) tag
Everything is trained at ITEM level on the latest-approach labels."""
import json, os, sys, pathlib
import numpy as np, pandas as pd, torch, torch.nn as nn, torch.nn.functional as F
sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))
import config

NODES = json.loads(config.TAXONOMY.read_text())["nodes"]
TOP = sorted(k for k, v in NODES.items() if v["tier"] == "topic")                # 38 topics (D00.T01 included)
TOP_DOM = [t.split(".")[0] for t in TOP]
DOMS = config.DOMAINS                                                            # D00..D09
D_IDX = {d: i for i, d in enumerate(DOMS)}
T_IDX = {t: i for i, t in enumerate(TOP)}
MASK = torch.tensor([[TOP_DOM[t] == d for t in range(len(TOP))] for d in DOMS])  # [10, 38]
DEV = os.environ.get("T2_DEVICE") or ("cuda" if torch.cuda.is_available() else "cpu")      # T2_DEVICE overrides; a CPU-only client server falls back to cpu
TIER_W = {"A": 1.0, "B": 0.5, "C": 0.25}


def labels(I):
    """I: items dataframe -> dict of numpy arrays (aligned with I rows)."""
    n = len(I)
    prim = np.zeros((n, 10), np.float32); mem = np.zeros((n, 9), np.float32)
    rows = []                                                                    # (item, domain_idx, topic_idx, weight)
    for i, r in enumerate(I.itertuples()):
        votes = json.loads(r.domain_votes or "{}"); tot = sum(votes.values())
        if tot:
            for d, c in votes.items():
                prim[i, D_IDX[d]] = c / tot
        else:
            prim[i, D_IDX[r.primary_domain]] = 1.0
        doms = json.loads(r.domains or "[]")
        nok = max(tot, 1)
        for d in doms:
            dm = d["domain"]
            if dm != "D00":
                mem[i, D_IDX[dm] - 1] = min(1.0, d.get("samples", nok) / nok)
            if dm != "D00" and d.get("topic_id") in T_IDX:
                rows.append((i, D_IDX[dm], T_IDX[d["topic_id"]], 1.0 if d["role"] == "primary" else 0.5))
    return {"prim": prim, "mem": mem, "topic_rows": np.array(rows, dtype=np.float64).reshape(-1, 4),
            "d00": (I.primary_domain == "D00").values.astype(np.float32), "w": I.tier.map(TIER_W).values.astype(np.float32)}


class Heads(nn.Module):
    def __init__(self, mu, sd, hid=768, drop=0.25):
        super().__init__()
        self.register_buffer("mu", torch.tensor(mu)); self.register_buffer("sd", torch.tensor(sd))
        self.trunk = nn.Sequential(nn.Linear(1024, hid), nn.GELU(), nn.Dropout(drop))
        self.prim, self.mem, self.gate, self.topic = nn.Linear(hid, 10), nn.Linear(hid, 9), nn.Linear(hid, 1), nn.Linear(hid, len(TOP))

    def forward(self, x):
        h = self.trunk((x - self.mu) / self.sd)
        return self.prim(h), self.mem(h), self.gate(h).squeeze(-1), self.topic(h)


def topic_probs(topic_logits, d_idx):
    """masked softmax over the topics of domain(s) d_idx (tensor [n])"""
    m = MASK.to(topic_logits.device)[d_idx]
    return F.softmax(topic_logits.masked_fill(~m, -1e4), dim=-1)


def concat_labels(A, B):
    off = len(A["d00"])
    tb = B["topic_rows"].copy(); tb[:, 0] += off
    return {"prim": np.vstack([A["prim"], B["prim"]]), "mem": np.vstack([A["mem"], B["mem"]]), "d00": np.concatenate([A["d00"], B["d00"]]),
            "w": np.concatenate([A["w"], B["w"]]),
            "cond": np.concatenate([A.get("cond", np.zeros(len(A["d00"]), np.float32)), B.get("cond", np.zeros(len(B["d00"]), np.float32))]),
            "gate_w": np.concatenate([A.get("gate_w", np.ones(len(A["d00"]), np.float32)), B.get("gate_w", np.ones(len(B["d00"]), np.float32))]), "mem_w": np.concatenate([A.get("mem_w", np.ones(len(A["d00"]), np.float32)), B["mem_w"]]),
            "topic_rows": np.vstack([A["topic_rows"], tb])}


def train(X, L, extra_gate=None, epochs=80, lr=1e-3, wd=1e-2, seed=0, bs=128, hid=768, drop=0.25, dev=DEV):
    """X float32 [n,1024]; L from labels() (optionally concat_labels with legacy rows); extra_gate = (Xh, weight) HuffPost D00 positives."""
    torch.manual_seed(seed); np.random.seed(seed)
    mu, sd = X.mean(0), X.std(0) + 1e-6
    net = Heads(mu, sd, hid, drop).to(dev)
    Xt = torch.tensor(X, device=dev); P = torch.tensor(L["prim"], device=dev); M = torch.tensor(L["mem"], device=dev)
    G = torch.tensor(L["d00"], device=dev); W = torch.tensor(L["w"], device=dev)
    MW = torch.tensor(L.get("mem_w", np.ones(len(X), np.float32)), device=dev)
    tr = torch.tensor(L["topic_rows"], device=dev)
    CD = torch.tensor(L.get("cond", np.zeros(len(X), np.float32)), device=dev); GW = torch.tensor(L.get("gate_w", np.ones(len(X), np.float32)), device=dev)
    if extra_gate is not None:
        Xh = torch.tensor(extra_gate[0], device=dev); wh = extra_gate[1]
    opt = torch.optim.AdamW(net.parameters(), lr=lr, weight_decay=wd)
    n = len(X); spe = (n + bs - 1) // bs; sched = torch.optim.lr_scheduler.OneCycleLR(opt, max_lr=lr, total_steps=epochs * spe)
    mask = MASK.to(dev)
    for ep in range(epochs):
        net.train(); perm = torch.randperm(n, device=dev)
        for k in range(0, n, bs):
            idx = perm[k:k + bs]
            pl, ml, gl, _ = net(Xt[idx])
            w = W[idx]
            lp_full = (P[idx] * F.log_softmax(pl, -1)).sum(-1)
            lp_cond = (P[idx][:, 1:] * F.log_softmax(pl[:, 1:], -1)).sum(-1)        # legacy in-scope rows: choice among D01..D09 only, D00 left to the items/gate
            loss = (w * -torch.where(CD[idx] > 0.5, lp_cond, lp_full)).mean()
            loss = loss + (w * MW[idx] * F.binary_cross_entropy_with_logits(ml, M[idx], reduction="none").mean(-1)).mean()
            loss = loss + (w * GW[idx] * F.binary_cross_entropy_with_logits(gl, G[idx], reduction="none")).mean()
            j = torch.randint(0, len(tr), (bs,), device=dev); rows = tr[j]
            tp = net(Xt[rows[:, 0].long()])[3]
            lp = F.log_softmax(tp.masked_fill(~mask[rows[:, 1].long()], -1e4), -1)
            loss = loss + (rows[:, 3] * W[rows[:, 0].long()] * -lp.gather(1, rows[:, 2].long()[:, None]).squeeze(1)).mean()
            if extra_gate is not None:
                jh = torch.randint(0, len(Xh), (max(8, bs // 8),), device=dev)
                gh = net(Xh[jh])[2]
                loss = loss + wh * F.binary_cross_entropy_with_logits(gh, torch.ones_like(gh))
            opt.zero_grad(); loss.backward(); opt.step(); sched.step()
    return net.eval()


@torch.no_grad()
def predict(net, X, dev=DEV, bs=4096):
    out = {"prim": [], "mem": [], "gate": [], "topic": []}
    for k in range(0, len(X), bs):
        pl, ml, gl, tl = net(torch.tensor(X[k:k + bs], device=dev))
        out["prim"].append(F.softmax(pl, -1).cpu()); out["mem"].append(torch.sigmoid(ml).cpu())
        out["gate"].append(torch.sigmoid(gl).cpu()); out["topic"].append(tl.cpu())
    return {k: torch.cat(v).numpy() for k, v in out.items()}


def best_topic(pred, d_idx):
    """topic index chosen inside domain d_idx (array [n]) for every row, and its within-domain probability"""
    tl = torch.tensor(pred["topic"]); di = torch.tensor(d_idx)
    p = topic_probs(tl, di)
    conf, t = p.max(-1)
    return t.numpy(), conf.numpy()
