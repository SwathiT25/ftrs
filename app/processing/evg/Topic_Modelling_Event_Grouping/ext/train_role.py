"""Train the RoleVerifier: DeBERTa-v3-base cross-encoder, 3 classes (initiator, target, none). Same recipe as ext/train_link.py.
python ext/train_role.py [--epochs 2] [--out store/ext_role_cand]"""
import os
os.environ.setdefault("OMP_NUM_THREADS", "4"); os.environ.setdefault("MKL_NUM_THREADS", "4")
import os, sys, json, time, argparse, pathlib
os.environ.setdefault("HF_HUB_OFFLINE", "1")
import numpy as np, pandas as pd, torch
from transformers import AutoTokenizer, AutoModelForSequenceClassification, get_cosine_schedule_with_warmup
from sklearn.metrics import f1_score
sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))
import config
torch.set_num_threads(4)

ap = argparse.ArgumentParser(); ap.add_argument("--epochs", type=int, default=2); ap.add_argument("--bs", type=int, default=16); ap.add_argument("--lr", type=float, default=2e-5)
ap.add_argument("--out", default=str(config.STORE / "ext_role_cand")); a = ap.parse_args()
torch.manual_seed(0)
tok = AutoTokenizer.from_pretrained("microsoft/deberta-v3-base")
model = AutoModelForSequenceClassification.from_pretrained("microsoft/deberta-v3-base", num_labels=3, dtype=torch.float32).cuda()
tr = pd.read_parquet(config.STORE / "ext_role_train.parquet"); dv = pd.read_parquet(config.STORE / "ext_role_dev.parquet")
dv = dv[dv.src == "gliner"].reset_index(drop=True)          # dev metric on the real candidate distribution only


def enc(df):
    return tok(list(df.a), list(df.b), truncation="longest_first", max_length=256, padding=True, return_tensors="pt")


def predict(df, bs=64):
    model.eval(); out = []
    with torch.no_grad(), torch.autocast("cuda", dtype=torch.bfloat16):
        for i in range(0, len(df), bs):
            e = {k: v.cuda() for k, v in enc(df.iloc[i:i + bs]).items()}
            out.append(torch.softmax(model(**e).logits.float(), -1).cpu())
    model.train()
    return torch.cat(out).numpy()


opt = torch.optim.AdamW(model.parameters(), lr=a.lr, weight_decay=0.01)
steps = a.epochs * (len(tr) // a.bs + 1); sch = get_cosine_schedule_with_warmup(opt, int(0.06 * steps), steps)
cnt = np.bincount(tr.label, minlength=3); w = torch.tensor((cnt.sum() / (3 * np.maximum(cnt, 1))) ** 0.5, dtype=torch.float32).cuda()
print("train", len(tr), "dist", cnt.tolist(), "class weights", [round(x, 2) for x in w.tolist()], "| dev", len(dv), flush=True)
t0 = time.time(); step = 0; model.train()
for ep in range(a.epochs):
    idx = np.random.RandomState(ep).permutation(len(tr))
    for i in range(0, len(idx), a.bs):
        b = tr.iloc[idx[i:i + a.bs]]
        e = {k: v.cuda() for k, v in enc(b).items()}
        with torch.autocast("cuda", dtype=torch.bfloat16):
            lg = model(**e).logits
        loss = torch.nn.functional.cross_entropy(lg.float(), torch.tensor(b.label.values).cuda(), weight=w)
        loss.backward(); torch.nn.utils.clip_grad_norm_(model.parameters(), 1.0); opt.step(); sch.step(); opt.zero_grad(); step += 1
        if step % 200 == 0:
            print(json.dumps({"ep": ep, "step": step, "of": steps, "loss": round(loss.item(), 3), "t": round(time.time() - t0)}), flush=True)
    p = predict(dv)
    print(f"epoch {ep}: dev macro-F1 {f1_score(dv.label, p.argmax(1), average='macro'):.4f}  per-class {np.round(f1_score(dv.label, p.argmax(1), average=None), 3).tolist()}", flush=True)
pathlib.Path(a.out).mkdir(parents=True, exist_ok=True)
model.save_pretrained(a.out); tok.save_pretrained(a.out)
print("saved", a.out, round(time.time() - t0), "s")
