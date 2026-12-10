"""Tiny helper for training/labelling scripts: Progress(dir, name, total).update(step, loss=..., metric={...}).
The dashboard picks up every progress.json under the project and computes ETA from step rate."""
import json, time, pathlib, os
class Progress:
    def __init__(self, out_dir, name, total, kind="train", task="", model="", data=None):
        self.p = pathlib.Path(out_dir) / "progress.json"; self.p.parent.mkdir(parents=True, exist_ok=True)
        self.d = dict(task=task, model=model, data=data or {}, acc=None, acc_history=[], epoch=None, name=name, kind=kind, total=total, step=0, started=time.time(), status="running", loss=None, metric={}, history=[])
        self._write()
    def update(self, step, loss=None, metric=None, status="running", acc=None, epoch=None):
        d = self.d; d.update(step=step, status=status, updated=time.time())
        if loss is not None:
            d["loss"] = loss; d["history"] = (d["history"] + [[step, loss]])[-300:]
        if acc is not None:
            d["acc"] = acc; d["acc_history"] = (d["acc_history"] + [[step, acc]])[-300:]
        if epoch is not None: d["epoch"] = epoch
        if metric: d["metric"].update(metric)
        self._write()
    def done(self, metric=None): self.update(self.d["total"], metric=metric, status="done")
    def _write(self):
        self.d["updated"] = time.time(); tmp = self.p.with_suffix(".tmp"); tmp.write_text(json.dumps(self.d)); os.replace(tmp, self.p)
