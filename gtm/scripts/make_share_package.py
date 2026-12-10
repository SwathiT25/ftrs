#!/usr/bin/env python3
"""Build a clean, shareable archive of this folder: code + assets + encoder, WITHOUT credentials or machine-specific data.

ALLOWLIST (nothing else is packed): README*.md, PIPELINE.md, pyproject.toml, requirements-*.txt, .env.example, .gitignore, and the folders
tmc/ config/ scripts/ analysis/ tests/ assets/ examples/ extras/ (when present). Always excluded: .env, .venv, .git, logs/, populations/,
reports/, validation/, caches (__pycache__, .pytest_cache), *.pyc.

Safety check before anything is written: every secret VALUE found in this folder's .env (passwords, DSNs, URLs, users, hosts) is searched for in
every text file that would be packed. In documentation (.md/.txt) the value is REDACTED in the archive copy only (the original file is not touched);
in any other file (code, config, json) a hit aborts the build. Files that look like credentials are refused by name (.env, *.pem, *.key).

    python scripts/make_share_package.py --dry-run          # list what would be packed, sizes, and run the secret scan
    python scripts/make_share_package.py                     # writes ../tmc_classifier_share_<date>.tar.gz
    python scripts/make_share_package.py --out /path/x.tar.gz --no-model   # code + small assets only (recipient must supply the encoder)
"""

import argparse
import io
import re
import sys
import tarfile
from datetime import date
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
TOP_FILES = ("README.md", "README_CLASSIFY.md", "HOW_TO_CLASSIFY.md", "PIPELINE.md", "pyproject.toml", ".env.example", ".gitignore")
TOP_GLOBS = ("requirements-*.txt",)
DIRS = ("tmc", "config", "scripts", "analysis", "tests", "assets", "examples", "extras")
SKIP_DIRS = {"__pycache__", ".pytest_cache", ".git", ".venv", "node_modules"}
SKIP_SUFFIX = {".pyc", ".pyo", ".pem", ".key"}
BINARY_SUFFIX = {".safetensors", ".bin", ".model", ".npz", ".npy", ".pkl", ".xlsx", ".zip", ".gz", ".png", ".jpg"}
MAX_SCAN_BYTES = 5_000_000


def collect(include_model=True):
    files = []
    for name in TOP_FILES:
        if (ROOT / name).is_file():
            files.append(ROOT / name)
    for pat in TOP_GLOBS:
        files += sorted(ROOT.glob(pat))
    for d in DIRS:
        base = ROOT / d
        if not base.is_dir():
            continue
        for p in sorted(base.rglob("*")):
            if not p.is_file() or any(part in SKIP_DIRS for part in p.relative_to(ROOT).parts) or p.suffix in SKIP_SUFFIX or p.name == ".env":
                continue
            if not include_model and "hf_cache" in p.relative_to(ROOT).parts:
                continue
            files.append(p)
    return files


def secret_values():
    """Secret-looking values from .env (never printed)."""
    env = ROOT / ".env"
    vals = set()
    if not env.is_file():
        return vals
    for line in env.read_text().splitlines():
        if "=" in line and not line.lstrip().startswith("#"):
            k, v = line.split("=", 1)
            v = v.strip().strip("'\"")
            if len(v) >= 6 and re.search(r"PASS|SECRET|TOKEN|KEY|DSN|URL|USER|HOST", k, re.I):
                vals.add(v)
                m = re.match(r"\w+://([^:/@\s]+):([^@\s]+)@([^/:\s]+)", v)       # also the pieces of a DSN
                if m:
                    vals.update(x for x in m.groups() if len(x) >= 6)
    return vals


DOC_SUFFIX = {".md", ".txt"}


def scan(files):
    """Return (refusals, redactions): refusals = [(rel, why)] that must abort; redactions = {path: [reasons]} for docs that are redacted in the archive."""
    secrets_ = secret_values()
    cred_url = re.compile(r"\w+://[^/\s:@'\"]+:[^/\s@'\"]{3,}@")
    refusals, redactions = [], {}
    for p in files:
        if p.suffix in BINARY_SUFFIX or p.stat().st_size > MAX_SCAN_BYTES or "hf_cache" in p.parts or p.name == ".env.example":
            continue
        try:
            text = p.read_text(encoding="utf-8", errors="ignore")
        except OSError:
            continue
        rel = str(p.relative_to(ROOT))
        hit_secret = any(sv in text for sv in secrets_)
        hit_url = bool(cred_url.search(text)) and not rel.startswith("tests/")
        if hit_secret or hit_url:
            why = "secret value from .env" if hit_secret else "URL with an embedded password"
            if p.suffix in DOC_SUFFIX and not hit_url:
                redactions[p] = [why]
            else:
                refusals.append((rel, why))
    return refusals, redactions


def redact(text):
    for sv in sorted(secret_values(), key=len, reverse=True):
        text = text.replace(sv, "<redacted>")
    return text


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--out", help="archive path (default ../tmc_classifier_share_<date>.tar.gz)")
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--no-model", action="store_true", help="leave out assets/hf_cache (2.2 GB)")
    a = ap.parse_args(argv)
    files = collect(include_model=not a.no_model)
    total = sum(p.stat().st_size for p in files)
    hits, redactions = scan(files)
    top = {}
    for p in files:
        k = p.relative_to(ROOT).parts[0]
        top[k] = top.get(k, 0) + p.stat().st_size
    print(f"{len(files)} files, {total / 1e6:,.0f} MB")
    for k, v in sorted(top.items(), key=lambda kv: -kv[1]):
        print(f"  {k:28s} {v / 1e6:9,.1f} MB")
    if hits:
        print("\nREFUSING: possible credentials in files that would be packed:")
        for rel, why in hits:
            print(f"  {rel}: {why}")
        sys.exit(1)
    print("secret scan: no credentials in code/config; " + (f"{len(redactions)} documentation file(s) will be REDACTED in the archive copy: "
          + ", ".join(str(p.relative_to(ROOT)) for p in redactions) if redactions else "no redactions needed"))
    if a.dry_run:
        return files
    out = Path(a.out) if a.out else ROOT.parent / f"tmc_classifier_share_{date.today():%Y%m%d}.tar.gz"
    prefix = ROOT.name
    with tarfile.open(out, "w:gz", compresslevel=3) as tar:
        for p in files:
            arc = f"{prefix}/{p.relative_to(ROOT)}"
            if p in redactions:
                data = redact(p.read_text(encoding="utf-8", errors="ignore")).encode("utf-8")
                info = tarfile.TarInfo(arc)
                info.size, info.mtime, info.mode = len(data), p.stat().st_mtime, 0o644
                tar.addfile(info, io.BytesIO(data))
            else:
                tar.add(p, arcname=arc)
    print(f"wrote {out} ({out.stat().st_size / 1e6:,.0f} MB)")
    return files


if __name__ == "__main__":
    main()
