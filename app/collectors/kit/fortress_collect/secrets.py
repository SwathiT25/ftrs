"""Secrets come from files (Docker secrets / SOPS-decrypted tmpfs), never from compose env lines.
A file is KEY=VALUE lines. Values are never logged; `redact()` masks them in any text."""
from __future__ import annotations
import os
from pathlib import Path

def secrets_dir() -> Path:
    return Path(os.environ.get("FC_SECRETS_DIR", "/run/secrets"))

def unquote(v: str) -> str:
    """Remove ONE pair of matching surrounding quotes. (Stripping quote characters from each end separately
    would cut the closing quote of a value like  host=x options='-c search_path=raw'.)"""
    v = v.strip()
    if len(v) >= 2 and v[0] == v[-1] and v[0] in "\"'":
        return v[1:-1]
    return v

def load(names: list[str]) -> dict[str, str]:
    out: dict[str, str] = {}
    for n in names:
        p = secrets_dir() / n
        if not p.is_file():
            raise FileNotFoundError(f"secret file {n!r} not found in {secrets_dir()}")
        for line in p.read_text(encoding="utf-8").splitlines():
            line = line.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            k, _, v = line.partition("=")
            out[k.strip()] = unquote(v)
    return out

def redact(text: str, values: list[str]) -> str:
    for v in sorted({v for v in values if len(v) >= 4}, key=len, reverse=True):
        text = text.replace(v, "***")
    return text
