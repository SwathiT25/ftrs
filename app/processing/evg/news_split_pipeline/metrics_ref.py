"""Shared: reference news items per tid = majority-count Claude blind pass (opus preferred)."""
import json, collections
import config

def available_revs():
    """Blind segmentation reviewers whose files exist for all 9 domains (dev: sonnetA, sonnetB, opus; held-out: opus, sonnetA)."""
    have = [r for r in ("sonnetA", "sonnetB", "opus")
            if all((config.OUT / f"review_out/blind_{r}_D0{d}.json").exists() for d in range(1, 10))]
    return have if len(have) == 3 else sorted(have, key=lambda r: 0 if r == "opus" else 1)


REVS = available_revs()


def _load():
    blind = {r: {} for r in REVS}
    for r in REVS:
        for d in range(1, 10):
            f = config.OUT / f"review_out/blind_{r}_D0{d}.json"
            for x in json.loads(f.read_text()):
                blind[r][x["id"]] = x
    return blind


def news_items(x):
    g = collections.OrderedDict()
    for r in sorted(x["items"], key=lambda r: r["start_unit"]):
        if r["kind"] == "news":
            g.setdefault(r["item_id"], []).append((r["start_unit"], r["end_unit"]))
    return [{"item_id": k, "ranges": v} for k, v in g.items()]


def reference_items():
    blind = _load()
    out = {}
    for tid in blind[REVS[0]]:
        counts = {r: len(news_items(blind[r][tid])) for r in REVS}
        ref_n = collections.Counter(counts.values()).most_common(1)[0][0]
        rev = next(r for r in ("opus", "sonnetA", "sonnetB") if r in REVS and counts[r] == ref_n)
        items = news_items(blind[rev][tid])
        out[tid] = [{"item_id": i + 1, "ranges": [list(rg) for rg in it["ranges"]]} for i, it in enumerate(items)]
    return out
