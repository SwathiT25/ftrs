"""Train the T1 segmenter. Real TRAIN articles (items.parquet role=train; dev/heldout never touched) + synthetic roundups. 10% of real articles (and the synthetic val set) held out by article hash."""
import json, sys, time, math, random, hashlib, pathlib, argparse
import numpy as np, pandas as pd, torch, torch.nn.functional as F
sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))
import config
from seg import common as C
from seg.model import Seg, Encoder, collate

ap = argparse.ArgumentParser()
ap.add_argument("--epochs", type=float, default=3.0); ap.add_argument("--lr", type=float, default=3e-5); ap.add_argument("--head_lr", type=float, default=5e-4)
ap.add_argument("--tok_budget", type=int, default=12000); ap.add_argument("--accum", type=int, default=2); ap.add_argument("--smoke", action="store_true")
ap.add_argument("--out", default=str(C.MODEL_DIR)); ap.add_argument("--seed", type=int, default=1)
args = ap.parse_args()
random.seed(args.seed); torch.manual_seed(args.seed); np.random.seed(args.seed)
torch.cuda.set_per_process_memory_fraction(0.45)                  # stay under ~14.5 GB: the GPU is shared
S = config.STORE


def load_real():
    A = pd.read_parquet(S / "articles.parquet"); I = pd.read_parquet(S / "items.parquet")
    A = A[A.role == "train"]
    items = {}
    for r in I[I.role == "train"].itertuples():
        items.setdefault(r.article_id, []).append([tuple(x) for x in json.loads(r.ranges)])
    tr, va = [], []
    for r in A.itertuples():
        units = json.loads(r.units)
        if not units:
            continue
        news, item, link = C.gold_from_ranges(len(units), items.get(r.article_id, []))
        ex = {"aid": r.article_id, "synthetic": False, "units": units, "news": news.tolist(), "link": link.tolist()}
        (va if int(hashlib.md5(r.article_id.encode()).hexdigest(), 16) % 10 == 0 else tr).append(ex)
    return tr, va


def load_synth(split):
    return [json.loads(l) for l in open(S / f"seg_synth_{split}.jsonl")]


real_tr, real_va = load_real()
syn_tr, syn_va = load_synth("train"), load_synth("val")
print(f"real train {len(real_tr)} val {len(real_va)} | synthetic train {len(syn_tr)} val {len(syn_va)}", flush=True)
if args.smoke:
    real_tr, syn_tr, real_va, syn_va = real_tr[:40], syn_tr[:40], real_va[:20], syn_va[:20]
train_set = real_tr + syn_tr
enc = Encoder()
for ex in train_set + real_va + syn_va:
    ex["enc"] = enc.encode(ex["units"])
print("tokens train:", sum(len(e["enc"][0]) for e in train_set), "max len", max(len(e["enc"][0]) for e in train_set), flush=True)


def batches(exs, shuffle):
    order = sorted(range(len(exs)), key=lambda i: len(exs[i]["enc"][0]))
    out, cur, mx = [], [], 0
    for i in order:
        L = len(exs[i]["enc"][0])
        if cur and max(mx, L) * (len(cur) + 1) > args.tok_budget:
            out.append(cur); cur, mx = [], 0
        cur.append(i); mx = max(mx, L)
    if cur:
        out.append(cur)
    if shuffle:
        random.shuffle(out)
    return out


def prep(exs, bidx):
    b = [exs[i] for i in bidx]
    ids, mask, pb, pi, offs = collate([e["enc"] for e in b], enc.pad)
    news = torch.tensor([x for e in b for x in e["news"][:len(e["enc"][1])]], device="cuda", dtype=torch.float32)
    link = torch.tensor([x for e in b for x in e["link"][:len(e["enc"][1])]], device="cuda", dtype=torch.float32)
    # previous-news index (global axis) for every unit that is gold news and has a previous gold news unit
    ii, jj = [], []
    for k, e in enumerate(b):
        prev = -1
        for u in range(len(e["enc"][1])):
            if e["news"][u]:
                if prev >= 0:
                    ii.append(offs[k] + u); jj.append(offs[k] + prev)
                prev = u
    return ids, mask, pb, pi, news, link, torch.tensor(ii, device="cuda"), torch.tensor(jj, device="cuda"), offs


def loss_fn(model, exs, bidx):
    ids, mask, pb, pi, news, link, ii, jj, _ = prep(exs, bidx)
    with torch.autocast("cuda", dtype=torch.bfloat16):
        H = model.unit_vecs(ids, mask, pb, pi)
        ln = model.news(H).squeeze(-1)
        ll = model.link_logits(H, ii, jj) if len(ii) else None
    l_news = F.binary_cross_entropy_with_logits(ln.float(), news)
    if ll is None:
        return l_news, l_news.item(), 0.0
    y = link[ii]
    w = torch.where(y > 0.5, 1.0, 3.0)                           # new-item boundaries are rare: x3
    l_link = (F.binary_cross_entropy_with_logits(ll.float(), y, reduction="none") * w).sum() / w.sum()
    return l_news + l_link, l_news.item(), l_link.item()


