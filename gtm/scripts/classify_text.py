#!/usr/bin/env python3
"""Classify articles from a file or the command line, fully OFFLINE: no database, no OpenSearch, no internet, no credentials.

Uses the same code as the production pipeline: tmc.classify.embed (BGE-M3 fresh encode, 8192-token recipe, float16 rounding) and
tmc.classify.a0_model.A0Ensemble (frozen 5-seed linear heads, checksum-verified, hierarchy-consistent decode). The encoder is read from
assets/hf_cache (shipped in this folder); nothing is downloaded.

    .venv/bin/python scripts/classify_text.py --input examples/sample_articles.jsonl --output predictions.csv
    .venv/bin/python scripts/classify_text.py --title "Headline" --content "Body text ..."          # one article, printed
    .venv/bin/python scripts/classify_text.py --selftest                                              # built-in smoke test

Input: .jsonl (one object per line) or .csv with columns title, content and optionally id. Output: .csv (default) or .jsonl.

What the columns mean (read README_CLASSIFY.md before relying on them):
  category_/topic_/domain_ id+name   production decode: category = argmax of the 105-way head; topic and domain are its parents.
  category_confidence, category_margin   top-1 probability and top-1 minus top-2.
  topic_id_by_mass, topic_mass, domain_id_by_mass, domain_mass   informational, topic-level view: sums of the category head's probabilities
        over a topic's / domain's categories. NO threshold is applied; the model has no abstain option.
  p_cat_d00, p_domain_head_d00, g0_in_scope   informational out-of-scope signals: probability mass on the 'Non-relevant' (D00) categories,
        the separate domain head's D00 probability, and whether today's gate g0 would keep the article (chosen domain is not D00).
        The model forces a real category onto most non-relevant articles, so a high category_confidence does NOT mean the article is relevant.
  warning   e.g. text shorter than the 300-character production minimum.
"""

import argparse
import csv
import json
import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

# Offline, from the encoder shipped in this folder. Must be set BEFORE torch / sentence_transformers / huggingface_hub are imported.
_LOCAL_HF = ROOT / "assets" / "hf_cache"
if _LOCAL_HF.is_dir() and not os.environ.get("TMC_USE_SYSTEM_HF_CACHE"):
    os.environ["HF_HUB_CACHE"] = str(_LOCAL_HF)
    os.environ["HF_HUB_OFFLINE"] = "1"
    os.environ["TRANSFORMERS_OFFLINE"] = "1"

MIN_CHARS = 300                      # production intake drops shorter content
SAMPLE = [
    dict(id="demo-1", title="Border clash leaves soldiers dead",
         content="Troops exchanged heavy fire along the disputed frontier overnight, and officials said several soldiers were killed and many more wounded. "
                 "The army accused the neighbouring state of shelling villages near the line of control, and talks between the two governments were suspended. "
                 "Residents of nearby towns spent the night in shelters while reinforcements were moved to the area."),
    dict(id="demo-2", title="Central bank raises interest rates again",
         content="The central bank raised its benchmark interest rate by half a percentage point on Thursday, citing persistent inflation and a weak currency. "
                 "Economists said the move would slow borrowing and could weigh on growth. Bond yields rose and the stock index closed lower, while the finance ministry "
                 "said it would review the fiscal outlook in the coming weeks."),
    dict(id="demo-3", title="Film festival awards its top prize",
         content="The 42nd international film festival closed on Saturday, and a quiet drama about a woman who starts a new life took the grand prize. "
                 "Critics praised the performances and the cinematography, and a student short shot in Mumbai screened in the shorts section. "
                 "Organisers said more than a hundred premieres were shown over ten days."),
]


def read_articles(path):
    p = Path(path)
    rows = []
    if not p.is_file():
        raise SystemExit(f"input file not found: {p}")
    if p.suffix.lower() == ".jsonl":
        for n, line in enumerate(p.read_text(encoding="utf-8").splitlines(), 1):
            if line.strip():
                try:
                    rows.append(json.loads(line))
                except ValueError as e:
                    raise SystemExit(f"{p}:{n}: not valid JSON ({e})")
    elif p.suffix.lower() == ".csv":
        with open(p, newline="", encoding="utf-8") as f:
            rows = list(csv.DictReader(f))
    else:
        raise SystemExit("input must be .jsonl or .csv")
    for i, r in enumerate(rows):
        r.setdefault("id", str(i + 1))
        if "content" not in r or "title" not in r:
            raise SystemExit(f"row {i + 1}: needs 'title' and 'content' fields")
    return rows


