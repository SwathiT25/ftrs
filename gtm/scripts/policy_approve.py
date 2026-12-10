#!/usr/bin/env python3
"""The ONLY way to (re)approve the legacy same-body-flagged class or to activate a different inference configuration. Both are decisions
by a person: nothing in the pipeline restores a tripped policy automatically.

  .venv/bin/python scripts/policy_approve.py status
  .venv/bin/python scripts/policy_approve.py flag-class                      # append the same-body flagged class to legacy_flag (UTC reading)
  .venv/bin/python scripts/policy_approve.py evaluate --audit-file A.json [--control-file C.json]   # record the trigger evaluation (UTC reading)
  .venv/bin/python scripts/policy_approve.py approve --approved-by "<name>" --evidence-file reports/stale_label_audit_<schema>.json [--valid-days 30]
  .venv/bin/python scripts/policy_approve.py activate-config --config-id <id> --decided-by "<name>" --note "<why>"

The production schema `tmc` additionally needs --production and TMC_ALLOW_PRODUCTION_MIGRATION=1.
"""

import argparse
import json
import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from config.settings import MODEL_VERSION, resolve_dsn, schema_name  # noqa: E402
from tmc import db, eligibility  # noqa: E402


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("status")
    sub.add_parser("flag-class")
    e = sub.add_parser("evaluate")
    e.add_argument("--audit-file", required=True, help="a full stale_label_audit JSON (--section all)")
    e.add_argument("--control-file", default=None, help="optional drift rerun JSON (larger control sample) that replaces the drift section")
    e.add_argument("--reading", default="utc", choices=["utc", "band_ist", "ist"])
    p = sub.add_parser("approve")
    p.add_argument("--approved-by", required=True)
    p.add_argument("--evidence-file", required=True)
    p.add_argument("--valid-days", type=int, default=eligibility.DEFAULT_VALID_DAYS)
    p.add_argument("--reason", default="explicit approval")
    c = sub.add_parser("activate-config")
    c.add_argument("--config-id", required=True)
    c.add_argument("--decided-by", required=True)
    c.add_argument("--note", required=True)
    ap.add_argument("--production", action="store_true")
    a = ap.parse_args()
    dsn, s = resolve_dsn(), schema_name()
    if a.cmd != "status" and s == "tmc" and not (a.production and os.environ.get("TMC_ALLOW_PRODUCTION_MIGRATION") == "1"):
        raise SystemExit("refusing to write to the production schema 'tmc' without --production and TMC_ALLOW_PRODUCTION_MIGRATION=1")
    with db.connect(dsn) as conn:
        if a.cmd == "status":
            row = eligibility.active_policy(conn.cursor(), s)
            ok = eligibility.policy_ok(conn.cursor(), s)
            print(json.dumps(dict(active_policy=row, flagged_class_currently_eligible=ok), indent=2, default=str))
            return 0
        if a.cmd == "flag-class":
            from psycopg import IsolationLevel
            from tmc.ingest import freshness as fr
            conn.set_isolation_level(IsolationLevel.REPEATABLE_READ)
            conn.execute("SET statement_timeout = '3h'")
            before = conn.execute(f"SELECT count(*) AS n FROM {s}.legacy_flag").fetchone()
            n = eligibility.flag_same_body(conn, s, "scraped_articles_trusted", fr.source_spec("scraped_articles_trusted"))
            conn.commit()
            total = conn.execute(f"SELECT count(*) AS n FROM {s}.legacy_flag").fetchone()
            print(json.dumps(dict(newly_flagged=n, legacy_flag_before=before["n"], legacy_flag_total=total["n"], reading="utc (conservative superset)")))
            return 0
        if a.cmd == "evaluate":
            from analysis import stale_label_audit as sla
            audit = json.loads(Path(a.audit_file).read_text())
            sec = dict(audit["sections"])
            note = "drift from the audit itself"
            if a.control_file:
                sec["drift"] = json.loads(Path(a.control_file).read_text())["sections"]["drift"]
                note = f"drift (flagged and unflagged control) from {a.control_file}"
            plain = sec["coverage"]["scraped_articles"]["counters"]
            mut = int(plain.get("n_tup_upd", 0)) + int(plain.get("n_tup_del", 0))
            metrics = sla.metrics_for_triggers(sec["counts"], sec["coverage"], sec["drift"], sec["title"], sec["parity"], mut, reading=a.reading)
            r = eligibility.record_evaluation(conn, s, metrics, evidence=dict(audit=a.audit_file, reading=a.reading, drift_source=note,
                                              timestamp_semantics="reports/TIMESTAMP_SEMANTICS.md"))
            conn.commit()
            print(json.dumps(dict(result=r, metrics=metrics), indent=2, default=str))
            return 0
        if a.cmd == "approve":
            evidence = json.loads(Path(a.evidence_file).read_text())
            r = eligibility.approve(conn, s, a.approved_by, evidence, valid_days=a.valid_days, reason=a.reason)
            conn.commit()
            print(json.dumps(dict(approved=True, seq=r["seq"] if isinstance(r, dict) else r[0], by=a.approved_by), indent=2))
            return 0
        with conn.cursor() as cur:
            cur.execute(f"SELECT 1 FROM {s}.inference_config WHERE config_id = %s", (a.config_id,))
            if not cur.fetchone():
                raise SystemExit(f"unknown config id {a.config_id}")
            cur.execute(f"""INSERT INTO {s}.inference_config_state (model_version, config_id, role, decided_by, note)
                            VALUES (%s, %s, 'active', %s, %s)""", (MODEL_VERSION, a.config_id, a.decided_by, a.note))
        conn.commit()
        print(json.dumps(dict(activated=a.config_id, by=a.decided_by)))
    return 0


if __name__ == "__main__":
    sys.exit(main())
