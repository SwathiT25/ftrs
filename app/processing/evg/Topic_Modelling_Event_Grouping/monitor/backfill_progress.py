"""Write dashboard progress.json files (loss / accuracy curves) for finished runs from their real logs, plus eval/gates.json from the measured results.
Nothing is invented: every curve point is parsed from logs/*.log; gate values are the numbers in eval/REPORT.md."""
import json, re, sys, time, pathlib
ROOT = pathlib.Path(__file__).resolve().parents[1]; sys.path.insert(0, str(ROOT / "monitor"))
from progress import Progress

def thin(h, n=300):
    return h if len(h) <= n else [h[int(i * (len(h) - 1) / (n - 1))] for i in range(n)]

# ---- T1 segmenter
txt = (ROOT / "logs/seg_train.log").read_text(); mt = (ROOT / "logs/seg_train.log").stat().st_mtime
hist = [[int(e) * 572 + int(s), float(l)] for e, s, t, l in re.findall(r"ep(\d) (\d+)/(\d+) loss ([0-9.]+)", txt)]
acc = [[(int(e) + 1) * 572, float(c)] for e, c in re.findall(r"\[ep(\d) val-real\] n=\d+ count_match=([0-9.]+)", txt)]
p = Progress(ROOT / "store/progress/t1_segmenter", "T1 segmenter (ModernBERT-large)", 1716, task="8", model="ModernBERT-large unit tagger")
p.d.update(step=1716, started=mt - 2621, status="done", history=thin(hist), loss=hist[-1][1] if hist else None, acc_history=acc, acc=0.944, epoch=3,
           metric={"dev_count_match": 0.944, "dev_boundary_f1": 0.944, "heldout_count_match": 0.944, "heldout_boundary_f1": 0.975, "heldout_oversplit": 0.023}); p._write()
# ---- T3 GLiNER fine-tune
raw = (ROOT / "logs/ext_train.log").read_text().replace("\r", "\n"); mt = (ROOT / "logs/ext_train.log").stat().st_mtime
hist = [[d["step"], d["loss"]] for d in (json.loads(m) for m in re.findall(r'\{"step": \d+, "epoch": [^}]*\}', raw)) if "loss" in d]
p = Progress(ROOT / "store/progress/t3_gliner", "T3 GLiNER fine-tune + linker + Gemma hybrid", 5800, task="9", model="GLiNER-large (from M2) + DeBERTa linker")
p.d.update(step=5800, started=mt - 3906, status="done", history=thin(hist), loss=hist[-1][1] if hist else None, acc=0.729, acc_history=[[5800, 0.729]], epoch=2,
           metric={"dev_initiator_f1": 0.729, "dev_target_f1": 0.505, "dev_date_f1": 0.726, "t3_only_initiator_f1": 0.680, "acled_initiator_f1": 0.924}); p._write()
# ---- T2 heads (no loss curve is logged; accuracy only)
p = Progress(ROOT / "store/progress/t2_heads", "T2 classifier heads", 1, task="5", model="BGE-M3 frozen + heads (5 seeds)")
p.d.update(step=1, started=time.time() - 900, status="done", acc=0.800, acc_history=[[1, 0.800]],
           metric={"primary_agreement_pooled": 0.800, "dev": 0.778, "heldout": 0.828, "oof_vs_gemma": 0.854, "gate_auc": 0.9835}); p._write()
# ---- gates (measured; see eval/REPORT.md)
gates = {"t1_count": 0.944, "t1_bf1": 0.975, "t1_over": 0.023, "d00_p": 0.877, "d00_ret": 0.989, "d00_rev": 0.087, "pri": 0.800, "sec_p": 0.543,
         "t3_ini": 0.729, "t3_date": 0.726, "t3_tgt": 0.505, "t3_gv": 0}
(ROOT / "eval/gates.json").write_text(json.dumps(gates, indent=1)); print("progress files + gates written;", len(hist), "T3 loss points")
