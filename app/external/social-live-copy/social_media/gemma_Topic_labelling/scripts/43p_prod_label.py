#!/usr/bin/env python3
"""Stage 43p -- stage 43's two-pass Gemma labelling, reading the platform tables of the production database.

Output per post:
  - label_D (theme, D01..D09) and label_T (topic, Dnn.Tnn)
  - topic (formatted code + name, e.g. "D01 - Conflict, Coercion & Security")
  - subtopic (formatted code + name, e.g. "D01.T01 - Threats & Coercive Signalling")
  - relevance, tier and raw pass results.

By default, labels are stored LOCALLY (out/dt_labels_<table>.parquet) and the production DB is read-only.
With --write-db, the labelled topic and subtopic are updated back to the target database tables
(creating the columns automatically if they do not exist).

SAFE BY DEFAULT: without --confirm-run the script only prints the plan and exits (no database connection, no Gemma call).
    python scripts/43p_prod_label.py --platforms twitter_posts,telegram_posts --since 2026-06-01 --limit-per-platform 2000           # plan only
    python scripts/43p_prod_label.py --platforms twitter_posts --count-only                                                           # read-only COUNT(*) per platform
    python scripts/43p_prod_label.py --init-columns                                                                                   # create topic & subtopic columns if not exists
    python scripts/43p_prod_label.py --platforms twitter_posts --limit-per-platform 5 --confirm-run --write-db                        # label and update DB rows
"""
from __future__ import annotations

import argparse
import importlib.util
import json
import re
import sys
import time
from pathlib import Path

import numpy as np
import pandas as pd

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
from lib.platforms import PLATFORMS  # noqa: E402

VERSION = "v1"
METHOD = "gemma_2pass_no_prefilter_no_crosscheck"
OUT = ROOT / "out"

DOMAIN_NAMES = {
    "D01": "Conflict, Coercion & Security",
    "D02": "Political, Diplomatic & Governance",
    "D03": "Economic, Trade & Infrastructure",
    "D04": "Maritime Security & Operations",
    "D05": "Military & Defence",
    "D06": "Borders, Territory & Transboundary Resources",
    "D07": "Technology, Cyber & Hybrid Security",
    "D08": "Humanitarian & Civilian Security",
    "D09": "Terrorism, Insurgency & Internal Security",
}


def env_value(name: str) -> str:
    """Value of `name` from the process environment, else from this folder's .env (read directly, so a dry run needs no database settings)."""
    import os
    if os.environ.get(name): return os.environ[name].strip()
    f = ROOT / ".env"
    if f.exists():
        for line in f.read_text().splitlines():
            if line.strip().startswith(name + "="): return line.split("=", 1)[1].strip().strip('"').strip("'")
    return ""


def _load_43():
    """Reuse stage 43's taxonomy loader and prompts (the file name starts with a digit, so load it by path)."""
    spec = importlib.util.spec_from_file_location("stage43", ROOT / "scripts" / "43_gemma_label_pipeline.py")
    m = importlib.util.module_from_spec(spec); spec.loader.exec_module(m); return m


# ---------------------------------------------------------------- pure helpers (unit-tested, no I/O)
def build_text(row: dict, text_cols: list[str], translated_cols: list[str]) -> tuple[str, str]:
    """Use ONLY the translated text columns. Original/source text columns are ignored. Returns (text, text_source)."""
    parts = []
    for c in translated_cols:
        t = row.get(c)
        t = t.strip() if isinstance(t, str) else ""
        if t: parts.append(t)
    src = "translated" if parts else "empty"
    return " | ".join(parts), src


def select_sql(table: str, since: str | None, after_id, limit: int, only_unlabelled: bool = True):
    """Compose a parameterised SELECT. Table and columns come ONLY from lib/platforms.py (validated here); values are bound parameters."""
    from psycopg2 import sql
    cfg = PLATFORMS[table]                                    # KeyError for anything not in the registry
    cols = [cfg["id_col"], cfg["time_col"], *cfg["text_cols"], *cfg["translated_cols"]]
    q = sql.SQL("SELECT {cols} FROM {t}").format(cols=sql.SQL(", ").join(sql.Identifier(c) for c in cols), t=sql.Identifier(table))
    where, params = [], []
    if only_unlabelled:
        where.append(sql.SQL("topic IS NULL"))
    if since:
        where.append(sql.SQL("{c} >= %s").format(c=sql.Identifier(cfg["time_col"])))
        params.append(since)
    if after_id is not None:
        where.append(sql.SQL("{c} > %s").format(c=sql.Identifier(cfg["id_col"])))
        params.append(after_id)
    if where:
        q += sql.SQL(" WHERE ") + sql.SQL(" AND ").join(where)
    q += sql.SQL(" ORDER BY {c} ASC LIMIT %s").format(c=sql.Identifier(cfg["id_col"]))
    params.append(int(limit))
    return q, params, cols


