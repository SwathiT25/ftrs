"""One-off generator for data/taxonomy_v4/subtopic_keywords.json.

For each Category of the v4 taxonomy, asks the configured LLM for the news vocabulary that
identifies each of its sub-topics, and writes {sub_topic_code: [keywords]}. The file is meant to
be reviewed and edited by hand afterwards; taxonomy_v4.py falls back to words from the sentence
for any sub-topic missing from it.

    docker compose exec backend python -m summarizer_backend.scripts.generate_v4_keywords [--only-missing]
"""

from __future__ import annotations

import argparse
import json
import re
import sys
from concurrent.futures import ThreadPoolExecutor

from .._vendor.llm_client import make_llm_client
from ..services import taxonomy_v4

_SYSTEM = (
    "You build keyword lists for searching a news-article database with BM25. "
    "For each sub-topic, give 4-8 short search keywords or phrases (1-3 words each) that news "
    "articles about that kind of event actually contain: the specific nouns, verbs and common "
    "synonyms journalists use. Avoid words so generic they match unrelated news on their own "
    "(e.g. 'government', 'security', 'news', 'country', 'issue', 'threaten' alone). "
    "Return ONLY a JSON object mapping each sub-topic code to its list of keywords."
)


def _category_prompt(domain: dict, topic: dict, category: dict) -> str:
    lines = [
        f"Domain: {domain['name']}",
        f"Topic: {topic['name']}",
        f"Category: {category['name']}",
        "Sub-topics:",
    ]
    lines += [f"- {s['code']}: {s['name']}" for s in category["subtopics"]]
    return "\n".join(lines)


def _parse(content: str, codes: set[str]) -> dict[str, list[str]]:
    match = re.search(r"\{.*\}", content, re.DOTALL)
    if not match:
        return {}
    data = json.loads(match.group(0))
    result = {}
    for code, words in data.items():
        if code in codes and isinstance(words, list):
            cleaned = []
            for w in words:
                w = str(w).strip().lower()
                if w and w not in cleaned and len(w) <= 40:
                    cleaned.append(w)
            if cleaned:
                result[code] = cleaned[:8]
    return result


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--only-missing", action="store_true",
                        help="keep existing entries, generate only sub-topics not in the file yet")
    args = parser.parse_args()

    existing: dict[str, list[str]] = {}
    if taxonomy_v4._KEYWORDS_PATH.exists():
        existing = json.loads(taxonomy_v4._KEYWORDS_PATH.read_text(encoding="utf-8"))

    jobs = []
    for domain in taxonomy_v4.parse_taxonomy(taxonomy_v4._TAXONOMY_PATH.read_text(encoding="utf-8"))["domains"]:
        for topic in domain["topics"]:
            for category in topic["categories"]:
                todo = [s for s in category["subtopics"] if not (args.only_missing and s["code"] in existing)]
                if todo:
                    jobs.append((domain, topic, {**category, "subtopics": todo}))

    client = make_llm_client(max_tokens=1500)

    def run(job):
        domain, topic, category = job
        codes = {s["code"] for s in category["subtopics"]}
        for attempt in range(3):
            try:
                response = client.generate([
                    {"role": "system", "content": _SYSTEM},
                    {"role": "user", "content": _category_prompt(domain, topic, category)},
                ])
                got = _parse(response.content, codes)
                if got:
                    return got
            except Exception as exc:  # retried, then reported
                print(f"{category['code']}: attempt {attempt + 1} failed: {exc}", file=sys.stderr)
        print(f"{category['code']}: no keywords generated", file=sys.stderr)
        return {}

    result = dict(existing) if args.only_missing else {}
    with ThreadPoolExecutor(max_workers=6) as pool:
        for got in pool.map(run, jobs):
            result.update(got)

    ordered = {code: result[code] for code in sorted(result)}
    taxonomy_v4._KEYWORDS_PATH.write_text(json.dumps(ordered, indent=1, ensure_ascii=False) + "\n", encoding="utf-8")
    print(f"wrote {len(ordered)} sub-topic keyword lists to {taxonomy_v4._KEYWORDS_PATH}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
