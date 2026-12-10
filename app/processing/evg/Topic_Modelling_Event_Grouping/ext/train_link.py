"""Train the actor->location linker: DeBERTa-v3-base cross-encoder, binary located_at. python ext/train_link.py [--epochs 3]"""
import os
os.environ.setdefault("OMP_NUM_THREADS", "4"); os.environ.setdefault("MKL_NUM_THREADS", "4")

import os, sys, json, time, argparse, pathlib
os.environ.setdefault("HF_HUB_OFFLINE", "1")
import numpy as np, pandas as pd, torch
from transformers import AutoTokenizer, AutoModelForSequenceClassification, get_cosine_schedule_with_warmup
from sklearn.metrics import roc_auc_score, f1_score
sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))
import config
torch.set_num_threads(4)

ap = argparse.ArgumentParser(); ap.add_argument("--epochs", type=int, default=3); ap.add_argument("--bs", type=int, default=16); ap.add_argument("--lr", type=float, default=2e-5)
ap.add_argument("--out", default=str(config.STORE / "ext_link")); a = ap.parse_args()
torch.manual_seed(0)
tok = AutoTokenizer.from_pretrained("microsoft/deberta-v3-base")
model = AutoModelForSequenceClassification.from_pretrained("microsoft/deberta-v3-base", num_labels=2, dtype=torch.float32).cuda()
tr = pd.read_parquet(config.STORE / "ext_link_train.parquet"); dv = pd.read_parquet(config.STORE / "ext_link_dev.parquet")


def enc(df):
    return tok(list(df.actor), list(df.x), truncation="only_second", max_length=224, padding=True, return_tensors="pt")


def predict(df, bs=64):
    model.eval(); out = []
    with torch.no_grad(), torch.autocast("cuda", dtype=torch.bfloat16):
        for i in range(0, len(df), bs):
            e = {k: v.cuda() for k, v in enc(df.iloc[i:i + bs]).items()}
            out.append(torch.softmax(model(**e).logits.float(), -1)[:, 1].cpu())
    return torch.cat(out).numpy()


opt = torch.optim.AdamW(model.parameters(), lr=a.lr, weight_decay=0.01)
steps = a.epochs * (len(tr) // a.bs + 1); sch = get_cosine_schedule_with_warmup(opt, int(0.06 * steps), steps)
w = torch.tensor([1.0, 1.5]).cuda(); t0 = time.time(); step = 0
for ep in range(a.epochs):
    model.train(); idx = np.random.RandomState(ep).permutation(len(tr))
    for i in range(0, len(idx), a.bs):
        b = tr.iloc[idx[i:i + a.bs]]
        e = {k: v.cuda() for k, v in enc(b).items()}
        lg = model(**e).logits
        loss = torch.nn.functional.cross_entropy(lg.float(), torch.tensor(b.label.values).cuda(), weight=w)
        loss.backward(); torch.nn.utils.clip_grad_norm_(model.parameters(), 1.0); opt.step(); sch.step(); opt.zero_grad(); step += 1
        if step % 200 == 0:
            print(json.dumps({"ep": ep, "step": step, "of": steps, "loss": round(loss.item(), 3), "t": round(time.time() - t0)}), flush=True)
    p = predict(dv)
    print(f"epoch {ep}: dev AUC {roc_auc_score(dv.label, p):.4f}  F1@0.5 {f1_score(dv.label, p > .5):.4f}", flush=True)
pathlib.Path(a.out).mkdir(exist_ok=True)
model.save_pretrained(a.out); tok.save_pretrained(a.out)
np.save(pathlib.Path(a.out) / "dev_probs.npy", p)
print("saved", a.out, round(time.time() - t0), "s")