@torch.no_grad()
def predict_probs(model, exs, thr=0.5):
    """per example: p_news [n], p_link [n] (link prob vs previous predicted-news unit; 0.5 where undefined)"""
    model.eval(); out = {}
    for bidx in batches(exs, False):
        b = [exs[i] for i in bidx]
        ids, mask, pb, pi, offs = collate([e["enc"] for e in b], enc.pad)
        with torch.autocast("cuda", dtype=torch.bfloat16):
            H = model.unit_vecs(ids, mask, pb, pi)
            pn = torch.sigmoid(model.news(H).squeeze(-1).float())
        ii, jj = [], []
        for k, e in enumerate(b):
            prev = -1
            for u in range(len(e["enc"][1])):
                if pn[offs[k] + u] >= thr:
                    if prev >= 0:
                        ii.append(offs[k] + u); jj.append(offs[k] + prev)
                    prev = u
        pl = torch.full((len(H),), 0.5, device=H.device)
        if ii:
            ii_t, jj_t = torch.tensor(ii, device=H.device), torch.tensor(jj, device=H.device)
            with torch.autocast("cuda", dtype=torch.bfloat16):
                pl[ii_t] = torch.sigmoid(model.link_logits(H, ii_t, jj_t).float())
        pn, pl = pn.cpu().numpy(), pl.cpu().numpy()
        for k, e in enumerate(b):
            n = len(e["units"]); a, z = offs[k], offs[k] + len(e["enc"][1])
            out[bidx[k]] = (np.pad(pn[a:z], (0, n - (z - a)), constant_values=0.0), np.pad(pl[a:z], (0, n - (z - a)), constant_values=0.5))
    return out


def evaluate(model, exs, tag, link_thr=0.5):
    P = predict_probs(model, exs)
    pred, ref = {}, {}
    for i, e in enumerate(exs):
        pn, pl = P[i]
        pred[e["aid"] + f"#{i}"] = C.decode(pn, pl, e["units"], 0.5, link_thr)
        news, link = np.array(e["news"]), np.array(e["link"])
        gold_items, cur = [], None
        for u in range(len(news)):
            if news[u]:
                if link[u] == 0 or cur is None:
                    gold_items.append([u]); 
                else:
                    gold_items[-1].append(u)
                cur = u
        grs = []
        for it in gold_items:
            segs, s = [], it[0]
            for a, b2 in zip(it, it[1:] + [None]):
                if b2 is None or b2 != a + 1:
                    segs.append((s + 1, a + 1)); s = b2
            grs.append({"ranges": segs})
        ref[e["aid"] + f"#{i}"] = C.decode(news.astype(float), link.astype(float), e["units"], 0.5, 0.5, overrides=False) if False else grs
    m = C.score(pred, ref)
    print(f"  [{tag}] n={m['n_articles']} count_match={m['count_match']} boundary_f1={m['boundary_f1']} oversplit={m['oversplit_rate(ref_n==1)']}", flush=True)
    return m


model = Seg().cuda()
try:
    model.bb.gradient_checkpointing_enable()
except Exception as ex:                                            # noqa: BLE001
    print("no gradient checkpointing:", ex)
head_params = list(model.news.parameters()) + list(model.link.parameters())
opt = torch.optim.AdamW([{"params": model.bb.parameters(), "lr": args.lr, "weight_decay": 0.01}, {"params": head_params, "lr": args.head_lr, "weight_decay": 0.01}], betas=(0.9, 0.98))
bs_per_epoch = len(batches(train_set, True))
total = int(bs_per_epoch * args.epochs / args.accum); warm = max(1, int(0.06 * total))
sched = torch.optim.lr_scheduler.LambdaLR(opt, lambda s: (s + 1) / warm if s < warm else max(0.05, 0.5 * (1 + math.cos(math.pi * (s - warm) / max(1, total - warm)))))
print(f"batches/epoch {bs_per_epoch}, optimizer steps {total}", flush=True)
best, step, t0 = -1, 0, time.time()
n_ep = math.ceil(args.epochs)
pathlib.Path(args.out).mkdir(parents=True, exist_ok=True)
for ep in range(n_ep):
    model.train(); bl = batches(train_set, True)
    if ep + 1 > args.epochs:
        bl = bl[:int(len(bl) * (args.epochs - ep))]
    run = [0, 0, 0, 0]
    for k, bidx in enumerate(bl):
        loss, ln, ll = loss_fn(model, train_set, bidx)
        (loss / args.accum).backward()
        run[0] += loss.item(); run[1] += ln; run[2] += ll; run[3] += 1
        if (k + 1) % args.accum == 0 or k == len(bl) - 1:
            torch.nn.utils.clip_grad_norm_(model.parameters(), 1.0)
            opt.step(); sched.step(); opt.zero_grad(set_to_none=True); step += 1
        if (k + 1) % 50 == 0:
            print(f"ep{ep} {k+1}/{len(bl)} loss {run[0]/run[3]:.4f} (news {run[1]/run[3]:.4f}, link {run[2]/run[3]:.4f}) {time.time()-t0:.0f}s mem {torch.cuda.max_memory_allocated()/2**30:.1f}GB", flush=True)
            run = [0, 0, 0, 0]
    mr, ms = evaluate(model, real_va, f"ep{ep} val-real"), evaluate(model, syn_va, f"ep{ep} val-synth")
    comp = (mr["count_match"] + mr["boundary_f1"] + ms["count_match"] + ms["boundary_f1"]) / 4 - (mr["oversplit_rate(ref_n==1)"] or 0)
    if comp > best and not args.smoke:
        best = comp
        torch.save({k: v.to(torch.bfloat16) for k, v in model.state_dict().items()}, pathlib.Path(args.out) / "model.pt")
        json.dump({"backbone": C.BACKBONE, "epoch": ep, "val_real": mr, "val_synth": ms, "news_thr": 0.5, "link_thr": 0.5}, open(pathlib.Path(args.out) / "config.json", "w"), indent=1)
        print(f"  saved best (composite {comp:.4f})", flush=True)
print("done", f"{time.time()-t0:.0f}s", flush=True)
