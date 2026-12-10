"""`gtm smoke`: end-to-end smoke tests. They READ production (OpenSearch, raw GDELT) and WRITE ONLY throwaway staging schemas (tmc_stage_*).

  acquire_real      download + load the newest real GDELT slot into a staging raw schema; a second run is idle; CSVs removed; day log written
  opensearch_scan   a bounded search_after scan returns every field the cycle needs
  raw_visibility    the staging pipeline sees production's raw GDELT tables and the join keys the mapping uses
  halt_gating       a halt turns the monitor CRITICAL; a QA halt cannot be cleared without the recovery gates; a failures halt can
  lock_isolation    a staging cycle holds its OWN lock: a second staging cycle exits at once and the production lock is untouched
  monitor_levels    the monitor reports the staging schema without crashing and flips OK -> CRIT -> OK with the halt
  supervisor_live   a real supervisor (staging mode) writes its heartbeat, schedules every job but the production-only one, and stops cleanly
  watchdog_live     kill that supervisor: the watchdog restarts it
  production_guard  the same commands refuse production while GTM_PRODUCTION=0
The full cycle (classify -> QA -> map -> metrics) is rehearsed separately: gtm.rehearsal.
"""

import json
import os
import secrets
import signal
import subprocess
import time
from datetime import datetime, timedelta, timezone

import psycopg
from psycopg.rows import dict_row

from config.settings import ROOT, resolve_dsn
from gtm import rehearsal, supervisor
from gtm.acquire import config as acq
from gtm.acquire import download, loop, masterlist

PY = str(ROOT / ".venv" / "bin" / "python")


class Ctx:
    def __init__(self):
        self.dsn = resolve_dsn()
        self.tag = "smoke" + secrets.token_hex(3)
        self.stage, self.raw = rehearsal.names(self.tag)
        self.created = False

    def env(self, **extra):
        e = dict(os.environ, TMC_SCHEMA=self.stage, GTM_RAW_SCHEMA=self.raw, HF_HUB_OFFLINE="1")
        e.pop("GTM_PRODUCTION", None)
        e.update(extra)
        return e

    def ensure_stage(self):
        if not self.created:
            rehearsal.create(self.dsn, self.tag, since_minutes=30)
            self.created = True

    def cleanup(self):
        try:
            rehearsal.drop(self.dsn, self.tag)
        except Exception:                                           # noqa: BLE001
            pass
        for f in ("supervisor.json", "supervisor.pid", "watchdog.json"):
            (ROOT / "state" / f).unlink(missing_ok=True)


def _sh(ctx, args, timeout=240, **env):
    return subprocess.run(args, cwd=ROOT, env=ctx.env(**env), capture_output=True, text=True, timeout=timeout)


# ------------------------------------------------------------------------------------------------------------------ checks
def acquire_real(ctx):
    ctx.ensure_stage()
    r1 = masterlist.refresh()
    if r1["status"] == "failed":
        return False, f"master list refresh failed: {r1['error']}"
    res = loop.acquire_once(ctx.dsn, raw_schema=ctx.raw, tmc_schema=None, lookback_hours=1, keep_csv=False)
    if res["result"] != "ok" or res["loaded_files"] < 3 or res["errors"]:
        return False, f"first run: {json.dumps({k: res[k] for k in ('result', 'todo', 'loaded_files', 'pending', 'errors', 'note') if k in res}, default=str)[:300]}"
    res2 = loop.acquire_once(ctx.dsn, raw_schema=ctx.raw, tmc_schema=None, lookback_hours=1)
    left = list(acq.DATA_DIR.rglob("*.csv"))
    with psycopg.connect(ctx.dsn) as c:
        n = {ft: c.execute(f'SELECT count(*) FROM "{ctx.raw}"."{acq.TABLES[ft]}"').fetchone()[0] for ft in acq.FTYPES}
        pf = c.execute(f'SELECT count(*) FROM "{ctx.raw}"."{acq.PROCESSED_TABLE}"').fetchone()[0]
        dl = c.execute(f'SELECT count(*) FROM "{ctx.raw}"."{acq.DAY_LOG_TABLE}"').fetchone()[0]
        zipsrc = c.execute(f'SELECT count(*) FROM "{ctx.raw}"."{acq.TABLES["export"]}" WHERE source_file LIKE %s', ("%.export.CSV.zip",)).fetchone()[0]
    idle_ok = res2["loaded_files"] == 0 and res2["todo"] == res2.get("pending", 0)
    ok = idle_ok and all(v > 0 for v in n.values()) and pf == res["loaded_files"] and dl >= 3 and not left and zipsrc == n["export"]
    return ok, (f"loaded {res['loaded_files']} files ({res['pending']} not yet published, retried later): events {n['export']:,}, mentions {n['mentions']:,}, "
                f"gkg {n['gkg']:,} rows; file log {pf}; day log {dl}; second run loaded {res2['loaded_files']}; CSVs left {len(left)}")


