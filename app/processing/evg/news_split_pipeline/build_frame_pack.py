"""Blind actor-frame review packs. For each dev article the REFERENCE news items (majority of the 3 Claude segmentation passes)
are shown as numbered units; reviewers fill date / initiators / targets / all applicable domains. No Gemma output is included.
Writes outputs/frame_blind/frame_<Dxx>.md and outputs/frame_blind/ref_items.json (private)."""
import json, collections, sys
import config, prompts
from preprocess import prepare, render_units
from metrics_ref import reference_items   # shared helper

OUT = config.OUT / "frame_blind"; OUT.mkdir(exist_ok=True, parents=True)
idm = json.loads((config.OUT / "review/id_map.json").read_text())
arts = {a["article_id"]: a for a in json.loads((config.OUT / "trial_articles.json").read_text())}
ref = reference_items()                      # tid -> list of {item_id, ranges}
(OUT / "ref_items.json").write_text(json.dumps(ref, indent=1))

DOMLIST = "\n".join(f"- {k}: {v}" for k, v in prompts.DOMAINS.items())
TOPICS = "\n".join(f"- {k}: {v}" for k, v in prompts.TOPICS.items())
INSTR = f"""# Blind actor-frame and domain review

You are an independent reviewer. The news items of each article are ALREADY separated for you (ITEM blocks below). For EACH item, from its text only, give:
- date: ONE date or time expression of the main event, copied exactly as written and as short as possible ("Sunday", "October 25", "last week"). JSON null if the item gives none. Prefer an explicit date or weekday over "today"/"this morning".
- initiators: who performs, orders, announces or claims the MAIN action of the item (for a statement: the speaker/issuer; passive voice: the agent). Each as {{"name": <actor as written>, "location": <the country/region/city the ACTOR IS FROM or BASED IN, only if the item states it for that actor, else null>}}. Prefer the most specific named actor ("US President Donald Trump" over "The US").
- targets: who or what the action is directed at or directly affects (attacked, arrested, sanctioned, addressed, criticised party). Same format. Empty list if none (e.g. a statement with no addressee).
- domains: EVERY domain the item belongs to, primary first. Include a second or third domain only if a substantial part of the item (about a quarter or more) is about that subject. Each as {{"domain": "D0x", "topic_id": "D0x.T0y"}}. Use D00 alone when the item is out of scope.
Everything is optional: nothing mentioned means null / empty list. Never use outside knowledge. A location is NOT where the event happened.

## Domains
{DOMLIST}

## Topics
{TOPICS}

## Output
A single valid JSON list (no prose, no fences). One element per ARTICLE:
{{"id": "T001", "items": [{{"item_id": 1, "date": "Sunday" | null, "initiators": [{{"name": "...", "location": "..." | null}}], "targets": [...], "domains": [{{"domain": "D01", "topic_id": "D01.T07"}}]}}]}}
Use the item_id shown in each ITEM block.
"""

by_dom = collections.defaultdict(list)
for tid, m in idm.items():
    by_dom[m["meta"]["domain"]].append(tid)
for dom, tids in sorted(by_dom.items()):
    body = INSTR + f"\n(Domain pack {dom}: {len(tids)} articles.)\n"
    for tid in tids:
        a = arts[idm[tid]["article_id"]]
        _, units = prepare(a["text"])
        body += f"\n\n---\n## ARTICLE {tid}\nTITLE: {a['title'] or '(none)'}\n"
        for it in ref[tid]:
            chosen = [u for s, e in it["ranges"] for u in units[s - 1:e]]
            body += f"\n### ITEM {it['item_id']} of {tid} (units {it['ranges']})\n{render_units(chosen)}\n"
    (OUT / f"frame_{dom}.md").write_text(body)
print("packs:", len(by_dom), "| articles:", len(idm), "| reference items:", sum(len(v) for v in ref.values()))
