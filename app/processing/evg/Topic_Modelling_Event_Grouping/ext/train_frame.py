"""T3 span model: fine-tune the clean GLiNER M2 checkpoint (t2_m2_s1/best) on mixed span data (initiator/target/location/date).
Recipe follows Multi_model_Training/mmt/train/train_m2.py (focal loss, partial negatives, cosine, bf16); saves a checkpoint after every epoch."""
import os, sys, json, time, random, argparse, pathlib
os.environ.setdefault("HF_HUB_OFFLINE", "1")
import torch
from gliner import GLiNER
from transformers import TrainerCallback
sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))
import config

ap = argparse.ArgumentParser()
ap.add_argument("--base", default="/home/sherya/Sharan/Multi_model_Training/runs/t2_m2_s1/best")
ap.add_argument("--data", default=str(config.STORE / "ext_train.jsonl"))
ap.add_argument("--out", default=str(config.STORE / "ext_gliner"))
ap.add_argument("--epochs", type=float, default=2.0)
ap.add_argument("--batch", type=int, default=8); ap.add_argument("--accum", type=int, default=2)
ap.add_argument("--lr-enc", type=float, default=1.5e-5); ap.add_argument("--lr-oth", type=float, default=5e-5)
ap.add_argument("--max-steps", type=int, default=-1); ap.add_argument("--limit", type=int, default=0)
a = ap.parse_args()
out = pathlib.Path(a.out); out.mkdir(parents=True, exist_ok=True)
random.seed(1); torch.manual_seed(1)
recs = [json.loads(l) for l in open(a.data)]
if a.limit:
    recs = recs[:a.limit]
tr = [{"tokenized_text": r["tokenized_text"], "ner": r["ner"], "ner_labels": r["ner_labels"]} for r in recs]
print("train records", len(tr), flush=True)
model = GLiNER.from_pretrained(a.base)
model.config.max_types = 32; model.config.max_len = 768
args = model.create_training_args(
    output_dir=str(out / "hf"), learning_rate=a.lr_enc, others_lr=a.lr_oth, weight_decay=0.1, others_weight_decay=0.01,
    focal_loss_alpha=0.75, focal_loss_gamma=2.0, loss_reduction="sum", negatives=0.7, masking="global", lr_scheduler_type="cosine", warmup_ratio=0.05,
    per_device_train_batch_size=a.batch // a.accum, per_device_eval_batch_size=a.batch // a.accum, gradient_accumulation_steps=a.accum,
    max_steps=a.max_steps, num_train_epochs=a.epochs, save_strategy="no", logging_steps=20, bf16=True, report_to="none", dataloader_num_workers=0, seed=1, eval_strategy="no")


class Cb(TrainerCallback):
    def on_log(self, args, state, control, logs=None, **kw):
        if logs and "loss" in logs:
            print(json.dumps({"step": state.global_step, "epoch": round(state.epoch or 0, 3), "loss": round(logs["loss"], 3), "lr": logs.get("learning_rate"),
                              "gpu_gb": round(torch.cuda.max_memory_allocated() / 2**30, 1), "t": round(time.time() - T0)}), flush=True)

    def on_epoch_end(self, args, state, control, model=None, **kw):
        if model is not None:
            model.save_pretrained(out / f"epoch{int(round(state.epoch))}")
            print("saved epoch", state.epoch, flush=True)


from gliner.model import _get_trainer_classes
Trainer, _ = _get_trainer_classes()
if a.accum > 1:
    class Trainer(Trainer):  # noqa: F811  (same gradient-scale fix as train_m2.py)
        def compute_loss(self, model, inputs, return_outputs=False, num_items_in_batch=None):
            o = super().compute_loss(model, inputs, return_outputs=return_outputs, num_items_in_batch=num_items_in_batch)
            k = self.args.gradient_accumulation_steps
            return (o[0] * k, o[1]) if return_outputs else o * k
T0 = time.time()
trainer = Trainer(model=model, args=args, train_dataset=tr, eval_dataset=None, data_collator=model._create_data_collator(),
                  processing_class=model.data_processor.transformer_tokenizer, callbacks=[Cb()])
trainer.train()
model.save_pretrained(out / "final")
print("done", round(time.time() - T0), "s", flush=True)