def opensearch_scan(ctx):
    from config.settings import opensearch_settings
    from tmc.ingest import os_articles
    from tmc.os_client import make_client
    cfg = opensearch_settings()
    client = make_client(cfg)
    since = (datetime.now(timezone.utc) - timedelta(minutes=90)).isoformat()
    body = {"size": 50, "_source": list(os_articles.FIELDS), "sort": [{"ingested_at": "asc"}, {"_doc": "asc"}],
            "query": {"range": {"ingested_at": {"gte": since}}}}
    hits = client.search(index=cfg["index"], body=body)["hits"]["hits"]
    if not hits:
        return False, "no documents ingested in the last 90 minutes"
    need = [f for f in os_articles.FIELDS if f not in ("gdelt",)]
    missing = {f: sum(1 for h in hits if h["_source"].get(f) in (None, "")) for f in need}
    must = ("url", "title", "content", "article_id", "source_table", "content_hash")
    bad = {f: n for f, n in missing.items() if f in must and n}
    emb = sum(1 for h in hits if h["_source"].get("embedding"))
    return (not bad), f"{len(hits)} docs; fields present: {', '.join(must)}; stored embeddings on {emb}/{len(hits)}" + (f"; MISSING {bad}" if bad else "")


def raw_visibility(ctx):
    with psycopg.connect(ctx.dsn, options="-c default_transaction_read_only=on -c statement_timeout=60000") as c:
        have = {t: c.execute("SELECT to_regclass(%s) IS NOT NULL", (f"raw.{t}",)).fetchone()[0] for t in acq.TABLES.values()}
        newest = c.execute("SELECT max(dateadded) FROM raw.gdelt_events").fetchone()[0]
        idx = {r[0] for r in c.execute("SELECT indexname FROM pg_indexes WHERE schemaname = 'raw' AND tablename IN ('gdelt_mentions', 'gdelt_gkg')").fetchall()}
    need = {"mentions_mentionidentifier_idx", "gkg_v2documentidentifier_idx", "mentions_globaleventid_idx"}
    return all(have.values()) and need <= idx, f"raw tables {', '.join(k for k, v in have.items() if v)}; newest dateadded {newest}; join indexes {'present' if need <= idx else 'MISSING ' + str(need - idx)}"


def halt_gating(ctx):
    ctx.ensure_stage()
    from scripts import run_cycle as rc
    dsn, s = ctx.dsn, ctx.stage
    rc.wm_set(dsn, s, rc.HALT_KEY, rc.halt_record("qa", "QA failed for run 999999 (smoke test)", 999999))
    rc.wm_set(dsn, s, rc.FAIL_KEY, 3)
    r_qa = _sh(ctx, [PY, "scripts/run_cycle.py", "--clear-halt"])
    still = rc.wm_get(dsn, s, rc.HALT_KEY) is not None
    refused = r_qa.returncode in (3,) and still
    rc.wm_set(dsn, s, rc.HALT_KEY, rc.halt_record("failures", "3 consecutive failures (smoke test)"))
    r_f = _sh(ctx, [PY, "scripts/run_cycle.py", "--clear-halt"])
    cleared = r_f.returncode == 0 and rc.wm_get(dsn, s, rc.HALT_KEY) is None
    return refused and cleared, f"QA-style halt: clear {'refused (rc 3)' if refused else 'NOT refused, rc ' + str(r_qa.returncode)}; failures halt: {'cleared' if cleared else 'NOT cleared, rc ' + str(r_f.returncode) + ' ' + (r_f.stdout + r_f.stderr)[-150:]}"


