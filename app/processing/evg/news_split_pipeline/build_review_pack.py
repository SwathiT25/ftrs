"""Build blind review packs (no Gemma output, anonymised ids) and, with --compare, compare packs that include Gemma's output.
outputs/review/blind_<Dxx>.md   : guideline + instructions + numbered units per article (anonymous ids T001..)
outputs/review/compare_<Dxx>.md : same + Gemma's items/domain/entities (written only after blind passes are saved)
outputs/review/id_map.json      : private map T### -> real article_id/meta (never shown to reviewers)"""
import json, sys, pathlib
import config, prompts
from preprocess import prepare, render_units

REV = config.OUT / "review"; REV.mkdir(exist_ok=True, parents=True)
arts = json.loads((config.OUT / "trial_articles.json").read_text())
id_map = {}
for i, a in enumerate(arts, 1):
    id_map[f"T{i:03d}"] = {"article_id": a["article_id"], "meta": a["meta"]}
(REV / "id_map.json").write_text(json.dumps(id_map, ensure_ascii=False, indent=1))

DOMLIST = "\n".join(f"- {k}: {v}" for k, v in prompts.DOMAINS.items())
TOPICS = "\n".join(f"- {k}: {v}" for k, v in prompts.TOPICS.items())
ENT = json.loads((config.ROOT / "entity_types.json").read_text())

INSTR = f"""# Blind segmentation / domain / entity review

You are an independent reviewer. For EACH article below, do the task yourself from the text only.

## Guideline (follow exactly)
{prompts.GUIDELINE}

## Domains
{DOMLIST}

## Topics
{TOPICS}

## Entity types
Core (all items): {ENT['core']}
Domain-specific: {json.dumps(ENT['domains'])}

## Your output
For each article write one object. Output a single JSON list (and nothing else) to the file you are told. Each element:
{{"id": "T001",
  "reasoning": "<=50 words",
  "items": [{{"item_id": 1, "start_unit": 1, "end_unit": 5, "kind": "news" | "non_news", "headline": "<=12 words"}}],
  "n_news_items": <int>,
  "item_domains": [{{"item_id": 1, "primary_domain": "D0x", "topic_id": "D0x.T0y"}}],
  "key_entities": [{{"item_id": 1, "type": "<type>", "text": "<exact mention>"}}]}}
Rules: ranges must cover units 1..n exactly once, in order. Give 6-12 key_entities per news item (the most important ones, not exhaustive). Do not guess outside the text.
"""


def article_block(tid, a):
    _, units = prepare(a["text"])
    return units, f"\n\n---\n## ARTICLE {tid}\nTITLE: {a['title'] or '(none)'}\n{render_units(units)}\n"


def main(compare=False, passname=""):
    by_dom = {}
    for tid, a in zip(id_map, arts):
        by_dom.setdefault(a["meta"]["domain"], []).append((tid, a))
    res = {}
    if compare:
        for r in json.loads((config.OUT / "run_trial/all_results.json").read_text()):
            res[r["article_id"]] = r
    for dom, lst in sorted(by_dom.items()):
        body = INSTR + (f"\n(Review set for domain {dom}; {len(lst)} articles. Write your JSON to the output path given in your task.)\n")
        for tid, a in lst:
            units, blk = article_block(tid, a)
            body += blk
            if compare:
                r = res.get(a["article_id"], {})
                g = {"status": r.get("status"), "flags": r.get("flags"), "n_news_items": r.get("n_news_items"),
                     "non_news_ranges": r.get("non_news_ranges"),
                     "items": [{"item_id": it["item_id"], "ranges": it["ranges"], "headline": it["headline"],
                                "domain": (it.get("domain") or {}).get("primary_domain"), "topic": (it.get("domain") or {}).get("topic_id"),
                                "events": [e["trigger"] for e in (it.get("extraction") or {}).get("events", [])],
                                "entities": [(e["type"], e["text"], e["evidence"][:140]) for e in (it.get("extraction") or {}).get("entities", [])]}
                               for it in r.get("items", [])]}
                body += f"\n### GEMMA OUTPUT for {tid}\n```json\n{json.dumps(g, ensure_ascii=False, indent=1)}\n```\n"
        (REV / f"{'compare' if compare else 'blind'}_{dom}.md").write_text(body)
    print("wrote", len(by_dom), "packs;", len(arts), "articles")


if __name__ == "__main__":
    main(compare="--compare" in sys.argv)
