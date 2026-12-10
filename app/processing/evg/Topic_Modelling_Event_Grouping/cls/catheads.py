"""Category (105) and subtopic (297) heads on frozen BGE-M3 vectors, trained on agreement-filtered legacy rows (item-level labels for these levels do not exist).
Each head is masked inside its parent (category within topic, subtopic within category). Subtopics with < MIN_SUB rows back off to the category."""
import sys, json, pathlib, collections
import numpy as np, torch, torch.nn as nn, torch.nn.functional as F
sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))
import config
from cls import heads as H, legacy as LG

MIN_SUB = 100


class CatNet(nn.Module):
    def __init__(self, mu, sd, ncat, nsub, hid=768, drop=0.3):
        super().__init__()
        self.register_buffer("mu", torch.tensor(mu)); self.register_buffer("sd", torch.tensor(sd))
        self.trunk = nn.Sequential(nn.Linear(1024, hid), nn.GELU(), nn.Dropout(drop))
        self.cat, self.sub = nn.Linear(hid, ncat), nn.Linear(hid, nsub)

    def forward(self, x):
        h = self.trunk((x - self.mu) / self.sd)
        return self.cat(h), self.sub(h)


def masks(cats, subs):
    cat_topic = np.array([H.T_IDX[".".join(c.split(".")[:2])] for c in cats])
    sub_cat = np.array([cats.index(".".join(s.split(".")[:3])) for s in subs])
    mc = torch.tensor(cat_topic[None, :] == np.arange(len(H.TOP))[:, None])           # [38, 105]
    ms = torch.tensor(sub_cat[None, :] == np.arange(len(cats))[:, None])               # [105, 297]
    return mc, ms, cat_topic, sub_cat


def train(X, y_cat, y_sub, cats, subs, epochs=25, lr=1e-3, seed=0, bs=256, dev=H.DEV):
    torch.manual_seed(seed)
    mc, ms, cat_topic, sub_cat = masks(cats, subs)
    mc, ms = mc.to(dev), ms.to(dev)
    mu, sd = X.mean(0), X.std(0) + 1e-6
    net = CatNet(mu, sd, len(cats), len(subs)).to(dev)
    Xt = torch.tensor(X, device=dev); yc = torch.tensor(y_cat, device=dev); ys = torch.tensor(y_sub, device=dev)
    ct = torch.tensor(cat_topic, device=dev)[yc]; sc = torch.tensor(sub_cat, device=dev)[ys]
    opt = torch.optim.AdamW(net.parameters(), lr=lr, weight_decay=1e-2)
    n = len(X); sched = torch.optim.lr_scheduler.OneCycleLR(opt, max_lr=lr, total_steps=epochs * ((n + bs - 1) // bs))
    for ep in range(epochs):
        net.train(); perm = torch.randperm(n, device=dev)
        for k in range(0, n, bs):
            i = perm[k:k + bs]
            lc, ls = net(Xt[i])
            lc = lc.masked_fill(~mc[ct[i]], -1e4); ls = ls.masked_fill(~ms[sc[i]], -1e4)
            loss = F.cross_entropy(lc, yc[i], label_smoothing=0.05) + F.cross_entropy(ls, ys[i], label_smoothing=0.05)
            opt.zero_grad(); loss.backward(); opt.step(); sched.step()
    return net.eval()


@torch.no_grad()
def predict(net, X, topic_idx, cats, subs, dev=H.DEV):
    """topic_idx: chosen topic per row -> (category idx, conf, subtopic idx, conf); the subtopic is chosen inside the chosen category."""
    mc, ms, _, _ = masks(cats, subs); mc, ms = mc.to(dev), ms.to(dev)
    lc, ls = net(torch.tensor(X, device=dev))
    pc = F.softmax(lc.masked_fill(~mc[torch.tensor(topic_idx, device=dev)], -1e4), -1)
    cc, ci = pc.max(-1)
    ps = F.softmax(ls.masked_fill(~ms[ci], -1e4), -1)
    sc, si = ps.max(-1)
    return ci.cpu().numpy(), cc.cpu().numpy(), si.cpu().numpy(), sc.cpu().numpy()


if __name__ == "__main__":
    S = config.STORE
    leg = LG.load(); keep = np.load(S / "legacy_keep.npz")["keep"]
    cats, subs = leg["cats"], leg["subs"]
    tr = keep & (leg["split"] == 0); va = keep & (leg["split"] == 1)
    sub_n = collections.Counter(leg["sub"][keep].tolist())
    print("rows train/val", int(tr.sum()), int(va.sum()), "| subtopics with >=%d kept rows: %d of %d" % (MIN_SUB, sum(v >= MIN_SUB for v in sub_n.values()), len(subs)))
    net = train(leg["X"][tr], leg["cat"][tr], leg["sub"][tr], cats, subs)
    torch.save(net.state_dict(), S / "t2_cat_net.pt")
    ci, cc, si, sc = predict(net, leg["X"][va], leg["topic"][va], cats, subs)
    acc_c = np.mean(ci == leg["cat"][va]); ok_sub = np.array([sub_n[s] >= MIN_SUB for s in leg["sub"][va]])
    acc_s = np.mean((si == leg["sub"][va])[ok_sub])
    print(f"VAL (agreement-filtered legacy rows): category acc {acc_c:.3f} (given the true topic) | subtopic acc {acc_s:.3f} on subtopics with >={MIN_SUB} rows")
    from sklearn.metrics import f1_score
    print("category macro-F1", round(f1_score(leg["cat"][va], ci, average="macro"), 3))
