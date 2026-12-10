#!/usr/bin/env python3
"""Schema v4 -> v5 for an existing pipeline schema: ADDITIVE sidecar tables + eligibility views. article_label's primary key and
indexes are never touched; the only change to it is three NULLABLE columns (catalog-only).

  .venv/bin/python scripts/migrate_v5.py --preflight             read-only report (reports/migration_v5_preflight_<schema>.{json,md})
  .venv/bin/python scripts/migrate_v5.py --dry-run               the whole migration in ONE transaction, then ROLLBACK (exact rehearsal)
  .venv/bin/python scripts/migrate_v5.py                         apply (one transaction); idempotent, a rerun changes nothing
  .venv/bin/python scripts/migrate_v5.py --rollback              undo, only while no sidecar row and no fingerprinted label exists

Safety: the PRODUCTION schema `tmc` is refused unless BOTH --production and TMC_ALLOW_PRODUCTION_MIGRATION=1 are given. Staging
(`TMC_SCHEMA=tmc_stage...`) needs neither. After the change the view v_article_scoped must return EXACTLY the rows it returned before
(sidecar tables are empty): the migration rolls itself back if it does not, or if the primary key or any trigger changed.
"""

import argparse
import json
import os
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from config.settings import MODEL_VERSION, REPORTS_DIR, now_utc_iso, get_logger, resolve_dsn, schema_name  # noqa: E402
from tmc import db, schema_v5  # noqa: E402

log = get_logger("migrate_v5")
META_KEY = "migration_v5"


def refuse_production(schema, a):
    if schema == "tmc" and not (a.production and os.environ.get("TMC_ALLOW_PRODUCTION_MIGRATION") == "1"):
        raise SystemExit("refusing to touch the production schema 'tmc': needs --production AND TMC_ALLOW_PRODUCTION_MIGRATION=1 "
                         "(only after the complete evidence report has been reviewed and approved)")


def one(cur, sql, params=None):
    cur.execute(sql, params)
    r = cur.fetchone()
    return r[next(iter(r))] if isinstance(r, dict) else r[0]


def snapshot_state(cur, s):
    """everything the migration must not change on article_label, plus the row counts that must be identical afterwards"""
    cur.execute("""SELECT conname, pg_get_constraintdef(oid) AS d FROM pg_constraint WHERE conrelid = %s::regclass ORDER BY conname""", (f"{s}.article_label",))
    cons = {r["conname"]: r["d"] for r in cur.fetchall()}
    cur.execute("""SELECT indexname, indexdef FROM pg_indexes WHERE schemaname = %s AND tablename = 'article_label' ORDER BY indexname""", (s,))
    idx = {r["indexname"]: r["indexdef"] for r in cur.fetchall()}
    cur.execute("""SELECT tgname, pg_get_triggerdef(oid) AS d FROM pg_trigger WHERE tgrelid = %s::regclass AND NOT tgisinternal ORDER BY tgname""", (f"{s}.article_label",))
    trg = {r["tgname"]: r["d"] for r in cur.fetchall()}
    return dict(constraints=cons, indexes=idx, triggers=trg, label_rows=one(cur, f"SELECT count(*) FROM {s}.article_label"),
                scoped_rows=one(cur, f"SELECT count(*) FROM {s}.v_article_scoped"))


