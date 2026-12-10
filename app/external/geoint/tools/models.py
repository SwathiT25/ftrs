#!/usr/bin/env python3
"""Model weights bookkeeping: what is installed, is it intact, can it be copied to another machine.

    python3 tools/models.py manifest [--dir DIR]   record every model file (size + sha256) in DIR/MANIFEST.json
    python3 tools/models.py verify   [--dir DIR] [--quick] [--json]   check the files against the manifest (exit 1 on a problem)
    python3 tools/models.py list     [--dir DIR]

DIR defaults to GEOINT_WEIGHTS_HOST_PATH from the env file, else services/satellite_imagery_service/geoint/weights. Standard library only.
A model is "required" when the stack cannot do its job without it (the production change model, the cloud model and the snow model); the others are alternatives and
only reported. The manifest keeps hand-edited `role` / `required` values when it is regenerated.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
DEFAULT_DIR = ROOT / "services" / "satellite_imagery_service" / "geoint" / "weights"
KNOWN = {  # name -> (role, required)
    "mccanet": ("change detection: production model (MCCA-Net)", True),
    "cloud": ("cloud segmenter (removes cloudy pixels from a result)", True),
    "snow": ("snow segmenter, ED-CNN (removes snow-covered pixels from a result)", True),
    "siamese_resnet": ("change detection: alternative (off)", False),
    "snunet": ("change detection: alternative (off)", False),
    "bit": ("change detection: alternative (off)", False),
}
EXTS = (".pt", ".pth", ".onnx", ".torchscript", ".safetensors", ".bin")


def sha256(path: Path, chunk: int = 1 << 20) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as fh:
        for block in iter(lambda: fh.read(chunk), b""):
            h.update(block)
    return h.hexdigest()


def find_files(d: Path) -> list[Path]:
    return sorted(p for p in d.rglob("*") if p.is_file() and p.suffix.lower() in EXTS)


def build_manifest(d: Path, previous: "dict | None" = None) -> dict:
    old = {m["path"]: m for m in (previous or {}).get("models", [])}
    models = []
    for f in find_files(d):
        rel = f.relative_to(d).as_posix()
        name = rel.split("/")[0] if "/" in rel else f.stem
        role, required = KNOWN.get(name, ("", False))
        prev = old.get(rel, {})
        models.append({"name": name, "path": rel, "size": f.stat().st_size, "sha256": sha256(f),
                       "role": prev.get("role", role), "required": prev.get("required", required)})
    return {"format": 1, "models": models}


def verify(d: Path, quick: bool = False) -> dict:
    mf = d / "MANIFEST.json"
    if not mf.exists():
        return {"ok": False, "models": [], "error": "no MANIFEST.json (run: python3 tools/models.py manifest)"}
    manifest = json.loads(mf.read_text())
    out, ok = [], True
    for m in manifest["models"]:
        f = d / m["path"]
        if not f.is_file():
            status = "missing"
        elif f.stat().st_size != m["size"]:
            status = f"size differs ({f.stat().st_size} bytes, expected {m['size']})"
        elif not quick and sha256(f) != m["sha256"]:
            status = "checksum differs (damaged or a different file)"
        else:
            status = "ok"
        if status != "ok" and m.get("required", True):
            ok = False
        out.append({"name": m["name"], "path": m["path"], "status": status, "required": m.get("required", True), "role": m.get("role", "")})
    listed = {m["path"] for m in manifest["models"]}
    extra = [p.relative_to(d).as_posix() for p in find_files(d) if p.relative_to(d).as_posix() not in listed]
    return {"ok": ok, "models": out, "not_in_manifest": extra}


def default_dir() -> Path:
    for envf in (ROOT / ".env",):
        if envf.exists():
            for line in envf.read_text().splitlines():
                if line.startswith("GEOINT_WEIGHTS_HOST_PATH="):
                    p = Path(line.split("=", 1)[1].strip()).expanduser()
                    return p if p.is_absolute() else (ROOT / p).resolve()
    return Path(os.environ.get("GEOINT_WEIGHTS_HOST_PATH") or DEFAULT_DIR)


def main(argv: "list[str] | None" = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("cmd", choices=("manifest", "verify", "list"))
    ap.add_argument("--dir", default=None)
    ap.add_argument("--quick", action="store_true", help="verify sizes only (skip the checksums)")
    ap.add_argument("--json", action="store_true")
    a = ap.parse_args(argv)
    d = Path(a.dir) if a.dir else default_dir()
    if not d.is_dir():
        print(f"{d} is not a folder", file=sys.stderr)
        return 2
    if a.cmd == "manifest":
        mf = d / "MANIFEST.json"
        prev = json.loads(mf.read_text()) if mf.exists() else None
        m = build_manifest(d, prev)
        mf.write_text(json.dumps(m, indent=1) + "\n")
        print(f"wrote {mf} ({len(m['models'])} model file(s), {sum(x['size'] for x in m['models']) / 1e6:,.0f} MB)")
        return 0
    if a.cmd == "list":
        for m in (json.loads((d / "MANIFEST.json").read_text())["models"] if (d / "MANIFEST.json").exists() else build_manifest(d)["models"]):
            print(f"{m['name']:<16} {m['size'] / 1e6:>8.1f} MB  {'required' if m['required'] else 'optional':<9} {m['role']}")
        return 0
    rep = verify(d, a.quick)
    if a.json:
        print(json.dumps(rep))
    else:
        for m in rep["models"]:
            print(f"[{'ok' if m['status'] == 'ok' else ('FAIL' if m['required'] else 'warn')}] {m['name']}: {m['status']}")
        for extra in rep.get("not_in_manifest", []):
            print(f"[warn] {extra} is not in the manifest (run `manifest` to record it)")
        if rep.get("error"):
            print(rep["error"])
    return 0 if rep["ok"] else 1


if __name__ == "__main__":
    sys.exit(main())
