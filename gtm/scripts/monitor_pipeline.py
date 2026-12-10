#!/usr/bin/env python3
"""Read-only health monitor of the live classification pipeline (tmc). All times are UTC. It never writes to the database.

  .venv/bin/python scripts/monitor_pipeline.py                  one report; exit code 0 = OK, 1 = WARN, 2 = CRITICAL
  .venv/bin/python scripts/monitor_pipeline.py --watch 300      repeat every 5 minutes (use with nohup, see scripts/run_cycle_nohup.sh)
  .venv/bin/python scripts/monitor_pipeline.py --json           machine-readable
  .venv/bin/python scripts/monitor_pipeline.py --alert-log logs/pipeline_alerts.log    append a line whenever the overall level changes

Checks: halt state, ingest/final watermark lag, last metrics build, last cycle result and consecutive failures, rewrite-wave deferral,
the legacy-label policy (its evaluation lapses after 8 days and the ~34,500 flagged labels then leave the metrics), plane conflicts, labels
waiting to be reclassified, recovery runs stuck before COMPLETE.
"""

import argparse
import json
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from config import gates, settings  # noqa: E402
from config.settings import resolve_dsn, schema_name  # noqa: E402
from gtm import health  # noqa: E402
from tmc import db, recovery  # noqa: E402

OK, WARN, CRIT = "OK", "WARN", "CRIT"
RANK = {OK: 0, WARN: 1, CRIT: 2}
REGRESSION_RUNS = (1474, 1484)          # stay at QA_VALIDATED by design (re-validated historical runs)
THRESH = dict(ingest_lag_warn_min=150, ingest_lag_crit_min=360, final_lag_warn_h=6, final_lag_crit_h=18, metrics_warn_h=4, metrics_crit_h=14,
              defer_warn_h=3, policy_eval_warn_d=6.0, policy_eval_crit_d=7.5, policy_valid_warn_d=7.0, stuck_run_h=3)


def utcnow():
    return datetime.now(timezone.utc)


def parse(ts):
    if ts is None:
        return None
    if isinstance(ts, datetime):
        return ts if ts.tzinfo else ts.replace(tzinfo=timezone.utc)
    return datetime.fromisoformat(str(ts).replace("Z", "+00:00"))


def minutes_ago(ts, now):
    return None if ts is None else (now - parse(ts)).total_seconds() / 60