def tier(r) -> tuple[str, str]:
    """Identical to stage 43's tiering, minus the pre-filter and the cross-check demotion (not available for production rows)."""
    if not (r.p1_ok and r.p2_ok):
        return "needs_review", "gemma call failed"
    if r.p1_sec == "No" and r.p2_sec == "No":
        return "not_relevant", "both passes No"
    if r.p1_sec == "Yes" and r.p2_sec == "Yes":
        if r.p1_T == r.p2_T and r.p1_T != "NONE":
            return ("confident", "both passes agree") if "Low" not in (r.p1_conf, r.p2_conf) else ("needs_review", "agree but Low confidence")
        return "needs_review", "passes pick different T-topics" if r.p1_T != r.p2_T else "no T-topic fits"
    if "Unsure" in (r.p1_sec, r.p2_sec):
        return "needs_review", "Unsure"
    return "needs_review", "passes disagree on relevance"


# ---------------------------------------------------------------- Gemma passes (same prompts/validation as stage 43)
def make_runner(m43, tax):
    from lib import gemma_client as G
    valid = {t["T"] for t in tax["topics"]} | {"NONE"}
    S1, S2 = m43.prompts(tax)

    def val(o):
        if o.get("security_relevant") not in ("Yes", "No", "Unsure"): return "bad security"
        if o["security_relevant"] == "Yes" and str(o.get("t_topic")).upper() not in valid: return "bad topic"
        return None

    def run(system, item):
        res = G.chat_json(system, "POST:\n" + re.sub(r"\s+", " ", str(item["text"]))[:1200], max_tokens=1500, validate=val)
        o = res["obj"] or {}
        return {"post_id": item["post_id"], "ok": res["ok"], "sec": o.get("security_relevant"), "T": str(o.get("t_topic")).upper() if o else None, "conf": o.get("confidence"), "lat": res["latency_s"], "reason": o.get("reason")}

    def label(items):
        p1 = pd.DataFrame(G.run_batch(items, lambda r: run(S1, r))).add_prefix("p1_").rename(columns={"p1_post_id": "post_id"})
        p2 = pd.DataFrame(G.run_batch(items, lambda r: run(S2, r))).add_prefix("p2_").rename(columns={"p2_post_id": "post_id"})
        return p1.merge(p2, on="post_id")
    return label


def finish(d: pd.DataFrame, tax: dict | None = None) -> pd.DataFrame:
    tr = d.apply(tier, axis=1, result_type="expand"); d["tier"], d["tier_reason"] = tr[0], tr[1]
    d["label_sec"] = np.where(d.tier == "not_relevant", "No", np.where(d.tier == "confident", "Yes", None))
    d["label_T"] = np.where(d.tier == "confident", d.p1_T, None)                                   # topic code (Dnn.Tnn)
    d["label_D"] = d.label_T.map(lambda t: t[:3] if isinstance(t, str) else None)                  # theme code (Dnn)
    d["version"], d["method"] = VERSION, METHOD

    if tax is None:
        tax_file = ROOT / "data" / "gold" / "taxonomy_v1.json"
        if tax_file.exists():
            try:
                tax = json.loads(tax_file.read_text(encoding="utf-8"))
            except Exception:
                tax = {}
        else:
            tax = {}
    topic_map = {t["T"]: t["name"] for t in tax.get("topics", [])} if tax else {}

    def get_topic_str(row):
        if row["tier"] == "confident" and row.get("label_D"):
            d_code = row["label_D"]
            d_name = DOMAIN_NAMES.get(d_code, "")
            return f"{d_code} - {d_name}" if d_name else d_code
        elif row["tier"] == "not_relevant":
            return "Not Relevant"
        return "Needs Review"

    def get_subtopic_str(row):
        if row["tier"] == "confident" and row.get("label_T"):
            t_code = row["label_T"]
            t_name = topic_map.get(t_code, "")
            return f"{t_code} - {t_name}" if t_name else t_code
        elif row["tier"] == "not_relevant":
            return "Not Relevant"
        return f"Needs Review ({row['tier_reason']})" if row.get("tier_reason") else "Needs Review"

    d["topic"] = d.apply(get_topic_str, axis=1)
    d["subtopic"] = d.apply(get_subtopic_str, axis=1)
    return d