def preflight(conn, s):
    cur = conn.cursor()
    rep = dict(schema=s, checked_at_utc=now_utc_iso(), problems=[])
    rep["server"] = one(cur, "SELECT version()")
    rep["schema_version"] = (lambda r: r["value"] if r else None)(cur.execute(f"SELECT value FROM {s}.schema_meta WHERE key = 'schema_version'").fetchone())
    label_cols = schema_v5.label_columns(conn, s)
    cur.execute("SELECT a.attname FROM pg_attribute a WHERE a.attrelid = %s::regclass AND a.attnum > 0 AND NOT a.attisdropped ORDER BY a.attnum", (f"{s}.v_article_scoped",))
    view_cols = [r["attname"] for r in cur.fetchall()]
    rep["article_label_columns"] = label_cols
    rep["v_article_scoped_columns"] = view_cols
    target = schema_v5.scoped_target_columns(label_cols)
    already = all(t in view_cols for t in schema_v5.TAIL_COLUMNS)
    rep["already_v5"] = already
    if not already and view_cols != target[:len(view_cols)]:
        rep["problems"].append(f"v_article_scoped columns are not a prefix of the target list; in-place replacement impossible: {view_cols} vs {target}")
    cur.execute("""SELECT conname, conrelid::regclass::text AS tbl FROM pg_constraint WHERE confrelid = %s::regclass""", (f"{s}.article_label",))
    fks = cur.fetchall()
    rep["foreign_keys_referencing_article_label"] = [dict(r) for r in fks]
    if fks:
        rep["problems"].append("a foreign key references article_label")
    cur.execute("""SELECT DISTINCT v.relname FROM pg_depend d JOIN pg_rewrite r ON r.oid = d.objid JOIN pg_class v ON v.oid = r.ev_class
                   JOIN pg_class t ON t.oid = d.refobjid WHERE t.oid = %s::regclass AND v.relname <> 'article_label'""", (f"{s}.article_label",))
    rep["views_depending_on_article_label"] = [r["relname"] for r in cur.fetchall()]
    rep["state"] = snapshot_state(cur, s)
    cur.execute(f"SELECT value FROM {s}.schema_meta WHERE key = %s", (META_KEY,))
    r = cur.fetchone()
    rep["migration_marker"] = r["value"] if r else None
    rep["sizes"] = dict(article_label=one(cur, "SELECT pg_size_pretty(pg_total_relation_size(%s::regclass))", (f"{s}.article_label",)))
    rep["in_scope_expression_found"] = bool(schema_v5._IN_SCOPE.search(one(cur, "SELECT pg_get_viewdef(%s::regclass)", (f"{s}.v_article_scoped",))))
    if not rep["in_scope_expression_found"]:
        rep["problems"].append("cannot extract the in_scope expression from the live view")
    rep["ok"] = not rep["problems"]
    return rep


def write_report(rep, tag):
    (REPORTS_DIR / f"migration_v5_{tag}_{rep['schema']}.json").write_text(json.dumps(rep, indent=2, default=str))
    L = [f"# migrate_v5 {tag}: schema `{rep['schema']}`", "", f"- result: **{'OK' if rep.get('ok') else 'PROBLEMS'}**"]
    for k, v in rep.items():
        if k in ("state", "article_label_columns", "v_article_scoped_columns", "server"):
            continue
        L.append(f"- {k}: `{json.dumps(v, default=str)[:300]}`")
    st = rep.get("state", {})
    L += ["", f"- article_label rows: {st.get('label_rows')}; v_article_scoped rows: {st.get('scoped_rows')}",
          f"- primary key / constraints: `{json.dumps(st.get('constraints'), default=str)[:400]}`", f"- triggers: `{list(st.get('triggers', {}))}`"]
    (REPORTS_DIR / f"migration_v5_{tag}_{rep['schema']}.md").write_text("\n".join(L) + "\n")


def apply(conn, s, dry):
    t0 = time.time()
    with conn.cursor() as cur:
        cur.execute("SET LOCAL lock_timeout = '20s'")
        cur.execute("SET LOCAL statement_timeout = '30min'")
        before = snapshot_state(cur, s)
    info = schema_v5.apply_v5(conn, s, allow_drop_scoped_view=False)
    schema_v5.seed_legacy_config(conn, s, MODEL_VERSION, decided_by="migrate_v5")
    with conn.cursor() as cur:
        after = snapshot_state(cur, s)
        problems = []
        for k in ("constraints", "indexes", "triggers"):
            if before[k] != after[k]:
                problems.append(f"{k} on article_label changed: {set(before[k].items()) ^ set(after[k].items())}")
        if before["label_rows"] != after["label_rows"]:
            problems.append(f"article_label row count changed {before['label_rows']} -> {after['label_rows']}")
        if before["scoped_rows"] != after["scoped_rows"]:
            problems.append(f"v_article_scoped rows changed {before['scoped_rows']} -> {after['scoped_rows']} (sidecars are empty: they must be equal)")
        sidecar_rows = {t: one(cur, f"SELECT count(*) FROM {s}.{t}") for t in schema_v5.NEW_TABLES}
        cur.execute(f"INSERT INTO {s}.schema_meta (key, value) VALUES (%s, %s) ON CONFLICT (key) DO UPDATE SET value = EXCLUDED.value, updated_at = now()",
                    (META_KEY, json.dumps(dict(phase="applied", at=time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())))))
    rep = dict(schema=s, dry_run=dry, view=info, before=dict(label_rows=before["label_rows"], scoped_rows=before["scoped_rows"]),
               after=dict(label_rows=after["label_rows"], scoped_rows=after["scoped_rows"]), unchanged_pk_indexes_triggers=not any(
                   before[k] != after[k] for k in ("constraints", "indexes", "triggers")), sidecar_rows=sidecar_rows, problems=problems,
               ok=not problems, seconds=round(time.time() - t0, 2))
    return rep


