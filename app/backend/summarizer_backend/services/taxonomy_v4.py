"""BERT Semantic Hierarchy v4 event taxonomy -- the taxonomy the Summarizer pages offer.

Domain (D01) -> Topic (D01.T01) -> Category (D01.T01.C01) -> Sub-Topic (D01.T01.C01.S01),
parsed from data/taxonomy_v4/bert_semantic_hierarchy_v4.md (Part 1 only; the file's Part 2
"Strategic Actor Dimension" is deliberately not used). File-based and cached in memory: no
taxonomy tables, so the taxonomy is versioned with the code.

Selecting any node selects every sub-topic beneath it (expand). Each sub-topic is searched two
ways (search_specs): BM25 over a short keyword list and dense/ANN over its own sentence, which
is also what candidates are reranked against. The keyword lists live in
data/taxonomy_v4/subtopic_keywords.json (generated once with the LLM, human-editable); a
sub-topic missing there falls back to words taken from its sentence.

The older 3-level "Terrorism & Militancy" taxonomy (taxonomy_store.py) is kept only for alert
sessions that already selected it.
"""

from __future__ import annotations

import json
import logging
import os
import re
from functools import lru_cache
from pathlib import Path

from .taxonomy_store import _derive_keywords

logger = logging.getLogger("backend.taxonomy_v4")

_DIR = Path(__file__).resolve().parents[1] / "data" / "taxonomy_v4"
_TAXONOMY_PATH = _DIR / "bert_semantic_hierarchy_v4.md"
_KEYWORDS_PATH = _DIR / "subtopic_keywords.json"

_DOMAIN_RE = re.compile(r"^###\s+(D\d{2})\s+·\s+(.+?)\s*$")
_TOPIC_RE = re.compile(r"^####\s+(D\d{2}\.T\d{2})\s+—\s+(.+?)\s*$")
_CATEGORY_RE = re.compile(r"^\*\*(D\d{2}\.T\d{2}\.C\d{2})\s+—\s+(.+?)\*\*\s*$")
_SUBTOPIC_RE = re.compile(r"^-\s+\*\*(D\d{2}\.T\d{2}\.C\d{2}\.S\d{2})\*\*\s+—\s+(.+?)\s*$")
_ANNOTATION_RE = re.compile(r"\s*\[[^\]]*\]")
_CODE_RE = re.compile(r"^D\d{2}(\.T\d{2}(\.C\d{2}(\.S\d{2})?)?)?$")
# Domains in the file that are not offered or searched: D00 "Non-relevant / Other" is a
# classifier catch-all ("no relevant event", "undeterminable"), not something to monitor.
EXCLUDED_DOMAINS = frozenset({"D00"})
# Most sub-topics one search runs (each is a BM25 + a dense search): a whole domain is ~60.
MAX_LEAVES = int(os.environ.get("SUMMARIZER_TAXONOMY_MAX_LEAVES", "120"))


def _clean(name: str) -> tuple[str, bool]:
    """Name without the file's bracketed notes ("[catch-all]", "[new category — from ...]"),
    and whether it was marked catch-all."""
    catch_all = "[catch-all]" in name
    return _ANNOTATION_RE.sub("", name).strip(), catch_all


def parse_taxonomy(markdown_text: str, keywords: dict[str, list[str]] | None = None) -> dict:
    """{"domains": [{code, name, topics: [{code, name, categories: [{code, name, subtopics:
    [{code, name, catch_all, keywords}]}]}]}]}. Stops at "## Part 2"; EXCLUDED_DOMAINS are left out."""
    keywords = keywords or {}
    domains: list[dict] = []
    domain = topic = category = None
    for raw in markdown_text.splitlines():
        line = raw.strip()
        if line.startswith("## Part 2"):
            break
        if m := _DOMAIN_RE.match(line):
            name, _ = _clean(m.group(2))
            domain = {"code": m.group(1), "name": name, "topics": []}
            if m.group(1) not in EXCLUDED_DOMAINS:
                domains.append(domain)
            topic = category = None
        elif (m := _TOPIC_RE.match(line)) and domain is not None:
            name, _ = _clean(m.group(2))
            topic = {"code": m.group(1), "name": name, "categories": []}
            domain["topics"].append(topic)
            category = None
        elif (m := _CATEGORY_RE.match(line)) and topic is not None:
            name, _ = _clean(m.group(2))
            category = {"code": m.group(1), "name": name, "subtopics": []}
            topic["categories"].append(category)
        elif (m := _SUBTOPIC_RE.match(line)) and category is not None:
            code = m.group(1)
            name, catch_all = _clean(m.group(2))
            category["subtopics"].append({
                "code": code,
                "name": name,
                "catch_all": catch_all,
                "keywords": list(keywords.get(code) or _derive_keywords(name)),
            })
    return {"domains": domains}