def classify(rows, encoder=None, model=None, device="auto", batch_size=2):
    """rows: dicts with title/content/id -> list of result dicts. ``encoder``/``model`` can be injected (tests)."""
    import numpy as np

    from tmc.classify import embed
    from tmc.classify.a0_model import A0Ensemble

    todo = [r for r in rows if embed.recipe_text(r.get("title"), r.get("content"))]
    model = model or A0Ensemble()
    results = {}
    if todo:
        enc = encoder or embed.FallbackEncoder(device=device, batch_size=batch_size)
        docs = [dict(title=r.get("title"), content=r.get("content")) for r in todo]
        E, sources = embed.embed_articles(docs, enc)
        P = model.probabilities(E)
        decoded = model.decode(P)
        nodes, CL = model.nodes, model.classes
        cats, topics, doms = CL["category"], CL["topic"], CL["domain"]
        c2t = np.array([topics.index(nodes[c]["parent"]) for c in cats])
        c2d = np.array([doms.index(nodes[topics[t]]["parent"]) for t in c2t])
        d00_cat = np.array([c.startswith("D00") for c in cats])
        d00_dom = doms.index("D00")
        for j, r in enumerate(todo):
            pc = P["category"][j]
            tmass = np.array([pc[c2t == k].sum() for k in range(len(topics))])
            dmass = np.array([pc[c2d == k].sum() for k in range(len(doms))])
            d = decoded[j]
            res = dict(
                id=r["id"], title=(r.get("title") or "").strip()[:200], n_chars=len((r.get("content") or "").strip()), embedding_source=sources[j],
                category_id=d["category_id"], category_name=nodes[d["category_id"]]["name"],
                topic_id=d["topic_id"], topic_name=nodes[d["topic_id"]]["name"],
                domain_id=d["domain_id"], domain_name=nodes[d["domain_id"]]["name"],
                subtopic_id=d["subtopic_id"], subtopic_name=nodes[d["subtopic_id"]]["name"],
                category_confidence=round(d["category_confidence"], 4), category_margin=round(d["category_margin"], 4),
                subtopic_confidence=round(d["subtopic_confidence"], 4), top3=json.dumps(d["top3"]),
                topic_id_by_mass=topics[int(tmass.argmax())], topic_mass=round(float(tmass.max()), 4),
                domain_id_by_mass=doms[int(dmass.argmax())], domain_mass=round(float(dmass.max()), 4),
                p_cat_d00=round(float(pc[d00_cat].sum()), 4), p_domain_head_d00=round(float(P["domain"][j][d00_dom]), 4),
                g0_in_scope=bool(d["domain_id"] != "D00"),
                head_domain_id=d["head_domain_id"], head_domain_conf=round(d["head_domain_conf"], 4),
                head_topic_id=d["head_topic_id"], head_topic_conf=round(d["head_topic_conf"], 4),
                warning="text shorter than the 300-character production minimum; treat the label as unreliable" if len((r.get("content") or "").strip()) < MIN_CHARS else "")
            results[id(r)] = res
    out = []
    for r in rows:
        out.append(results.get(id(r)) or dict(id=r["id"], title=(r.get("title") or "")[:200], n_chars=0, warning="empty title and content: not classified"))
    return out


def write_output(results, path):
    p = Path(path)
    cols = []
    for r in results:
        for k in r:
            if k not in cols:
                cols.append(k)
    try:
        if p.suffix.lower() == ".jsonl":
            p.write_text("\n".join(json.dumps(r, ensure_ascii=False) for r in results) + "\n", encoding="utf-8")
        else:
            with open(p, "w", newline="", encoding="utf-8") as f:
                w = csv.DictWriter(f, fieldnames=cols)
                w.writeheader()
                w.writerows(results)
    except OSError as e:
        raise SystemExit(f"cannot write {p}: {e.strerror or e}")


def print_summary(results):
    for r in results:
        if "category_id" not in r:
            print(f"- {r['id']}: {r.get('warning')}")
            continue
        print(f"- {r['id']}: {r['domain_id']} {r['domain_name']} > {r['topic_id']} {r['topic_name']} > {r['category_id']} {r['category_name']}\n"
              f"    confidence {r['category_confidence']:.2f}, margin {r['category_margin']:.2f}, topic mass {r['topic_mass']:.2f} ({r['topic_id_by_mass']}), "
              f"p(D00 categories) {r['p_cat_d00']:.2f}, domain-head p(D00) {r['p_domain_head_d00']:.2f}"
              + (f"\n    WARNING: {r['warning']}" if r["warning"] else ""))


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0], formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--input", help=".jsonl or .csv with title, content, optional id")
    ap.add_argument("--output", help="output .csv (default) or .jsonl; omit to print a summary only")
    ap.add_argument("--title", default="")
    ap.add_argument("--content", default="")
    ap.add_argument("--selftest", action="store_true", help="classify 3 built-in demo articles")
    ap.add_argument("--device", default="auto", choices=("auto", "cpu", "cuda"))
    ap.add_argument("--batch-size", type=int, default=2)
    ap.add_argument("--threads", type=int, default=8, help="CPU threads for torch")
    ap.add_argument("--limit", type=int, default=0)
    a = ap.parse_args(argv)
    if a.selftest:
        rows = [dict(r) for r in SAMPLE]
    elif a.input:
        rows = read_articles(a.input)
    elif a.title or a.content:
        rows = [dict(id="1", title=a.title, content=a.content)]
    else:
        ap.error("give --input, --title/--content or --selftest")
    if a.limit:
        rows = rows[:a.limit]
    try:
        import torch
        torch.set_num_threads(a.threads)
    except ImportError:                                            # hosted models: nothing to tune locally
        pass
    results = classify(rows, device=a.device, batch_size=a.batch_size)
    if a.output:
        write_output(results, a.output)
        print(f"wrote {len(results)} rows to {a.output}")
    print_summary(results)
    return results


if __name__ == "__main__":
    main()