def rollback(conn, s):
    with conn.cursor() as cur:
        cur.execute("SET LOCAL lock_timeout = '20s'")
        used = {t: one(cur, f"SELECT count(*) FROM {s}.{t}") for t in schema_v5.NEW_TABLES if t not in ("inference_config", "inference_config_state")}
        fp = one(cur, f"SELECT count(*) FROM {s}.article_label WHERE classification_input_hash IS NOT NULL OR inference_config_id IS NOT NULL")
        if any(used.values()) or fp:
            raise SystemExit(f"rollback refused: sidecar rows exist {used} / fingerprinted labels {fp}. History is never deleted: "
                             f"reconcile with a forward migration instead.")
        cur.execute(f"SELECT value FROM {s}.schema_meta WHERE key = 'v5_saved_view_def_v_article_scoped'")
        saved = cur.fetchone()
        if not saved:
            raise SystemExit("rollback impossible: the pre-v5 view definition was not saved")
        cur.execute(f"DROP VIEW IF EXISTS {s}.v_article_scoped")
        for v in reversed(schema_v5.NEW_VIEWS):                          # dependents first; no CASCADE: a surprise dependency fails loudly
            cur.execute(f"DROP VIEW IF EXISTS {s}.{v}")
        cur.execute(f"CREATE VIEW {s}.v_article_scoped AS {saved['value'].rstrip().rstrip(';')}")
        for t in reversed(schema_v5.NEW_TABLES):
            cur.execute(f"DROP TABLE IF EXISTS {s}.{t} CASCADE")
        cur.execute(f"ALTER TABLE {s}.article_label DROP COLUMN IF EXISTS classification_input_hash, DROP COLUMN IF EXISTS inference_config_id, "
                    f"DROP COLUMN IF EXISTS embedding_provenance")
        cur.execute(f"DELETE FROM {s}.schema_meta WHERE key IN (%s, 'schema_v5_objects', 'v5_saved_view_def_v_article_scoped', 'v5_in_scope_expr')", (META_KEY,))
        cur.execute(f"DROP FUNCTION IF EXISTS {s}.forbid_sidecar_mutation()")
        return dict(rolled_back=True, scoped_rows=one(cur, f"SELECT count(*) FROM {s}.v_article_scoped"))


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--preflight", action="store_true")
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--rollback", action="store_true")
    ap.add_argument("--production", action="store_true", help="required (with TMC_ALLOW_PRODUCTION_MIGRATION=1) to touch schema 'tmc'")
    a = ap.parse_args()
    dsn, s = resolve_dsn(), schema_name()
    if not a.preflight:
        refuse_production(s, a)
    info = db.server_info(dsn)
    log.info("target db=%s user=%s schema=%s", info["db"], info["usr"], s)
    with db.connect(dsn) as conn:
        if a.preflight:
            conn.read_only = True
            rep = preflight(conn, s)
            conn.rollback()
            write_report(rep, "preflight")
            print(json.dumps({k: v for k, v in rep.items() if k not in ("state", "article_label_columns", "v_article_scoped_columns")}, indent=1, default=str))
            return 0 if rep["ok"] else 1
        try:
            if a.rollback:
                rep = rollback(conn, s)
            else:
                pre = preflight(conn, s)
                conn.rollback()
                if not pre["ok"]:
                    write_report(pre, "preflight")
                    print(json.dumps(pre["problems"], indent=1))
                    return 1
                rep = apply(conn, s, a.dry_run)
            if a.dry_run or (not a.rollback and not rep["ok"]):
                conn.rollback()
                log.info("rolled back (%s)", "dry run" if a.dry_run else "problems found")
            else:
                conn.commit()
                log.info("committed")
        except BaseException:
            conn.rollback()
            raise
    (REPORTS_DIR / f"migration_v5_{'rollback' if a.rollback else ('dry_run' if a.dry_run else 'apply')}_{s}.json").write_text(json.dumps(rep, indent=2, default=str))
    print(json.dumps(rep, indent=1, default=str))
    return 0 if rep.get("ok", True) else 1


if __name__ == "__main__":
    sys.exit(main())
