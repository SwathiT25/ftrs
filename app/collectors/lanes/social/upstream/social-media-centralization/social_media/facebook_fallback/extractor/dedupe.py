"""Small helpers that guarantee every piece of data is stored ONCE."""
from __future__ import annotations

import hashlib
import re
import unicodedata
from urllib.parse import urlparse


def collapse_repeated_text(text: str | None) -> str | None:
    """'A\\nB\\nA\\nB' -> 'A\\nB'. Fixes post text that was captured 2-6 times.

    Compares non-empty lines only, so blank-line spacing does not hide a repeat.
    Very short repeats (< 20 chars) are left alone to avoid touching real text like "ha\\nha".
    """
    if not text:
        return text
    t = text.strip()
    lines = t.split("\n")
    idx = [i for i, l in enumerate(lines) if l.strip()]
    norm = [re.sub(r"\s+", " ", lines[i]).strip() for i in idx]
    n = len(norm)
    for rep in range(min(n, 6), 1, -1):
        if n % rep:
            continue
        size = n // rep
        block = norm[:size]
        if len(" ".join(block)) < 20:
            continue
        if all(norm[k * size:(k + 1) * size] == block for k in range(rep)):
            return "\n".join(lines[: idx[size - 1] + 1]).strip()
    return t


def canonical_media_key(url: str | None) -> str | None:
    """Identity of a media file ignoring signed query strings (oh=, _nc_gid=, stp=...).

    Facebook serves the same picture under many URLs that differ only in the query.
    """
    if not url:
        return None
    p = urlparse(url)
    host = p.netloc.lower()
    if host.endswith("fbcdn.net"):
        return p.path
    return host + p.path


def is_ui_asset(url: str | None) -> bool:
    """Facebook's own interface images/sprites (login banner, icons) - never post or comment media."""
    return bool(url) and "/rsrc.php/" in url


def text_fingerprint(text: str | None) -> str | None:
    if not text:
        return None
    t = unicodedata.normalize("NFKC", text).lower()
    t = re.sub(r"\s+", " ", t).strip()
    return hashlib.sha1(t.encode("utf-8")).hexdigest()[:16] if t else None


def unique_list(seq, key=lambda x: x) -> list:
    seen, out = set(), []
    for item in seq or []:
        k = key(item)
        if k in seen:
            continue
        seen.add(k)
        out.append(item)
    return out


def record_id(source_url: str | None, post_id: str | None) -> str | None:
    """Stable system id for a record (distinct from Facebook's post_id)."""
    if not post_id:
        return None
    return "fbr_" + hashlib.sha1(f"{source_url}|{post_id}".encode("utf-8")).hexdigest()[:16]