def collect(dsn, s):
    now = utcnow()
    q = lambda sql, p=None: [dict(r) for r in db.fetch(dsn, sql, p)]
    wm = {r["stage"]: r for r in q(f"SELECT stage, value, updated_at FROM {s}.pipeline_watermark")}
    out = dict(now=now.isoformat(timespec="seconds"), schema=s, checks=[])

    def add(name, level, text, **detail):
        out["checks"].append(dict(name=name, level=level, text=text, **detail))

    # 1 halt
    halt = wm.get("cycle_halt")
    if halt:
        h = recovery.parse_halt(halt["value"])                    # JSON {at, kind, run_id, reason}; older plain-text halts still parse below
        if h:
            add("halt", CRIT, f"HALTED ({h.get('kind')}) since {str(h.get('at'))[:19]} UTC" + (f", run {h['run_id']}" if h.get("run_id") else "") + f": {str(h.get('reason', ''))[:150]}", kind=h.get("kind"))
        else:
            since, _, why = str(halt["value"]).partition(" ")
            add("halt", CRIT, f"HALTED since {since[:19]} UTC: {why[:150]}")
    else:
        add("halt", OK, "not halted")

    # 1b scope gate: the confidence filter shown in the UI (config/gates.py)
    g = q(f"SELECT gate_version, min_confidence, min_margin, excluded_domains FROM {s}.gate_config WHERE is_active")
    if len(g) != 1:
        add("scope_gate", CRIT, f"expected exactly one active gate, found {len(g)}")
    elif not gates.is_known(g[0]):
        add("scope_gate", CRIT, f"active gate {g[0]['gate_version']} is not a registered gate (config/gates.py)")
    elif g[0]["gate_version"] != gates.EXPECTED_ACTIVE:
        add("scope_gate", WARN, f"active gate is {g[0]['gate_version']} (min confidence {float(g[0]['min_confidence']):g}), expected {gates.EXPECTED_ACTIVE}")
    else:
        add("scope_gate", OK, f"{g[0]['gate_version']}: D01-D09 shown only at confidence >= {float(g[0]['min_confidence']):g}; D00 excluded")

    # 2 watermarks
    ing = wm.get("cycle_ingested_until")
    lag = minutes_ago(ing["value"], now) if ing else None
    if lag is None:
        add("ingest_watermark", CRIT, "no ingest watermark")
    else:
        lvl = CRIT if lag > THRESH["ingest_lag_crit_min"] else WARN if lag > THRESH["ingest_lag_warn_min"] else OK
        add("ingest_watermark", lvl, f"ingested up to {str(ing['value'])[:19]} UTC ({lag:.0f} min behind)", lag_min=round(lag))
    fin = wm.get("cycle_final_until")
    flag = minutes_ago(fin["value"], now) if fin else None
    if flag is None:
        add("final_watermark", WARN, "no completed run recorded yet (final watermark moves only when metrics are built)")
    else:
        h = flag / 60
        add("final_watermark", CRIT if h > THRESH["final_lag_crit_h"] else WARN if h > THRESH["final_lag_warn_h"] else OK,
            f"metrics complete up to {str(fin['value'])[:19]} UTC ({h:.1f} h behind)", lag_h=round(h, 1))

    # 3 metrics build
    try:
        mb = q(f"SELECT built_at, horizon, runtime_s FROM {s}.m_build_log ORDER BY built_at DESC LIMIT 1")
    except Exception:                                              # noqa: BLE001  (a fresh schema has no metrics table yet)
        mb = None
    if mb:
        h = minutes_ago(mb[0]["built_at"], now) / 60
        add("metrics_build", CRIT if h > THRESH["metrics_crit_h"] else WARN if h > THRESH["metrics_warn_h"] else OK,
            f"last build {h:.1f} h ago, horizon {str(mb[0]['horizon'])[:16]} UTC, took {float(mb[0]['runtime_s'] or 0):.0f} s", age_h=round(h, 1))
    else:
        add("metrics_build", CRIT, "no metrics build recorded")

    # 4 last cycles
    cyc = q(f"SELECT run_id, status, started_at, finished_at, note, counts FROM {s}.run_log WHERE stage = 'cycle' ORDER BY run_id DESC LIMIT 6")
    if cyc:
        fails = int(str(wm.get("cycle_consecutive_failures", {}).get("value", 0) or 0))
        last = cyc[0]
        txt = f"last cycle #{last['run_id']} {last['status']} at {str(last['started_at'])[:19]} UTC" + (f" ({last['note']})" if last["note"] else "")
        add("last_cycle", CRIT if fails >= 2 else WARN if fails == 1 or last["status"] == "failed" else OK, txt + (f"; {fails} consecutive failure(s)" if fails else ""))
        c = last["counts"] or {}
        if isinstance(c, dict) and c.get("wave"):
            add("wave_passthrough", OK, f"last cycle proceeded through a re-stamp-only wave: {c['wave'].get('reason', '')[:160]}")
    else:
        add("last_cycle", WARN, "no cycle recorded")

    # 5 rewrite-wave deferral
    try:
        ev = q(f"SELECT kind, at FROM {s}.rewrite_gate_event ORDER BY seq DESC LIMIT 200")
        recent_alert = [e for e in ev if e["kind"] == "alert" and minutes_ago(e["at"], now) < 360]
        if ev and ev[0]["kind"] == "defer":
            first = min(e["at"] for e in ev[: next((i for i, e in enumerate(ev) if e["kind"] == "proceed"), len(ev))])
            hrs = minutes_ago(first, now) / 60
            add("rewrite_wave_gate", WARN if hrs > THRESH["defer_warn_h"] else OK, f"deferred for {hrs:.1f} h (content is being rewritten; no timeout override by design)")
        elif recent_alert:
            add("rewrite_wave_gate", WARN, f"{len(recent_alert)} alert event(s) in the last 6 h (unusual share of changed content during a wave)")
        else:
            add("rewrite_wave_gate", OK, "not deferred")
    except Exception as exc:                                       # noqa: BLE001  (pre-migration schema)
        add("rewrite_wave_gate", WARN, f"cannot read the gate events: {exc!r}"[:140])

    # 6 policy (evaluation lapses after 8 days: the flagged same-body class then leaves the metrics)
    try:
        p = q(f"SELECT seq, status, approved_by, valid_until, evaluated_at FROM {s}.eligibility_policy WHERE policy_name = 'legacy_same_body_flagged' ORDER BY seq DESC LIMIT 1")
        if not p:
            add("legacy_policy", WARN, "no policy recorded (flagged same-body labels are NOT eligible until approved)")
        else:
            p = p[0]
            ev_d = minutes_ago(p["evaluated_at"], now) / 1440
            vu_d = -minutes_ago(p["valid_until"], now) / 1440
            if p["status"] != "approved":
                add("legacy_policy", CRIT, f"policy is {p['status']}: ~34,500 flagged legacy labels are OUT of the metrics until a person re-approves")
            elif ev_d > THRESH["policy_eval_crit_d"] or vu_d < 0:
                add("legacy_policy", CRIT, f"policy evaluation {ev_d:.1f} d old / valid_until in {vu_d:.1f} d: the flagged class leaves the metrics at 8 d; run scripts/weekly_policy_evaluation.sh")
            elif ev_d > THRESH["policy_eval_warn_d"] or vu_d < THRESH["policy_valid_warn_d"]:
                add("legacy_policy", WARN, f"policy evaluated {ev_d:.1f} d ago (must be < 8 d), valid for {vu_d:.0f} more days: run scripts/weekly_policy_evaluation.sh")
            else:
                add("legacy_policy", OK, f"approved; evaluated {ev_d:.1f} d ago; valid for {vu_d:.0f} more days")
    except Exception as exc:                                       # noqa: BLE001
        add("legacy_policy", WARN, f"cannot read the policy: {exc!r}"[:140])

    # 7 plane conflicts and labels waiting for reclassification
    try:
        pc = q(f"SELECT count(*) AS n FROM {s}.v_article_plane_current WHERE status = 'conflict'")[0]["n"]
        add("plane_conflicts", CRIT if pc > 160 else WARN if pc > 30 else OK, f"{pc} article(s) in OpenSearch-vs-Postgres conflict (ineligible until re-synced; tolerated up to 0.1%)", n=pc)
        # cheap by design (a few seconds): start from the small observations table (articles whose source changed) and look labels up by primary key.
        # The full eligibility views cost minutes at production scale and must not be evaluated by a monitor that runs every few minutes.
        st = q(f"""SELECT count(*) AS n FROM {s}.v_article_current_input cur
                     JOIN {s}.article_label b ON b.source_table = cur.source_table AND b.article_id = cur.article_id
                    WHERE cur.state = 'present'
                      AND CASE WHEN b.classification_input_hash IS NOT NULL THEN b.classification_input_hash IS DISTINCT FROM cur.classification_input_hash
                               ELSE b.content_hash IS DISTINCT FROM cur.body_hash END
                      AND NOT EXISTS (SELECT 1 FROM {s}.article_label_revision r
                                       WHERE r.source_table = b.source_table AND r.article_id = b.article_id AND r.model_version = b.model_version
                                         AND r.classification_input_hash = cur.classification_input_hash)""")[0]["n"]
        add("unresolved_stale", WARN if st else OK, f"{st} stale label(s) without an eligible replacement (the next cycle's resolve step reclassifies them)", n=st)
    except Exception as exc:                                       # noqa: BLE001
        add("plane_conflicts", WARN, f"cannot read validity/plane views: {exc!r}"[:140])

    # 8 recovery runs stuck before COMPLETE
    try:
        rs = q(f"""SELECT run_id, state, max(at) AS at FROM {s}.v_recovery_state WHERE state <> 'COMPLETE' AND run_id <> ALL(%s) GROUP BY run_id, state""", (list(REGRESSION_RUNS),))
        stuck = [r for r in rs if minutes_ago(r["at"], now) / 60 > THRESH["stuck_run_h"]]
        add("recovery_runs", WARN if stuck else OK,
            ("runs not COMPLETE for > %d h: " % THRESH["stuck_run_h"] + ", ".join(f"#{r['run_id']} {r['state']}" for r in stuck)) if stuck else "no run stuck before COMPLETE (they finish at the next metrics build)")
    except Exception as exc:                                       # noqa: BLE001
        add("recovery_runs", WARN, f"cannot read recovery state: {exc!r}"[:140])

    # 9 raw GDELT feed, master list, acquisition, supervisor, disk (gtm/health.py)
    try:
        for c in health.checks(q, s, now):
            add(**c)
    except Exception as exc:                                       # noqa: BLE001
        add("gtm_health", WARN, f"cannot evaluate the gtm checks: {exc!r}"[:140])

    out["level"] = max((c["level"] for c in out["checks"]), key=RANK.get)
    return out