# ---------------------------------------------------------------- main
def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--platforms", help="comma-separated production table names from lib/platforms.py (default: none; use --all-platforms for all 23)")
    ap.add_argument("--all-platforms", action="store_true")
    ap.add_argument("--since", help="only posts with time column >= YYYY-MM-DD")
    ap.add_argument("--limit-per-platform", type=int, help="stop after N posts per platform (strongly recommended: Gemma throughput is the bottleneck)")
    ap.add_argument("--chunk", type=int, default=500, help="posts per read-only fetch / Gemma batch")
    ap.add_argument("--count-only", action="store_true", help="read-only COUNT(*) per platform, no labelling")
    ap.add_argument("--relabel-all", action="store_true", help="re-label rows even if 'topic' is already set in DB (default: False, only selects rows WHERE topic IS NULL)")
    ap.add_argument("--init-columns", action="store_true", help="create 'topic' and 'subtopic' columns on target tables if not exists, then exit")
    ap.add_argument("--write-db", action="store_true", default=None, help="write labelled topic and subtopic back to target DB tables (default: True, controlled by WRITE_DB in .env)")
    ap.add_argument("--no-write-db", action="store_true", help="disable DB writing (only output local parquet files)")
    ap.add_argument("--confirm-run", action="store_true", help="REQUIRED to read posts and call Gemma; without it the script only prints the plan")
    a = ap.parse_args(argv)
    sel = a.platforms or ("" if a.all_platforms else env_value("LABEL_TABLES"))          # --platforms / --all-platforms win; otherwise LABEL_TABLES from .env ("all" = every table)
    tables = list(PLATFORMS) if (a.all_platforms or sel.lower() == "all") else [t.strip() for t in sel.split(",") if t.strip()]
    unknown = [t for t in tables if t not in PLATFORMS]
    if unknown: print("unknown tables (not in lib/platforms.py):", unknown); return 2
    if not tables: print("no platforms selected: use --platforms a,b, --all-platforms, or set LABEL_TABLES in .env"); return 2

    # Determine whether to write to DB: enabled by default via WRITE_DB=true in .env
    write_env = env_value("WRITE_DB").strip().lower()
    default_write = write_env not in ("0", "false", "no", "off") if write_env else True
    write_db = False if a.no_write_db else (True if a.write_db else default_write)

    if a.init_columns:
        from lib.pg import ensure_topic_columns
        print(f"Ensuring 'topic' and 'subtopic' columns exist for {len(tables)} tables...")
        for t in tables:
            ensure_topic_columns(t)
            print(f"  ✓ {t:26s} columns (topic, subtopic) ready")
        print("Column initialization complete.")
        return 0

    print(f"PLAN  tables={tables}  since={a.since}  limit_per_platform={a.limit_per_platform}  chunk={a.chunk}  method={METHOD}  write_db={write_db}")
    for t in tables:
        q, params, cols = select_sql(t, a.since, None, a.chunk, only_unlabelled=not a.relabel_all)
        print(f"  {t:26s} id={PLATFORMS[t]['id_col']:12s} time={PLATFORMS[t]['time_col']:14s} text={PLATFORMS[t]['text_cols']} translated={PLATFORMS[t]['translated_cols']}")
    print(f"  output: {OUT}/dt_labels_<table>.parquet   columns topic | subtopic | label_D | label_T | label_sec | tier ...")
    if write_db:
        print(f"  database write: ENABLED (columns 'topic' and 'subtopic' will be updated in PostgreSQL)")
    else:
        print(f"  database write: DISABLED (local parquet only)")

    if a.count_only:
        from lib.pg import read_only_snapshot
        from psycopg2 import sql
        with read_only_snapshot() as (conn, cur, ts):
            for t in tables:
                cfg = PLATFORMS[t]
                where = ["topic IS NULL"] if not a.relabel_all else []
                pr = []
                if a.since:
                    where.append("{c} >= %s".format(c=cfg["time_col"]))
                    pr.append(a.since)
                where_clause = (" WHERE " + " AND ".join(where)) if where else ""
                qq = sql.SQL("SELECT count(*) FROM {t}" + where_clause).format(t=sql.Identifier(t))
                cur.execute(qq, pr)
                lbl = "unlabelled COUNT" if not a.relabel_all else "COUNT"
                print(f"  {lbl} {t}: {cur.fetchone()[0]:,}")
        return 0
    if not a.confirm_run:
        print("DRY RUN: no database connection, no Gemma call. Add --confirm-run to label."); return 0

    from lib.pg import read_only_snapshot
    if write_db:
        from lib.pg import ensure_topic_columns, update_post_labels
        for t in tables:
            ensure_topic_columns(t)

    m43 = _load_43(); tax = m43.load_taxonomy(None); label = make_runner(m43, tax); OUT.mkdir(exist_ok=True)
    for t in tables:
        cfg = PLATFORMS[t]; ck = OUT / f"chunks_{t}"; ck.mkdir(exist_ok=True); cur_file = ck / "cursor.json"
        done = len(list(ck.glob("chunk_*.parquet"))); n_seen = 0; after = None; t0 = time.time()
        while a.limit_per_platform is None or n_seen < a.limit_per_platform:
            take = a.chunk if a.limit_per_platform is None else min(a.chunk, a.limit_per_platform - n_seen)
            q, params, cols = select_sql(t, a.since, after, take, only_unlabelled=not a.relabel_all)
            with read_only_snapshot() as (conn, cur, ts):               # read posts in read-only transaction
                cur.execute(q, params); rows = cur.fetchall()
            if not rows: break
            items, meta = [], []
            for r in rows:
                row = dict(zip(cols, r)); text, src = build_text(row, cfg["text_cols"], cfg["translated_cols"])
                meta.append(dict(
                    source_table=t,
                    platform=cfg["label"],
                    raw_id=row[cfg["id_col"]],
                    post_id=str(row[cfg["id_col"]]),
                    posted_at=row[cfg["time_col"]],
                    text_source=src,
                ))
                if text: items.append(dict(post_id=str(row[cfg["id_col"]]), text=text))
            d = pd.DataFrame(meta)
            if items: d = d.merge(label(items), on="post_id", how="left")
            for c in ("p1_ok", "p2_ok"):
                d[c] = d[c].fillna(False) if c in d else False
            for c in ("p1_sec", "p2_sec", "p1_T", "p2_T", "p1_conf", "p2_conf"):
                if c not in d: d[c] = None
            d = finish(d, tax)
            d.loc[d.text_source == "empty", ["tier", "tier_reason"]] = ["not_relevant", "empty text"]
            d.loc[d.text_source == "empty", ["topic", "subtopic"]] = ["Not Relevant", "Not Relevant"]

            if write_db:
                records = [(r["topic"], r["subtopic"], r["raw_id"]) for _, r in d.iterrows()]
                n_up = update_post_labels(t, cfg["id_col"], records)
                print(f"  [DB WRITE] Updated {n_up} rows in {t}", flush=True)

            f = ck / f"chunk_{done:04d}.parquet"; d.to_parquet(f.with_suffix(".tmp"), index=False); f.with_suffix(".tmp").rename(f); done += 1; n_seen += len(rows); after = rows[-1][0]
            cur_file.write_text(json.dumps({"last_id": after if not hasattr(after, "isoformat") else str(after)}))
            print(f"{t}: chunk {done} ({len(rows)} posts, {n_seen} total, {n_seen / max(time.time() - t0, 1):.2f}/s) tiers {d.tier.value_counts().to_dict()}", flush=True)
        parts = [pd.read_parquet(p) for p in sorted(ck.glob("chunk_*.parquet"))]
        if parts: pd.concat(parts, ignore_index=True).to_parquet(OUT / f"dt_labels_{t}.parquet", index=False)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
