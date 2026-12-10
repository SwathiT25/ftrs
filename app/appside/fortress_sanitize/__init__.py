"""fortress-sanitize: check what the crawler brings back before the app (and its LLM prompts) use it (G-47).

The crawler zone is internet-facing; anything it stores may be hostile: script/HTML fragments, invisible or
direction-changing characters, text written to steer an LLM ("ignore previous instructions"), oversized blobs.
This library runs on the APP side, on rows pulled from landing, and returns the cleaned value plus flags.
It never raises on bad input: it cleans what it can and says what it found, so the importer can quarantine.

Flags (stable names, used in metrics and the quarantine table):
  html_stripped, script_removed, control_chars, invisible_chars, bidi_override, truncated,
  prompt_injection, bad_url_scheme, url_credentials, empty
SEVERE = flags that send a row to quarantine instead of the clean table.
"""
from __future__ import annotations
import html, re, unicodedata
from dataclasses import dataclass, field
from urllib.parse import urlsplit

__all__ = ["Result", "clean_text", "clean_url", "SEVERE"]

SEVERE = frozenset({"prompt_injection", "bidi_override", "url_credentials", "bad_url_scheme"})

_SCRIPT = re.compile(r"<(script|style|iframe|object|embed|noscript)\b[^>]*>.*?</\1\s*>", re.I | re.S)
_TAG = re.compile(r"<[^>]{1,2000}>")
_CONTROL = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]")
_INVISIBLE = re.compile(r"[​-‍⁠﻿­]")
_BIDI = re.compile(r"[‪-‮⁦-⁩]")
_WS = re.compile(r"[ \t]+")
_BLANKS = re.compile(r"\n{3,}")
# phrasing aimed at a model rather than a reader; kept short and specific to limit false positives on news text
_INJECTION = re.compile(
    r"(ignore\s+(all\s+)?(the\s+)?(previous|prior|above)\s+(instructions|prompts?)"
    r"|disregard\s+(all\s+)?(previous|prior|above)\s+instructions"
    r"|you\s+are\s+now\s+(in\s+)?(developer|dan|jailbreak)\s+mode"
    r"|reveal\s+(your|the)\s+system\s+prompt"
    r"|<\|im_(start|end)\|>|<\|system\|>|\[/?INST\]|<<SYS>>"
    r"|^\s*(system|assistant)\s*:\s)", re.I | re.M)


@dataclass
class Result:
    value: str | None
    flags: list[str] = field(default_factory=list)

    @property
    def severe(self) -> bool:
        return any(f in SEVERE for f in self.flags)


def clean_text(text: str | None, max_chars: int = 200_000) -> Result:
    if text is None or not str(text).strip():
        return Result(None, ["empty"])
    s, flags = str(text), []
    raw_injection = bool(_INJECTION.search(s))   # before tag stripping: model tokens look like tags
    if _SCRIPT.search(s):
        s = _SCRIPT.sub(" ", s); flags.append("script_removed")
    if _TAG.search(s):
        s = _TAG.sub(" ", s); flags.append("html_stripped")
    s = html.unescape(s)
    if _BIDI.search(s):
        s = _BIDI.sub("", s); flags.append("bidi_override")
    if _INVISIBLE.search(s):
        s = _INVISIBLE.sub("", s); flags.append("invisible_chars")
    if _CONTROL.search(s):
        s = _CONTROL.sub(" ", s); flags.append("control_chars")
    s = unicodedata.normalize("NFC", s).replace("\r\n", "\n").replace("\r", "\n")
    s = _BLANKS.sub("\n\n", "\n".join(_WS.sub(" ", line).strip() for line in s.split("\n"))).strip()
    if raw_injection or _INJECTION.search(s):
        flags.append("prompt_injection")
    if len(s) > max_chars:
        s = s[:max_chars]; flags.append("truncated")
    if not s:
        return Result(None, flags + ["empty"])
    return Result(s, flags)


def clean_url(url: str | None) -> Result:
    if not url or not str(url).strip():
        return Result(None, ["empty"])
    u = str(url).strip()
    try:
        p = urlsplit(u)
    except ValueError:
        return Result(None, ["bad_url_scheme"])
    if p.scheme.lower() not in ("http", "https") or not p.hostname:
        return Result(None, ["bad_url_scheme"])
    if p.username or p.password:
        return Result(None, ["url_credentials"])
    flags = []
    if _CONTROL.search(u) or _INVISIBLE.search(u) or _BIDI.search(u):
        return Result(None, ["bad_url_scheme"])
    return Result(u, flags)
