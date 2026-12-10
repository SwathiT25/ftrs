"""Case-insensitive keyword matching.

keywords.json formats accepted
  1) {"TREND_KEYWORDS": [{"id": 1, "keyword": "76 GA", "category": "military", "enabled": true}, ...]}
  2) legacy {"military": ["army", ...], "aviation": [...]}

Matching rules
  * case-insensitive, Unicode-normalised (curly quotes -> straight, NFKC)
  * Latin keywords match WHOLE words/phrases ("ship" ≠ "relationship"); optional plural suffix
  * keywords containing non-Latin scripts (Bengali, Hindi, Burmese, Chinese...) use substring match
  * "Name (ACRONYM)" is matched as the full string, as "Name" and as "ACRONYM"
"""
from __future__ import annotations

import json
import re
import unicodedata
from dataclasses import dataclass, field
from pathlib import Path

_PAREN = re.compile(r"^(?P<base>.*?)\s*\((?P<inner>[^)]*)\)\s*$")


def normalize(text: str) -> str:
    text = unicodedata.normalize("NFKC", text or "")
    text = text.replace("\u2019", "'").replace("\u2018", "'").replace("\u201c", '"').replace("\u201d", '"')
    return text


def _is_latin_only(s: str) -> bool:
    return all(ord(ch) < 0x0250 or not ch.isalpha() for ch in s)


def _variants(keyword: str) -> list[str]:
    kw = normalize(keyword).strip()
    out = [kw]
    m = _PAREN.match(kw)
    if m:
        for part in (m.group("base"), m.group("inner")):
            part = part.strip()
            if len(part) >= 2 and part not in out:
                out.append(part)
    return out


def _compile(variant: str, match_plural: bool) -> re.Pattern:
    if not _is_latin_only(variant):
        return re.compile(re.escape(variant), re.IGNORECASE)
    body = r"\s+".join(re.escape(p) for p in variant.split())
    if match_plural and variant[-1].isalpha():
        body += r"(?:s|es)?"
    return re.compile(rf"(?<!\w){body}(?!\w)", re.IGNORECASE | re.UNICODE)


@dataclass
class Rule:
    id: int | None
    keyword: str
    category: str
    patterns: list[re.Pattern] = field(default_factory=list)


class KeywordClassifier:
    def __init__(self, entries: list[dict], match_plural: bool = True):
        self.rules: list[Rule] = []
        for i, e in enumerate(entries, 1):
            if not e.get("enabled", True):
                continue
            kw = str(e.get("keyword", "")).strip()
            if not kw:
                continue
            rule = Rule(e.get("id", i), kw, e.get("category") or "general")
            rule.patterns = [_compile(v, match_plural) for v in _variants(kw)]
            self.rules.append(rule)

    @staticmethod
    def parse_keywords_file(path: str | Path) -> list[dict]:
        data = json.loads(Path(path).read_text(encoding="utf-8"))
        if isinstance(data, dict) and isinstance(data.get("TREND_KEYWORDS"), list):
            return data["TREND_KEYWORDS"]
        if isinstance(data, dict):  # legacy {category: [words]}
            entries, n = [], 0
            for cat, words in data.items():
                for w in words:
                    n += 1
                    entries.append({"id": n, "keyword": w, "category": cat, "enabled": True})
            return entries
        raise ValueError("keywords.json must contain TREND_KEYWORDS or a {category: [words]} object")

    @classmethod
    def from_file(cls, path: str | Path, match_plural: bool = True) -> "KeywordClassifier":
        return cls(cls.parse_keywords_file(path), match_plural)

    def __len__(self) -> int:
        return len(self.rules)

    def matches_keyword(self, keyword: str, text: str | None) -> bool:
        """True if the post text really contains this specific keyword (used to verify search results)."""
        if not text:
            return False
        haystack = normalize(text)
        return any(any(p.search(haystack) for p in r.patterns) for r in self.rules if r.keyword == keyword)

    def classify(self, text: str | None) -> dict:
        """-> {"keywords": [...], "matched_keyword_ids": [...], "category": [...]}"""
        result = {"keywords": [], "matched_keyword_ids": [], "category": []}
        if not text:
            return result
        haystack = normalize(text)
        for rule in self.rules:
            if any(p.search(haystack) for p in rule.patterns):
                if rule.keyword not in result["keywords"]:
                    result["keywords"].append(rule.keyword)
                    result["matched_keyword_ids"].append(rule.id)
                if rule.category not in result["category"]:
                    result["category"].append(rule.category)
        return result
