"""Reference = majority of the 3 blind Claude passes (sonnetA, sonnetB, opus). Scores Gemma against it.
Outputs outputs/trial_metrics.json and outputs/trial_per_article.xlsx. Claude-verified, NOT human-validated."""
import json, re, collections, itertools, pathlib, sys
import pandas as pd
import config
from validators import norm

OUT = config.OUT
from metrics_ref import available_revs
REVS = available_revs()
idm = json.loads((OUT / "review/id_map.json").read_text())
RUN = sys.argv[1] if len(sys.argv) > 1 else "run_trial"
gem = {r["article_id"]: r for r in json.loads((OUT / RUN / "all_results.json").read_text())}

blind = {r: {} for r in REVS}
for r in REVS:
    for d in range(1, 10):
        f = OUT / f"review_out/blind_{r}_D0{d}.json"
        if f.exists():
            for x in json.loads(f.read_text()):
                blind[r][x["id"]] = x


def news_items(x):
    """-> list of dict(item_id, ranges[(s,e)], units set)"""
    g = collections.OrderedDict()
    for r in sorted(x["items"], key=lambda r: r["start_unit"]):
        if r["kind"] == "news":
            g.setdefault(r["item_id"], []).append((r["start_unit"], r["end_unit"]))
    return [{"item_id": k, "ranges": v} for k, v in g.items()]


def starts(items):
    return sorted(min(s for s, e in it["ranges"]) for it in items)


def f1_boundaries(a, b, tol=1):
    """boundaries = starts of news items after the first; match within +-tol units."""
    a, b = a[1:], b[1:]
    if not a and not b:
        return 1.0, 1.0, 1.0
    used, tp = set(), 0
    for x in a:
        for j, y in enumerate(b):
            if j not in used and abs(x - y) <= tol:
                used.add(j); tp += 1; break
    p = tp / len(a) if a else 1.0
    r = tp / len(b) if b else 1.0
    return p, r, (2 * p * r / (p + r) if p + r else 0.0)


def main_domain(items_with_dom):
    """article-level domain = domain of the item with most units"""
    best, bl = None, -1
    for dom, ranges in items_with_dom:
        n = sum(e - s + 1 for s, e in ranges)
        if n > bl:
            best, bl = dom, n
    return best


def reviewer_domain(x):
    doms = {d["item_id"]: d["primary_domain"] for d in x.get("item_domains", [])}
    return main_domain([(doms.get(it["item_id"]), it["ranges"]) for it in news_items(x)])


def gemma_domain(g):
    return main_domain([((it.get("domain") or {}).get("primary_domain"), it["ranges"]) for it in g.get("items", [])])


def kappa(a, b):
    n = len(a)
    if n == 0:
        return float("nan")
    po = sum(x == y for x, y in zip(a, b)) / n
    ca, cb = collections.Counter(a), collections.Counter(b)
    pe = sum(ca[k] * cb[k] for k in set(ca) | set(cb)) / (n * n)
    return (po - pe) / (1 - pe) if pe < 1 else 1.0


rows = []
for tid, m in idm.items():
    aid, meta = m["article_id"], m["meta"]
    g = gem.get(aid, {})
    revs = {r: blind[r].get(tid) for r in REVS}
    if not all(revs.values()):
        continue
    counts = {r: len(news_items(x)) for r, x in revs.items()}
    cnt = collections.Counter(counts.values())
    ref_n, ref_votes = cnt.most_common(1)[0]
    unanimous = len(cnt) == 1
    ref_rev = next(r for r in ("opus", "sonnetA", "sonnetB") if r in REVS and counts[r] == ref_n)
    ref_items = news_items(revs[ref_rev])
    g_items = g.get("items", [])
    g_starts = sorted(min(s for s, e in it["ranges"]) for it in g_items)
    p, r_, f = f1_boundaries(g_starts, starts(ref_items))
    ref_doms = [reviewer_domain(x) for x in revs.values()]
    ref_dom = collections.Counter(ref_doms).most_common(1)[0][0]
    # key-entity recall: entities named by >=2 reviewers (normalised text), found among Gemma entities (text or evidence)
    ent_votes = collections.Counter()
    for x in revs.values():
        for t in {norm(e["text"]) for e in x.get("key_entities", [])}:
            ent_votes[t] += 1
    consensus = [t for t, c in ent_votes.items() if c >= 2 and len(t) > 2]
    g_ent = [norm(e["text"]) for it in g_items for e in (it.get("extraction") or {}).get("entities", [])]
    g_blob = " || ".join(g_ent)
    hit = sum(1 for t in consensus if t in g_blob or any(t in e or e in t for e in g_ent))
    rows.append({
        "tid": tid, "article_id": aid, "stratum": meta["stratum"], "domain_set": meta["domain"], "presumed_truth": meta.get("truth"),
        "docx_blocks": meta.get("docx_blocks"), "gemma_status": g.get("status"), "gemma_n": g.get("n_news_items"),
        **{f"n_{r}": counts[r] for r in REVS},
        "ref_n": ref_n, "reviewers_unanimous_n": unanimous,
        "count_match": g.get("n_news_items") == ref_n,
        "boundary_p": round(p, 3), "boundary_r": round(r_, 3), "boundary_f1": round(f, 3),
        "gemma_domain": gemma_domain(g), "ref_domain": ref_dom, "domain_match": gemma_domain(g) == ref_dom,
        **{f"dom_{r}": ref_doms[i] for i, r in enumerate(REVS)},
        "stored_domain": meta["domain"], "consensus_entities": len(consensus), "gemma_entity_hits": hit,
        "entity_recall": round(hit / len(consensus), 3) if consensus else None,
        "dropped_rows": sum(len(it.get("dropped", [])) for it in g_items),
        "needs_adjudication": (g.get("n_news_items") != ref_n) or (gemma_domain(g) != ref_dom) or (not unanimous),
    })
