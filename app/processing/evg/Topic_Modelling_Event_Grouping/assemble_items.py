"""Assemble <run>/items_enriched.parquet (store/SCHEMA.md) from items_cls (zones), frames.parquet (T3 + normalisation) and entities.parquet (M2).
Shared by run_daily.py (stage ext) and run_stream_assemble.py (CLI: python run_stream_assemble.py <run_dir>)."""
import json, pathlib
import pandas as pd


def fix_frame(s):
    fr = json.loads(s) if isinstance(s, str) else {}
    d = fr.get("date"); text = d if isinstance(d, str) else (d or {}).get("text")
    dn = fr.get("date_norm") or {}
    fr["date"] = {"text": text, **({"iso_start": dn["iso_start"], "iso_end": dn["iso_end"], "granularity": dn.get("granularity")} if dn.get("resolved") else {})}
    return fr


def domains(r):
    out = [{"domain": r.primary_domain, "topic_id": r.topic_id, "category_id": r.category_id, "role": "primary", "prob": round(float(r.primary_prob), 3)}]
    for p in json.loads(r.secondary or "[]"):
        out.append({"domain": p["domain"], "topic_id": p["topic_id"], "category_id": p["category_id"], "role": "secondary", "prob": p["prob"], "evidence_share": p["evidence_share"]})
    return out


def assemble(out):
    out = pathlib.Path(out)
    O = pd.read_parquet(out / "items_cls.parquet")
    F = pd.read_parquet(out / "frames.parquet").set_index("item_uid")
    E = pd.read_parquet(out / "entities.parquet").set_index("item_uid") if (out / "entities.parquet").exists() else None
    rows = []
    for r in O.itertuples():
        fr = fix_frame(F.frame.get(r.item_uid)) if r.item_uid in F.index else {}
        ev = bool(fr and (fr.get("initiators") or fr.get("targets") or (fr.get("date") or {}).get("text")))
        rows.append({"item_uid": r.item_uid, "article_id": r.article_id, "item_id": r.item_id, "published_date": r.published_date, "source": r.source, "headline": r.headline,
                     "event_summary": r.event_summary, "text": r.text, "primary_domain": r.primary_domain, "topic_id": r.topic_id, "category_id": r.category_id,
                     "subtopic_id": r.subtopic_id, "domains": json.dumps(domains(r)), "zone": r.zone, "is_event": ev, "frame": json.dumps(fr) if fr else None,
                     "entities": E.entities.get(r.item_uid) if E is not None and r.item_uid in E.index else "[]", "emb_row": int(r.emb_row), "seg_conf": r.seg_conf})
    X = pd.DataFrame(rows); X.to_parquet(out / "items_enriched.parquet", index=False)
    return X


if __name__ == "__main__":
    import sys
    X = assemble(sys.argv[1])
    print(len(X), "items |", X.zone.value_counts().to_dict(), "| in-scope with is_event:", int(((X.zone == "in_scope") & X.is_event).sum()), "| published_date:", X.published_date.min(), "->", X.published_date.max())
