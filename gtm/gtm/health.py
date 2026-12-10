"""Health checks for the stages the original monitor did not cover: the raw GDELT feed, the master list, acquisition, the supervisor and
the disk. Called by scripts/monitor_pipeline.py. Read-only.

Pre-cutover the old pipeline is live and this folder's supervisor is not running, so the supervisor/acquire/master-list checks are only
raised when this folder is ACTIVE (its supervisor state file exists, or GTM_PRODUCTION=1). The raw-feed and disk checks always apply."""

import shutil
import time
from datetime import datetime, timezone

from config.settings import ROOT, get_bool
from gtm import supervisor
from gtm.acquire import config as acq
from gtm.acquire import masterlist

OK, WARN, CRIT = "OK", "WARN", "CRIT"
T = dict(raw_warn_min=120, raw_crit_min=300, skew_warn_min=120, masterlist_warn_min=90, masterlist_crit_min=240,
         acquire_warn_min=45, acquire_crit_min=180, hb_warn_s=90, hb_crit_s=300, job_fail_warn=2, job_fail_crit=3,
         disk_warn_gb=40, disk_crit_gb=15)


def active():
    return get_bool("GTM_PRODUCTION", False) or supervisor.STATE.exists()


def _age_min(ts, now):
    t = datetime.strptime(ts, "%Y%m%d%H%M%S").replace(tzinfo=timezone.utc)
    return max(0.0, (now - t).total_seconds() / 60)


def _lvl(v, warn, crit):
    return CRIT if v > crit else WARN if v > warn else OK


def checks(q, tmc_schema, now=None, raw_schema=None, disk_path=None):
    """q(sql, params) -> list of dict rows. -> list of dict(name, level, text, **detail)"""
    now = now or datetime.now(timezone.utc)
    raw = acq.raw_schema(raw_schema)
    out = []

    def add(name, level, text, **d):
        out.append(dict(name=name, level=level, text=text, **d))

    # raw feed freshness, from the file log (cheap: one row per file)
    try:
        rows = q(f"SELECT ftype, max(substr(filename, 1, 14)) AS ts FROM {raw}.{acq.PROCESSED_TABLE} GROUP BY 1")
        newest = {r["ftype"]: r["ts"] for r in rows}
        if not newest:
            add("raw_feed", CRIT, f"no files recorded in {raw}.{acq.PROCESSED_TABLE}")
        else:
            lag = {k: _age_min(v, now) for k, v in newest.items()}
            worst = max(lag.values())
            skew = max(lag.values()) - min(lag.values()) if len(lag) > 1 else 0.0
            lvl = _lvl(worst, T["raw_warn_min"], T["raw_crit_min"])
            if lvl == OK and skew > T["skew_warn_min"]:
                lvl = WARN
            add("raw_feed", lvl, "newest loaded files: " + ", ".join(f"{k} {v[:12]} ({lag[k]:.0f} min behind)" for k, v in sorted(newest.items()))
                + (f"; types are {skew:.0f} min apart" if skew > T["skew_warn_min"] else ""), lag_min=round(worst))
    except Exception as exc:                                        # noqa: BLE001
        add("raw_feed", CRIT, f"cannot read {raw}.{acq.PROCESSED_TABLE}: {exc!r}"[:160])

    # disk (the GKG table and the model cache are large)
    try:
        du = shutil.disk_usage(disk_path or ROOT)
        free = du.free / 1e9
        add("disk", _lvl(-free, -T["disk_warn_gb"], -T["disk_crit_gb"]), f"{free:.0f} GB free ({du.used / du.total * 100:.0f}% used)", free_gb=round(free))
    except OSError as exc:
        add("disk", WARN, f"cannot stat the disk: {exc!r}"[:120])

    if not active():
        add("gtm_supervisor", OK, "not running (pre-cutover: the previous pipeline is live; this folder is not scheduling anything)")
        return out

    # supervisor heartbeat and per-job outcomes
    st = supervisor.status()
    if not st["running"]:
        add("gtm_supervisor", CRIT, "supervisor is not running")
    else:
        hb = st["heartbeat_age_s"]
        add("gtm_supervisor", CRIT if hb is None or hb > T["hb_crit_s"] else WARN if hb > T["hb_warn_s"] else OK,
            f"running (pid {st['pid']}), heartbeat {hb:.0f} s ago" if hb is not None else "running, no heartbeat file", heartbeat_s=hb)
        for name, j in sorted(st["jobs"].items()):
            f = int(j.get("failures", 0) or 0)
            if f >= T["job_fail_warn"]:
                add(f"job_{name}", CRIT if f >= T["job_fail_crit"] else WARN, f"{name} failed {f} time(s) in a row (last rc {j.get('last_rc')}); see logs/{supervisor.JOBS[name]['log']}")
            elif name == "policy_eval" and j.get("last_result") == "failed":
                add("job_policy_eval", WARN, "the weekly policy evaluation failed at its last run (see logs/policy_eval.log): the legacy policy will lapse")

    if "acquire" in supervisor.disabled_jobs():
        add("acquire", OK, "switched off (GTM_DISABLE_JOBS): another writer feeds raw.gdelt_* until it is stopped; the raw_feed check above still watches the data")
        return out

    # master list age (a stale list makes acquisition report "nothing new" forever without erroring)
    ml = masterlist.lag_minutes(now=now)
    if ml is None:
        add("masterlist", CRIT, "no local master file list")
    else:
        add("masterlist", _lvl(ml, T["masterlist_warn_min"], T["masterlist_crit_min"]), f"newest entry {masterlist.newest_ts()} ({ml:.0f} min behind)", lag_min=round(ml))

    # acquisition runs
    try:
        r = q("SELECT status, started_at, finished_at, counts FROM " + f"{tmc_schema}.run_log WHERE stage = 'acquire' ORDER BY run_id DESC LIMIT 20")
        if not r:
            add("acquire", WARN, "no acquire run recorded yet")
        else:
            last_ok = next((x for x in r if x["status"] == "ok"), None)
            age = (now - last_ok["started_at"]).total_seconds() / 60 if last_ok else None
            bad = next((i for i, x in enumerate(r) if x["status"] == "ok"), len(r))
            if age is None:
                add("acquire", CRIT, f"no successful acquire cycle in the last {len(r)} runs")
            else:
                c = last_ok["counts"] or {}
                add("acquire", _lvl(age, T["acquire_warn_min"], T["acquire_crit_min"]),
                    f"last ok {age:.0f} min ago ({c.get('loaded_files', 0)} files, {c.get('rows_inserted', 0)} rows)" + (f"; {bad} failed run(s) since" if bad else ""), age_min=round(age))
    except Exception as exc:                                        # noqa: BLE001
        add("acquire", WARN, f"cannot read acquire runs: {exc!r}"[:140])
    return out
