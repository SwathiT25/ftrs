"""Entrypoints: `serve` (control API + supervisor of one process per feed), `loop --feed X` (one feed's schedule loop),
`run-once --feed X`, `backfill --feed X --from D --to D --step-hours N`."""
from __future__ import annotations

import argparse
import sys
import threading
import time
from datetime import datetime, timedelta, timezone

from .feeds import FEED_NAMES, build_feed, safe_build
from .platform.config import load_settings
from .runner.feed import backfill, due, run_feed
from .runner.ledger import Ledger
from .runner.schedule import parse_schedule
from .runner.supervisor import Supervisor


def initial_last(ledger: Ledger, feed_name: str) -> "datetime | None":
    """Where the schedule picks up after a (re)start: end of the latest run, so a redeploy or crash does not trigger a full run of every feed again.
    A run that a restart cut off is closed as failed first. None = the feed has never run."""
    ledger.fail_orphans(feed_name)
    ledger.resume_interrupted(feed_name)             # a run a restart cut off is queued again now
    text = ledger.last_finished(feed_name)
    if not text:
        return None
    t = datetime.fromisoformat(text)
    return t if t.tzinfo else t.replace(tzinfo=timezone.utc)


def _loop(feed_name: str, tick: float = 5.0) -> None:
    import signal
    signal.signal(signal.SIGTERM, lambda *_: sys.exit(0))      # a stop ends the running run as `interrupted` (see run_feed), and the next start resumes it
    s = load_settings()
    ledger = Ledger(s.ledger_path)
    feed, why = safe_build(feed_name, s)
    while feed is None:                       # not configured yet: say so, stay alive, look again later (no crash loop)
        print(f"[{feed_name}] not configured: {why}", flush=True)
        time.sleep(300)
        feed, why = safe_build(feed_name, s)
    last = initial_last(ledger, feed_name)
    default_schedule = feed.schedule
    while True:
        now = datetime.now(timezone.utc)
        spec = ledger.get_schedule(feed_name)                 # what the Settings tab chose; none = the default
        try:
            feed.schedule = parse_schedule(spec) if spec else default_schedule
        except ValueError:
            feed.schedule = default_schedule
        req = ledger.take_run_request(feed_name)            # a trigger asked through the control API (options already validated there)
        if req or due(feed, ledger, now, last):
            options = dict(req["options"]) if req else {}
            window = (now - timedelta(hours=options["hours"]), now) if options.get("hours") else (None, None)
            run_feed(feed, ledger, window, options, request_id=req["request_id"] if req else None)
            last = datetime.now(timezone.utc)
        time.sleep(tick)


def _serve() -> None:
    import uvicorn
    from .api.app import create_app
    s = load_settings()
    ledger = Ledger(s.ledger_path)
    sup = Supervisor(list(FEED_NAMES))
    stop = threading.Event()

    def watch():
        while not stop.is_set():
            sup.poll(); stop.wait(2.0)
    t = threading.Thread(target=watch, name="supervisor", daemon=True)
    t.start()
    try:
        uvicorn.run(create_app(s, ledger), host="0.0.0.0", port=8780)
    finally:
        stop.set(); sup.stop()


def main(argv: "list[str] | None" = None) -> int:
    p = argparse.ArgumentParser(prog="ingestion")
    sub = p.add_subparsers(dest="cmd", required=True)
    sub.add_parser("serve")
    for name in ("loop", "run-once", "backfill"):
        sp = sub.add_parser(name); sp.add_argument("--feed", required=True, choices=FEED_NAMES)
        if name == "backfill":
            sp.add_argument("--from", dest="start", required=True); sp.add_argument("--to", dest="end", required=True)
            sp.add_argument("--step-hours", type=int, default=24)
    a = p.parse_args(argv)
    if a.cmd == "serve":
        _serve(); return 0
    if a.cmd == "loop":
        _loop(a.feed); return 0
    s = load_settings(); ledger = Ledger(s.ledger_path); feed = build_feed(a.feed, s)
    if a.cmd == "run-once":
        r = run_feed(feed, ledger); print(r.status, r.error or ""); return 0 if r.status != "failed" else 1
    d = lambda x: datetime.fromisoformat(x).replace(tzinfo=timezone.utc)
    rs = backfill(feed, ledger, d(a.start), d(a.end), timedelta(hours=a.step_hours))
    print(f"{len(rs)} windows, {sum(1 for r in rs if r.status == 'failed')} failed"); return 0


if __name__ == "__main__":
    sys.exit(main())
