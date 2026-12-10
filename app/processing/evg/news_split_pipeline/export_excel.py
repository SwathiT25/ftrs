"""Export one row per distinct news item: domain + actor frame. Usage: export_excel.py <run_dir> <out.xlsx>
Lists are joined as 'name (location)'. A second sheet has article-level counts. Claude-verified status is NOT implied."""
import json, sys, pathlib
import pandas as pd
import config

run = sys.argv[1] if len(sys.argv) > 1 else "run_v4"
out = pathlib.Path(sys.argv[2]) if len(sys.argv) > 2 else config.OUT / "distinct_news_actor_frames.xlsx"
res = json.loads((config.OUT / run / "all_results.json").read_text())


def fmt(lst):
    return "; ".join(f"{a['name']} ({a['location']})" if a.get("location") else a["name"] for a in lst)


rows, arts = [], []
for r in res:
    arts.append({"article_id": r["article_id"], "status": r.get("status"), "n_units": r.get("n_units"),
                 "n_news_items": r.get("n_news_items"), "flags": "; ".join(r.get("flags", []))})
    for it in r.get("items", []):
        f, d = it.get("frame") or {}, it.get("domain") or {}
        rows.append({
            "article_id": r["article_id"], "item_id": it["item_id"], "unit_ranges": json.dumps(it["ranges"]),
            "headline": it["headline"], "item_text": it["text"],
            "all_domains": "; ".join(f"{x['domain']} ({x['topic_id']})" for x in (it.get("domains") or [])),
            "primary_domain": d.get("primary_domain"), "topic_id": d.get("topic_id"),
            "additional_domains": "; ".join(f"{o['domain']} ({o['topic_id']})" for o in d.get("other_domains", [])),
            "domain_vote_share": it.get("domain_vote_share"), "domain_confidence": it.get("domain_confidence"), "knn_domain": it.get("knn_domain"),
            "date": (f.get("date") or {}).get("text") if f else None,
            "initiators": fmt(f.get("initiators", [])) if f else None,
            "targets": fmt(f.get("targets", [])) if f else None,
            "frame_notes": "; ".join(it.get("frame_notes", [])), "article_status": r.get("status"),
        })
with pd.ExcelWriter(out, engine="openpyxl") as w:
    df = pd.DataFrame(rows)
    df.to_excel(w, sheet_name="news_items", index=False)
    pd.DataFrame(arts).to_excel(w, sheet_name="articles", index=False)
    ws = w.sheets["news_items"]; ws.freeze_panes = "A2"
    for col, wd in {"A": 30, "D": 50, "E": 90, "L": 22, "M": 60, "N": 60}.items():
        ws.column_dimensions[col].width = wd
print("wrote", len(df), "items from", len(arts), "articles ->", out)