df = pd.DataFrame(rows)

def rate(s): return round(float(s.mean()), 3) if len(s) else None

summary = {"run": RUN, "n_articles": len(df), "label": "Claude-verified (3 blind passes, majority reference); NOT human-validated"}
summary["overall"] = {"gemma_count_matches_reference": rate(df.count_match), "always_1_baseline": rate(df.ref_n == 1),
                      "domain_match_vs_ref": rate(df.domain_match), "mean_boundary_f1": rate(df.boundary_f1),
                      "mean_entity_recall_vs_consensus": rate(df.entity_recall.dropna()),
                      "reviewers_unanimous_on_count": rate(df.reviewers_unanimous_n)}
multi = df[df.ref_n >= 2]
summary["multi_story_subset(ref_n>=2)"] = {"n": len(multi), "gemma_count_match": rate(multi.count_match),
                                           "gemma_splits_when_ref_splits": rate(multi.gemma_n >= 2),
                                           "mean_boundary_f1": rate(multi.boundary_f1)}
single = df[df.ref_n == 1]
summary["single_story_subset(ref_n==1)"] = {"n": len(single), "gemma_oversplit_rate": rate(single.gemma_n >= 2)}
summary["by_stratum"] = {s: {"n": len(g), "count_match": rate(g.count_match), "domain_match": rate(g.domain_match),
                             "gemma_mean_n": round(float(g.gemma_n.mean()), 2), "ref_mean_n": round(float(g.ref_n.mean()), 2)}
                         for s, g in df.groupby("stratum")}
ctrl = df[df.stratum.isin(["control_diff", "control_same"])]
summary["controls"] = {"vs_presumed_truth": rate(ctrl.gemma_n == ctrl.presumed_truth), "vs_reference": rate(ctrl.count_match),
                       "reference_agrees_with_presumed_truth": rate(ctrl.ref_n == ctrl.presumed_truth)}
core = df[df.stratum == "core"]
summary["docx_heuristic_vs_reference(core)"] = {"n": len(core), "docx_count_match": rate(core.docx_blocks == core.ref_n),
                                                "gemma_count_match": rate(core.count_match)}
# judge self-agreement
pairs = list(itertools.combinations(REVS, 2))
summary["judge_agreement"] = {
    "count_exact": {f"{a}-{b}": rate(df[f"n_{a}"] == df[f"n_{b}"]) for a, b in pairs},
    "domain_kappa": {f"{a}-{b}": round(kappa(df[f"dom_{a}"].tolist(), df[f"dom_{b}"].tolist()), 3) for a, b in pairs},
}
summary["gemma_vs_ref_domain_kappa"] = round(kappa(df.gemma_domain.tolist(), df.ref_domain.tolist()), 3)
summary["gemma_domain_vs_stored_label_agreement"] = rate(df.gemma_domain == df.stored_domain)
summary["needs_adjudication"] = int(df.needs_adjudication.sum())
summary["gemma_dropped_ungrounded_rows"] = int(df.dropped_rows.sum())
(OUT / f"metrics_{RUN}.json").write_text(json.dumps(summary, indent=1))
df.to_excel(OUT / f"per_article_{RUN}.xlsx", index=False)
print(json.dumps(summary, indent=1))
