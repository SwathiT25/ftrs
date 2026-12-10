#!/usr/bin/env python3
"""Stage-1 gate: can this pipeline read its sources and create/own its schema?

Everything here is read-only or rolled back:
  * source-table SELECT privilege, required columns, estimated row counts
  * CREATE privilege on the database, and an actual CREATE SCHEMA/TABLE/INSERT/UPDATE/DELETE inside a
    transaction that is always rolled back (nothing is left behind)
  * state of the real target schema (exists? tables present?) -- inspected, never modified
  * optionally: OpenSearch reachability, index alias, embedding mapping

Exit code 0 = all required checks pass, 1 = at least one failed. A JSON report is written to reports/.
"""

import argparse
import json
import secrets
import sys
from datetime import datetime, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from config.settings import REPORTS_DIR, resolve_dsn, schema_name  # noqa: E402
from tmc import db  # noqa: E402

SOURCE_COLUMNS = {
    ("raw", "gdelt_events"): [
        "globaleventid", "sourceurl", "dateadded", "goldsteinscale", "quadclass", "eventcode", "eventrootcode",
        "actor1code", "actor2code", "actiongeo_type", "actiongeo_featureid", "actiongeo_adm1code",
        "actiongeo_countrycode", "actiongeo_fullname", "actiongeo_lat", "actiongeo_long"],
    ("raw", "gdelt_mentions"): [
        "globaleventid", "mentionidentifier", "mentiondoctone", "mentiontimedate", "eventtimedate"],
    ("raw", "gdelt_gkg"): ["gkgrecordid", "v2documentidentifier", "v1counts", "v1locations", "v1themes"],
    ("raw", "scraped_articles"): ["id", "sourceurl", "article_title", "article_content", "scraped_at"],
}


def check_sources(dsn):
    out = {}
    for (sch, tbl), cols in SOURCE_COLUMNS.items():
        q = f"{sch}.{tbl}"
        row = db.fetch_one(dsn, """
            SELECT has_table_privilege(current_user, %s, 'SELECT') AS can_select,
                   (SELECT reltuples::bigint FROM pg_class WHERE oid = to_regclass(%s)) AS est_rows,
                   to_regclass(%s) IS NOT NULL AS exists""", (q, q, q))
        present = {r["column_name"] for r in db.fetch(
            dsn, "SELECT column_name FROM information_schema.columns WHERE table_schema=%s AND table_name=%s",
            (sch, tbl))}
        missing = [c for c in cols if c not in present]
        out[q] = dict(exists=row["exists"], can_select=bool(row["can_select"]), est_rows=row["est_rows"],
                      missing_columns=missing, ok=bool(row["exists"] and row["can_select"] and not missing))
    return out


def check_create_rights(dsn):
    """Real DDL/DML inside a transaction that is rolled back no matter what."""
    probe = f"tmc_permcheck_{secrets.token_hex(4)}"
    res = dict(probe_schema=probe, steps={})
    cap = db.fetch_one(dsn, "SELECT has_database_privilege(current_user, current_database(), 'CREATE') AS c")
    res["database_create_privilege"] = bool(cap["c"])
    with db.connect(dsn) as conn:
        try:
            for step, sql in [
                ("create_schema", f"CREATE SCHEMA {probe}"),
                ("create_table", f"CREATE TABLE {probe}.t (id BIGINT PRIMARY KEY, v TEXT)"),
                ("insert", f"INSERT INTO {probe}.t VALUES (1, 'a')"),
                ("update", f"UPDATE {probe}.t SET v = 'b'"),
                ("delete", f"DELETE FROM {probe}.t"),
                ("create_index", f"CREATE INDEX ON {probe}.t (v)"),
                ("create_view", f"CREATE VIEW {probe}.vw AS SELECT * FROM {probe}.t"),
            ]:
                try:
                    with conn.cursor() as cur:
                        cur.execute(sql)
                    res["steps"][step] = "ok"
                except Exception as e:  # noqa: BLE001 -- report the exact failure, then stop
                    res["steps"][step] = f"FAILED: {str(e).splitlines()[0]}"
                    break
        finally:
            conn.rollback()
    left = db.fetch_one(dsn, "SELECT to_regnamespace(%s) IS NOT NULL AS still_there", (probe,))
    res["probe_left_behind"] = bool(left["still_there"])
    res["ok"] = res["database_create_privilege"] and all(v == "ok" for v in res["steps"].values()) \
        and len(res["steps"]) == 7 and not res["probe_left_behind"]
    return res


def check_target_schema(dsn):
    s = schema_name()
    exists = bool(db.fetch_one(dsn, "SELECT to_regnamespace(%s) IS NOT NULL AS e", (s,))["e"])
    info = dict(schema=s, exists=exists)
    if exists:
        info["tables"] = [r["table_name"] for r in db.fetch(
            dsn, "SELECT table_name FROM information_schema.tables WHERE table_schema=%s ORDER BY 1", (s,))]
    return info


def check_opensearch():
    from config.settings import opensearch_settings
    from tmc.os_client import make_client
    cfg = opensearch_settings()
    c = make_client(cfg)
    health = c.cluster.health()
    alias = c.indices.get_alias(index=cfg["index"])
    mapping = c.indices.get_mapping(index=cfg["index"])
    props = next(iter(mapping.values()))["mappings"]["properties"]
    emb = props.get("embedding", {})
    return dict(
        cluster_status=health.get("status"), index=cfg["index"], backing_indices=sorted(alias),
        doc_count=c.count(index=cfg["index"])["count"],
        embedding_type=emb.get("type"), embedding_dimension=emb.get("dimension"),
        has_fields={f: f in props for f in ("url", "title", "content", "article_id", "source_table",
                                            "published_at", "content_hash", "gdelt")},
        ok=emb.get("type") == "knn_vector" and emb.get("dimension") == 1024)


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--dsn")
    ap.add_argument("--skip-os", action="store_true")
    ap.add_argument("--out", default=str(REPORTS_DIR / "permission_check.json"))
    a = ap.parse_args()

    dsn = resolve_dsn(a.dsn)
    report = dict(checked_at=datetime.now(timezone.utc).isoformat(), server=db.server_info(dsn))
    report["sources"] = check_sources(dsn)
    report["create_rights"] = check_create_rights(dsn)
    report["target_schema"] = check_target_schema(dsn)
    if not a.skip_os:
        try:
            report["opensearch"] = check_opensearch()
        except Exception as e:  # noqa: BLE001
            report["opensearch"] = dict(ok=False, error=f"{type(e).__name__}: {str(e)[:300]}")

    oks = [v["ok"] for v in report["sources"].values()] + [report["create_rights"]["ok"]]
    if "opensearch" in report:
        oks.append(report["opensearch"]["ok"])
    report["all_ok"] = all(oks)

    Path(a.out).parent.mkdir(parents=True, exist_ok=True)
    Path(a.out).write_text(json.dumps(report, indent=2, default=str))
    print(json.dumps(report, indent=2, default=str))
    return 0 if report["all_ok"] else 1


if __name__ == "__main__":
    sys.exit(main())
