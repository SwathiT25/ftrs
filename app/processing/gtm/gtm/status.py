"""`gtm status`: one view of the whole pipeline (monitor checks + supervisor jobs + cycle watermarks). Read-only."""

import json

from config.settings import resolve_dsn, schema_name
from gtm import supervisor


def main(as_json=False):
    from scripts import monitor_pipeline as mon
    dsn, s = resolve_dsn(), schema_name()
    try:
        rep = mon.collect(dsn, s)
    except Exception as exc:                                       # noqa: BLE001
        rep = dict(now="", schema=s, level="CRIT", checks=[dict(name="monitor", level="CRIT", text=f"cannot query the database: {exc!r}"[:200])])
    sup = supervisor.status()
    if as_json:
        print(json.dumps(dict(report=rep, supervisor=sup), default=str, indent=1))
    else:
        print(mon.render(rep))
        print(f"\nsupervisor: {'running pid ' + str(sup['pid']) + ', heartbeat ' + str(sup['heartbeat_age_s']) + ' s ago' if sup['running'] else 'not running'}")
        for name, j in sorted(sup["jobs"].items()):
            print(f"  {name:<13} last {j.get('last_result') or '-':<7} rc={j.get('last_rc')}  runs={j.get('runs')}  next {j.get('next_due')}")
    return {"OK": 0, "WARN": 1, "CRIT": 2}[rep["level"]]