@lru_cache(maxsize=1)
def get_tree() -> dict:
    """The parsed taxonomy with its keyword lists (cached for the process lifetime)."""
    keywords: dict[str, list[str]] = {}
    if _KEYWORDS_PATH.exists():
        try:
            keywords = json.loads(_KEYWORDS_PATH.read_text(encoding="utf-8"))
        except ValueError:
            logger.exception("taxonomy v4: %s is not valid JSON; using sentence-derived keywords",
                             _KEYWORDS_PATH)
    return parse_taxonomy(_TAXONOMY_PATH.read_text(encoding="utf-8"), keywords)


@lru_cache(maxsize=1)
def _index() -> tuple[dict[str, dict], dict[str, list[dict]], dict[str, str]]:
    """(code -> node, code -> sub-topics beneath it in taxonomy order, code -> display path)."""
    nodes: dict[str, dict] = {}
    leaves: dict[str, list[dict]] = {}
    paths: dict[str, str] = {}
    for domain in get_tree()["domains"]:
        nodes[domain["code"]] = domain
        leaves[domain["code"]] = []
        for topic in domain["topics"]:
            nodes[topic["code"]] = topic
            leaves[topic["code"]] = []
            for category in topic["categories"]:
                nodes[category["code"]] = category
                leaves[category["code"]] = []
                for sub in category["subtopics"]:
                    nodes[sub["code"]] = sub
                    leaves[sub["code"]] = [sub]
                    for parent in (domain, topic, category):
                        leaves[parent["code"]].append(sub)
                    paths[sub["code"]] = " › ".join(
                        n["name"] for n in (domain, topic, category, sub)
                    )
    return nodes, leaves, paths


def unknown_codes(codes) -> list[str]:
    """Codes that aren't in the taxonomy (for request validation)."""
    nodes, _, _ = _index()
    return [c for c in codes or [] if c not in nodes]


def expand(codes) -> list[dict]:
    """Every sub-topic selected by `codes` -- a Domain, Topic or Category code selects all the
    sub-topics beneath it -- deduplicated, in taxonomy order."""
    _, leaves, _ = _index()
    seen: set[str] = set()
    result: list[dict] = []
    for code in codes or []:
        for sub in leaves.get(code, []):
            if sub["code"] not in seen:
                seen.add(sub["code"])
                result.append(sub)
    order = {code: i for i, code in enumerate(_index()[0])}
    return sorted(result, key=lambda s: order[s["code"]])


def search_specs(codes, max_leaves: int | None = MAX_LEAVES) -> tuple[list[dict], bool]:
    """([{code, label, path, bm25: [keywords], dense: sentence}], truncated) for the selected
    codes -- what search_and_summarize runs: BM25 over `bm25`, dense/ANN over `dense`, and
    reranking against `dense`. `label` is what a matching article is tagged with."""
    _, _, paths = _index()
    subs = expand(codes)
    truncated = max_leaves is not None and len(subs) > max_leaves
    if truncated:
        subs = subs[:max_leaves]
    return [
        {
            "code": sub["code"],
            "label": sub["name"],
            "path": paths[sub["code"]],
            "bm25": sub["keywords"],
            "dense": sub["name"],
        }
        for sub in subs
    ], truncated


def is_v4_code(code: str) -> bool:
    return bool(_CODE_RE.match(code or ""))


def describe(codes, limit: int = 4) -> str:
    """Human-readable names of the selected codes, e.g. for an email subject or history row:
    "Diplomatic & Economic Threats; Maritime Security & Operations (+2 more)"."""
    nodes, _, _ = _index()
    names = [nodes[c]["name"] for c in codes or [] if c in nodes]
    if len(names) > limit:
        return "; ".join(names[:limit]) + f" (+{len(names) - limit} more)"
    return "; ".join(names)
