"""Baseline classification metrics: predictions (article_label) vs reference labels (validation_label).

Pure functions over lists of dicts so they can be unit-tested without a database. Nothing here tunes or changes
anything; the gate is taken as given. ECE uses the project's existing definition (15 equal-width bins,
TM_Data/imbalance/metrics_b.py:ece).
"""

from collections import Counter

import numpy as np

LEVELS = ("domain", "topic", "category", "subtopic")
D00 = "D00"


def ece(conf, correct, bins=15):
    conf, correct = np.asarray(conf, dtype=float), np.asarray(correct, dtype=float)
    edges = np.linspace(0, 1, bins + 1)
    idx = np.clip(np.digitize(conf, edges[1:-1]), 0, bins - 1)
    e, rel = 0.0, []
    for b in range(bins):
        m = idx == b
        if m.any():
            acc, cf = correct[m].mean(), conf[m].mean()
            e += m.mean() * abs(acc - cf)
            rel.append(dict(bin=f"[{edges[b]:.2f},{edges[b + 1]:.2f})", n=int(m.sum()), accuracy=float(acc),
                            mean_confidence=float(cf)))
    return float(e), rel


def prf(gold, pred):
    """Accuracy, macro-F1 over gold classes, weighted F1, per-class table."""
    labels = sorted(set(gold))
    tp, fp, fn = Counter(), Counter(), Counter()
    for g, p in zip(gold, pred):
        if g == p:
            tp[g] += 1
        else:
            fp[p] += 1
            fn[g] += 1
    per = {}
    for c in labels:
        pr = tp[c] / (tp[c] + fp[c]) if tp[c] + fp[c] else 0.0
        rc = tp[c] / (tp[c] + fn[c]) if tp[c] + fn[c] else 0.0
        per[c] = dict(support=tp[c] + fn[c], precision=pr, recall=rc, f1=2 * pr * rc / (pr + rc) if pr + rc else 0.0)
    n = len(gold)
    return dict(n=n, accuracy=sum(g == p for g, p in zip(gold, pred)) / n if n else None,
                macro_f1=float(np.mean([v["f1"] for v in per.values()])) if per else None,
                weighted_f1=sum(v["f1"] * v["support"] for v in per.values()) / n if n else None,
                n_gold_classes=len(labels), per_class=per)


def top_confusions(gold, pred, k=15):
    return [dict(gold=g, pred=p, n=n) for (g, p), n in Counter((g, p) for g, p in zip(gold, pred) if g != p).most_common(k)]


def evaluate(pairs):
    """pairs: [{'pred': article_label row (with in_scope), 'gold': validation_label row}]"""
    out = dict(n_joined=len(pairs), levels={}, confusions={})
    for lv in LEVELS:
        sel = [(x["gold"][f"{lv}_id"], x["pred"][f"{lv}_id"]) for x in pairs if x["gold"].get(f"{lv}_id")]
        if sel:
            g, p = zip(*sel)
            m = prf(g, p)
            out["levels"][lv] = {k: v for k, v in m.items() if k != "per_class"}
            out["levels"][lv]["worst_classes"] = sorted(
                ({"id": c, **v} for c, v in m["per_class"].items()), key=lambda r: (r["f1"], -r["support"]))[:10]
            if lv in ("domain", "category"):
                out["confusions"][lv] = top_confusions(g, p)
        else:
            out["levels"][lv] = dict(n=0, note="no reference labels at this level")
    full = [x for x in pairs if all(x["gold"].get(f"{lv}_id") for lv in LEVELS)]
    out["exact_path_accuracy"] = (dict(n=len(full), accuracy=sum(
        all(x["gold"][f"{lv}_id"] == x["pred"][f"{lv}_id"] for lv in LEVELS) for x in full) / len(full))
        if full else dict(n=0))

    dom = [x for x in pairs if x["gold"].get("domain_id")]
    if dom:
        gd = [x["gold"]["domain_id"] == D00 for x in dom]
        pd = [not x["pred"]["in_scope"] for x in dom]
        tp = sum(g and p for g, p in zip(gd, pd))
        pr = tp / sum(pd) if sum(pd) else 0.0
        rc = tp / sum(gd) if sum(gd) else 0.0
        ins = [x for x in dom if x["gold"]["domain_id"] != D00]
        out["scope"] = dict(
            gate="out-of-scope = not in_scope from v_article_scoped (active gate)",
            gold_d00=sum(gd), pred_out_of_scope=sum(pd), d00_precision=pr, d00_recall=rc,
            d00_f1=2 * pr * rc / (pr + rc) if pr + rc else 0.0,
            gold_in_scope_n=len(ins),
            gold_in_scope_category_accuracy=(sum(x["gold"].get("category_id") == x["pred"]["category_id"] for x in ins)
                                             / len(ins)) if ins else None,
            gold_in_scope_wrongly_gated_out=sum(not x["pred"]["in_scope"] for x in ins),
            gold_d00_leaked_in_scope=sum(x["pred"]["in_scope"] for x in dom if x["gold"]["domain_id"] == D00))

    cat = [x for x in pairs if x["gold"].get("category_id")]
    if cat:
        e, rel = ece([x["pred"]["category_confidence"] for x in cat],
                     [x["gold"]["category_id"] == x["pred"]["category_id"] for x in cat])
        out["calibration"] = dict(category_ece_15bin=e, reliability=rel)
    return out


def label_free_summary(rows):
    """Counts that need no reference labels."""
    n = len(rows)
    conf = np.asarray([r["category_confidence"] for r in rows], dtype=float)
    return dict(
        n=n,
        by_level={lv: dict(distinct=len({r[f"{lv}_id"] for r in rows}),
                           counts=dict(Counter(r[f"{lv}_id"] for r in rows).most_common()))
                  for lv in LEVELS},
        in_scope=sum(r["in_scope"] for r in rows), out_of_scope=sum(not r["in_scope"] for r in rows),
        embedding_source=dict(Counter(r["embedding_source"] for r in rows)),
        source_table=dict(Counter(r["source_table"] for r in rows)),
        category_confidence=dict(mean=float(conf.mean()), median=float(np.median(conf)),
                                 p10=float(np.percentile(conf, 10)), p90=float(np.percentile(conf, 90)),
                                 share_lt_0_5=float((conf < 0.5).mean())) if n else {},
        head_disagreement_with_chain={lv: sum(r[f"head_{lv}_id"] != r[f"{lv}_id"] for r in rows) / n
                                      for lv in ("domain", "topic", "subtopic")} if n else {})
