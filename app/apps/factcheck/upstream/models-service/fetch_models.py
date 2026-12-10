"""Download the public models into the models folder at the pinned revisions in models.lock. Needs internet; run once.
The propaganda encoder (prop_span_v1/model.pt) is our own checkpoint and is not on Hugging Face: copy it in and check its SHA-256.
    python fetch_models.py /models
"""
import hashlib
import json
import os
import sys
from pathlib import Path

from huggingface_hub import snapshot_download

lock = json.load(open(Path(__file__).with_name("models.lock")))
root = Path(sys.argv[1] if len(sys.argv) > 1 else os.environ.get("EDUI_MODELS_DIR", "/models"))
for name, m in lock["huggingface"].items():
    d = root / name
    print(f"{m['repo']} @ {m['revision']} -> {d}", flush=True)
    snapshot_download(repo_id=m["repo"], revision=m["revision"], local_dir=str(d), allow_patterns=m.get("allow"))

ck = root / lock["checkpoint"]["path"]
if ck.exists():
    h = hashlib.sha256()
    with open(ck, "rb") as f:
        for b in iter(lambda: f.read(1 << 22), b""):
            h.update(b)
    ok = h.hexdigest() == lock["checkpoint"]["sha256"]
    print(f"{ck}: sha256 {'OK' if ok else 'MISMATCH ' + h.hexdigest()}")
    sys.exit(0 if ok else 1)
print(f"{ck} is missing: copy prop_span_v1/model.pt there ({lock['checkpoint']['bytes']} bytes)")
sys.exit(2)
