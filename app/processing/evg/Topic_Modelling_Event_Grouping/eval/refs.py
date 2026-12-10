"""Claude blind-review references for the dev and held-out sets, matched to our item store by unit-range Jaccard >= 0.5.
dev:     frame_out/frame_{opus,sonnet}_D0x.json  -> date, initiators, targets, domains (primary first, incl. secondary)  + segmentation
heldout: review_out/blind_{opus,sonnetA}_D0x.json -> segmentation, primary domain+topic, key entities (NO frame reference exists for held-out)
Label: Claude-verified, NOT human-validated."""
import json, sys, pathlib, collections
import pandas as pd
sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))
import config

OUT = config.PIPE_OUT


def _units(ranges):
    return {u for s, e in ranges for u in range(s, e + 1)}


def _jacc(a, b):
    return len(a & b) / len(a | b) if a | b else 0.0


def _news_items(x):
    g = collections.OrderedDict()
    for r in sorted(x["items"], key=lambda r: r["start_unit"]):
        if r["kind"] == "news":
            g.setdefault(r["item_id"], []).append((r["start_unit"], r["end_unit"]))
    return [{"orig_id": k, "ranges": v} for k, v in g.items()]


def load(setname):
    base = OUT if setname == "dev" else OUT / "heldout"
    idm = json.loads((base / "review/id_map.json").read_text())
    revs = ["opus", "sonnetA", "sonnetB"] if setname == "dev" else ["opus", "sonnetA"]
    blind = {r: {} for r in revs}
    for r in revs:
        for d in range(1, 10):
            f = base / f"review_out/blind_{r}_D0{d}.json"
            if f.exists():
                for x in json.loads(f.read_text()):
                    blind[r][x["id"]] = x
    frames = {"opus": {}, "sonnet": {}}
    for r in frames:
        for d in range(1, 10):
            f = base / f"frame_out/frame_{r}_D0{d}.json"
            if f.exists():
                for x in json.loads(f.read_text()):
                    for it in x["items"]:
                        frames[r][(x["id"], it["item_id"])] = it
    I = pd.read_parquet(config.STORE / "items.parquet")
    I = I[I["set"] == setname]
    by_art = {a: g for a, g in I.groupby("article_id")}
    rows = []
    for tid, meta in idm.items():
        if tid not in blind[revs[0]]:
            continue
        counts = {r: len(_news_items(blind[r][tid])) for r in revs if tid in blind[r]}
        ref_n = collections.Counter(counts.values()).most_common(1)[0][0]
        rev = next(r for r in ("opus", "sonnetA", "sonnetB") if r in counts and counts[r] == ref_n)   # same choice as metrics_ref.reference_items
        ref_items = _news_items(blind[rev][tid])
        g = by_art.get(meta["article_id"])
        gits = [] if g is None else [(r.item_uid, _units(json.loads(r.ranges))) for r in g.itertuples()]
        used = set()
        for k, ri in enumerate(ref_items, 1):
            ru = _units(ri["ranges"])
            best = max(((_jacc(ru, gu), uid) for uid, gu in gits if uid not in used), default=(0, None))
            row = {"set": setname, "tid": tid, "article_id": meta["article_id"], "ref_item_id": k, "ref_rev": rev, "ref_n_items": ref_n,
                   "item_uid": best[1] if best[0] >= 0.5 else None, "match_jacc": round(best[0], 3), "ref_ranges": ri["ranges"]}
            if best[1] is not None and best[0] >= 0.5:
                used.add(best[1])
            idom = {d["item_id"]: d for d in blind[rev][tid].get("item_domains", [])}.get(ri["orig_id"])
            row["blind_primary"] = idom["primary_domain"] if idom else None
            row["blind_topic"] = idom["topic_id"] if idom else None
            for fr in ("opus", "sonnet"):
                f = frames[fr].get((tid, k))
                row[f"{fr}_frame"] = json.dumps(f) if f else None
                row[f"{fr}_domains"] = [d["domain"] for d in (f or {}).get("domains", [])] if f else None
            ke = [e for e in blind[rev][tid].get("key_entities", []) if e.get("item_id") == ri["orig_id"]]
            row["key_entities"] = json.dumps(ke)
            rows.append(row)
    return pd.DataFrame(rows)


if __name__ == "__main__":
    for s in ("dev", "heldout"):
        R = load(s)
        print(s, "reference items", len(R), "matched to our items", int(R.item_uid.notna().sum()), "| with opus frame", int(R.opus_frame.notna().sum()),
              "| blind primary", int(R.blind_primary.notna().sum()))
        print(R[["ref_n_items", "match_jacc"]].describe().loc[["mean", "min"]].round(3).to_dict())
        R.to_parquet(config.STORE / f"refs_{s}.parquet", index=False)