def render(rep):
    sym = {OK: " OK ", WARN: "WARN", CRIT: "CRIT"}
    lines = [f"pipeline monitor  {rep['now']} UTC  schema={rep['schema']}  overall={rep['level']}"]
    lines += [f"  [{sym[c['level']]}] {c['name']:<18} {c['text']}" for c in rep["checks"]]
    return "\n".join(lines)


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--watch", type=int, default=0, help="repeat every N seconds")
    ap.add_argument("--json", action="store_true")
    ap.add_argument("--alert-log", default=None, help="append a UTC line to this file whenever the overall level changes")
    ap.add_argument("--alert-cmd", default=settings.get("GTM_ALERT_CMD"),
                    help="command run on every level change with the message as its last argument (e.g. a mail or chat script); env GTM_ALERT_CMD")
    a = ap.parse_args()
    prev = None
    while True:
        settings.reload_env()                                      # the DB address can change under a long-running monitor
        dsn, s = resolve_dsn(), schema_name()
        try:
            rep = collect(dsn, s)
        except Exception as exc:                                   # noqa: BLE001  (database unreachable etc.)
            rep = dict(now=utcnow().isoformat(timespec="seconds"), schema=s, level=CRIT, checks=[dict(name="monitor", level=CRIT, text=f"cannot query the database: {exc!r}"[:200])])
        print(json.dumps(rep, default=str) if a.json else render(rep), flush=True)
        bad = "; ".join(f"{c['name']}: {c['text']}" for c in rep["checks"] if c["level"] != OK)[:600]
        if a.alert_log and rep["level"] != prev:
            with open(a.alert_log, "a") as fh:
                fh.write(f"{rep['now']} UTC level {prev} -> {rep['level']} {bad}\n")
        if a.alert_cmd and rep["level"] != prev and not (prev is None and rep["level"] == OK):
            try:
                import shlex
                import subprocess
                subprocess.run(shlex.split(a.alert_cmd) + [f"pipeline {prev} -> {rep['level']}: {bad if rep['level'] != OK else 'recovered'}"[:900]], timeout=30, check=False)
            except Exception as exc:                               # noqa: BLE001  (an alert hook must never stop the monitor)
                print(f"alert command failed: {exc!r}", flush=True)
        prev = rep["level"]
        if not a.watch:
            return RANK[rep["level"]]
        time.sleep(a.watch)


if __name__ == "__main__":
    sys.exit(main())