def lock_isolation(ctx):
    """a staging cycle takes its OWN lock key. Production's key is only READ from pg_locks (never taken: taking it, even briefly,
    could make the live hourly cycle skip a run)."""
    from config.settings import advisory_lock
    ctx.ensure_stage()
    key = advisory_lock(2, ctx.stage)
    holder = psycopg.connect(ctx.dsn, autocommit=True)
    try:
        holder.execute("SELECT pg_advisory_lock(%s, %s)", key)
        t0 = time.time()
        r = _sh(ctx, [PY, "scripts/run_cycle.py", "--once"], timeout=120)
        quick = time.time() - t0 < 60 and "another cycle is already running" in r.stdout
        held = holder.execute("SELECT count(*) FROM pg_locks WHERE locktype = 'advisory' AND classid = 7411 AND objid = 2 AND granted").fetchone()[0]
        distinct = key != (7411, 2)
        return quick and distinct, (f"second staging cycle {'exited at once' if quick else 'DID NOT exit'} on its own key {key}; production key (7411, 2) is "
                                    f"{'held by the live cycle right now (not touched)' if held else 'free (not touched)'}")
    finally:
        holder.close()


def monitor_levels(ctx):
    ctx.ensure_stage()
    from scripts import monitor_pipeline as mon
    from scripts import run_cycle as rc
    rep0 = mon.collect(ctx.dsn, ctx.stage)
    names = {c["name"] for c in rep0["checks"]}
    needed = {"halt", "ingest_watermark", "raw_feed", "disk", "gtm_supervisor"}
    rc.wm_set(ctx.dsn, ctx.stage, rc.HALT_KEY, rc.halt_record("failures", "smoke test"))
    halted = next(c for c in mon.collect(ctx.dsn, ctx.stage)["checks"] if c["name"] == "halt")["level"]
    rc.wm_del(ctx.dsn, ctx.stage, rc.HALT_KEY)
    cleared = next(c for c in mon.collect(ctx.dsn, ctx.stage)["checks"] if c["name"] == "halt")["level"]
    return needed <= names and halted == "CRIT" and cleared == "OK", f"{len(names)} checks; halt -> {halted}, cleared -> {cleared}; overall on an empty staging schema: {rep0['level']}"


def _hb(timeout=40):
    t0 = time.time()
    while time.time() - t0 < timeout:
        st = supervisor.read_state()
        if st and time.time() - st["heartbeat_epoch"] < 20:
            return st
        time.sleep(1)
    return None


def supervisor_live(ctx):
    ctx.ensure_stage()
    for f in ("supervisor.json", "supervisor.pid"):
        (ROOT / "state" / f).unlink(missing_ok=True)
    p = subprocess.Popen([PY, "-m", "gtm", "supervisor", "run"], cwd=ROOT, env=ctx.env(), stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True)
    try:
        st = _hb()
        if not st:
            return False, "no heartbeat within 40 s"
        jobs = sorted(st["jobs"])
        ok = jobs == ["acquire", "cycle", "housekeeping"] and st["pid"] == p.pid
        p.send_signal(signal.SIGTERM)
        p.wait(timeout=30)
        gone = not (ROOT / "state" / "supervisor.pid").exists()
        return ok and gone, f"heartbeat from pid {st['pid']}; jobs {jobs} (policy_eval correctly absent in staging); stopped cleanly: {gone}"
    finally:
        if p.poll() is None:
            p.kill()


def watchdog_live(ctx):
    ctx.ensure_stage()
    from gtm import watchdog
    for f in ("supervisor.json", "supervisor.pid", "watchdog.json"):
        (ROOT / "state" / f).unlink(missing_ok=True)
    env = ctx.env()
    r0 = subprocess.run([PY, "-m", "gtm", "watchdog"], cwd=ROOT, env=env, capture_output=True, text=True, timeout=60)
    started = "restarted: supervisor" in r0.stdout and _hb(40) is not None
    pid = int((ROOT / "state" / "supervisor.pid").read_text()) if (ROOT / "state" / "supervisor.pid").exists() else None
    killed = False
    if pid:
        os.kill(pid, signal.SIGKILL)
        killed = True
        time.sleep(2)
    for f in ("supervisor.json",):
        (ROOT / "state" / f).unlink(missing_ok=True)                    # as if the dead supervisor's heartbeat had aged out
    r1 = subprocess.run([PY, "-m", "gtm", "watchdog"], cwd=ROOT, env=env, capture_output=True, text=True, timeout=60)
    back = "restarted: supervisor" in r1.stdout and _hb(40) is not None
    new_pid = (ROOT / "state" / "supervisor.pid").read_text().strip() if (ROOT / "state" / "supervisor.pid").exists() else None
    if new_pid:
        try:
            os.kill(int(new_pid), signal.SIGTERM)
        except OSError:
            pass
    for m in ("monitor",):                                                # the watchdog also started a monitor; stop what it started
        for pid_, _, args in watchdog.list_procs():
            if watchdog.PATTERNS[m] in args and "--alert-log logs/pipeline_alerts.log" in args:
                try:
                    os.kill(pid_, signal.SIGTERM)
                except OSError:
                    pass
    return started and killed and back and new_pid and str(pid) != new_pid, f"started from nothing: {started}; killed pid {pid}; restarted as pid {new_pid}: {back}"


def production_guard(ctx):
    e = dict(os.environ, TMC_SCHEMA="tmc")
    e.pop("GTM_RAW_SCHEMA", None)
    e["GTM_PRODUCTION"] = "0"
    out = []
    for args in (["supervisor", "start"], ["acquire"], ["cycle"]):
        r = subprocess.run([PY, "-m", "gtm", *args], cwd=ROOT, env=e, capture_output=True, text=True, timeout=60)
        out.append((args[0], r.returncode, "REFUSED" in r.stderr))
    return all(rc == 4 and ref for _, rc, ref in out), "; ".join(f"{a}: rc {rc} {'refused' if ref else 'NOT refused'}" for a, rc, ref in out)


CHECKS = [("acquire_real", acquire_real), ("opensearch_scan", opensearch_scan), ("raw_visibility", raw_visibility), ("halt_gating", halt_gating),
          ("lock_isolation", lock_isolation), ("monitor_levels", monitor_levels), ("supervisor_live", supervisor_live),
          ("watchdog_live", watchdog_live), ("production_guard", production_guard)]


def main(only=None, as_json=False):
    ctx = Ctx()
    results = []
    try:
        for name, fn in CHECKS:
            if only and name not in only:
                continue
            t0 = time.time()
            try:
                ok, detail = fn(ctx)
            except Exception as exc:                                  # noqa: BLE001 (a crashing check is a failed check)
                ok, detail = False, f"crashed: {type(exc).__name__}: {str(exc)[:200]}"
            results.append(dict(name=name, ok=bool(ok), seconds=round(time.time() - t0, 1), detail=detail))
            if not as_json:
                print(f"[{'PASS' if ok else 'FAIL'}] {name:<16} {detail}  ({results[-1]['seconds']} s)", flush=True)
    finally:
        ctx.cleanup()
    if as_json:
        print(json.dumps(results, indent=1))
    failed = [r["name"] for r in results if not r["ok"]]
    if not as_json:
        print(f"\nsmoke: {len(results) - len(failed)}/{len(results)} passed" + (f"; FAILED: {', '.join(failed)}" if failed else ""))
    return 1 if failed else 0
