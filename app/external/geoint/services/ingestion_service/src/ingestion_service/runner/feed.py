"""A feed is a named, scheduled, staged pipeline. The runner records every run and stage in the ledger.

Stages run in order. A stage marked `required=False` may fail without stopping the run (the run ends `partial` and the ledger
says which stage failed); a required stage that fails ends the run `failed`. This is how `osm_sync` can still run its monitor
stages on the diff when the tile rebuild fails.
"""
from __future__ import annotations

import time
import traceback
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from typing import Any, Callable, Optional, Protocol

from .ledger import Ledger
from .schedule import Schedule


class RunStopped(Exception):
    """Raised by `ctx.check()` inside a long stage: the run was cancelled or hit its time limit. Ends the run as cancelled / failed(time limit)."""


@dataclass
class RunContext:
    feed: str
    run_id: int
    window: "tuple[Optional[datetime], Optional[datetime]]"
    ledger: Ledger
    state: dict[str, Any] = field(default_factory=dict)      # values handed from one stage to the next
    rows_in: int = 0
    rows_out: int = 0
    options: dict[str, Any] = field(default_factory=dict)   # per-run switches, e.g. {'quiet': True} for a back-fill
    idle: bool = False                                       # nothing to do this time (no areas watched, ...): ends as `idle`, which never counts as a success
    deadline: Optional[float] = None                         # time.monotonic() value after which the run must stop (the feed's time limit)

    def cancelled(self) -> bool:
        """True when someone asked this run to stop. Long stages call this between items and return early."""
        return self.ledger.is_cancel_requested(self.run_id)

    def out_of_time(self) -> bool:
        return self.deadline is not None and time.monotonic() > self.deadline

    def progress(self, text: Optional[str] = None, pct: Optional[float] = None) -> None:
        """Say what the run is doing and how far along it is (`pct` is the whole run's 0-100, which never goes backwards)."""
        self.ledger.set_progress(self.run_id, f"{datetime.now(timezone.utc).strftime('%H:%M:%S')} UTC · {text}" if text is not None else None, pct)

    def should_stop(self) -> bool:
        return self.cancelled() or self.out_of_time()

    def check(self) -> None:
        """Call between items of a long stage: stops the run cleanly when it was cancelled or is out of time."""
        if self.should_stop():
            raise RunStopped("cancelled" if self.cancelled() else "time limit")

    @property
    def dry_run(self) -> bool:
        return bool(self.options.get("dry_run"))


@dataclass
class Stage:
    name: str
    fn: Callable[[RunContext], None]
    required: bool = True


class Feed(Protocol):
    name: str
    schedule: Schedule

    def stages(self) -> list[Stage]: ...


@dataclass
class RunResult:
    run_id: int
    status: str                       # ok | partial | failed
    rows_in: int
    rows_out: int
    stages: list[dict[str, Any]]
    error: Optional[str] = None


def run_feed(feed: Feed, ledger: Ledger, window: "tuple[Optional[datetime], Optional[datetime]]" = (None, None),
             options: "Optional[dict[str, Any]]" = None, request_id: Optional[int] = None) -> RunResult:
    iso = lambda d: d.isoformat() if d else None
    run_id = ledger.start_run(feed.name, (iso(window[0]), iso(window[1])))
    if request_id is not None:
        ledger.link_request(request_id, run_id)
    limit = getattr(feed, "time_limit_s", None)
    ctx = RunContext(feed.name, run_id, window, ledger, options=dict(options or {}), deadline=(time.monotonic() + limit) if limit else None)
    log: list[dict[str, Any]] = []
    failed_required: Optional[str] = None
    stopped: Optional[str] = None                 # "cancelled" | "time limit"
    any_failed = False
    for st in feed.stages():
        t0 = time.monotonic()
        entry: dict[str, Any] = {"stage": st.name, "required": st.required}
        if stopped is None and failed_required is None and ctx.should_stop():
            stopped = "cancelled" if ctx.cancelled() else "time limit"
        if failed_required is not None or stopped is not None:
            entry.update(status="skipped", seconds=0.0)
            log.append(entry)
            continue
        ledger.set_progress(run_id, stage=st.name, pct=getattr(feed, "stage_start", {}).get(st.name))
        try:
            st.fn(ctx)
            entry.update(status="ok")
        except RunStopped as exc:
            stopped = str(exc)
            entry.update(status="stopped")
        except (SystemExit, KeyboardInterrupt):
            # the container is being stopped (SIGTERM): close this run honestly so a restart resumes it, then let the process end
            entry.update(status="stopped", seconds=round(time.monotonic() - t0, 3)); log.append(entry)
            ledger.finish_run(run_id, "interrupted", ctx.rows_in, ctx.rows_out, "interrupted by a restart", log)
            raise
        except Exception as exc:  # noqa: BLE001 - one stage never crashes the runner
            any_failed = True
            entry.update(status="failed", error=f"{type(exc).__name__}: {exc}", trace=traceback.format_exc(limit=3))
            if st.required:
                failed_required = st.name
        entry["seconds"] = round(time.monotonic() - t0, 3)
        log.append(entry)
    if stopped == "cancelled":
        status, error = "cancelled", "stopped on request"
    elif stopped == "time limit":
        status, error = "failed", f"stopped: time limit of {int(limit)} s reached"
    elif failed_required is not None:
        status, error = "failed", f"required stage '{failed_required}' failed"
    elif any_failed:
        status, error = "partial", "an optional stage failed"
    else:
        status, error = ("idle", "nothing to do") if ctx.idle else ("ok", None)
    ledger.finish_run(run_id, status, ctx.rows_in, ctx.rows_out, error, log)
    return RunResult(run_id, status, ctx.rows_in, ctx.rows_out, log, error)


def backfill(feed: Feed, ledger: Ledger, start: datetime, end: datetime, step: timedelta) -> list[RunResult]:
    """Run the SAME code path for each [t, t+step) window between start and end (idempotent keys make repeats safe)."""
    out, t = [], start
    while t < end:
        out.append(run_feed(feed, ledger, (t, min(end, t + step))))
        t += step
    return out


def due(feed: Feed, ledger: Ledger, now: datetime, last_run_at: Optional[datetime]) -> bool:
    if ledger.is_paused(feed.name):
        return False
    if ledger.take_run_now(feed.name):
        return True
    if getattr(feed.schedule, "manual", False):          # a manual feed starts only when triggered
        return False
    if last_run_at is None:
        return True
    if feed.schedule.next_after(last_run_at) <= now:
        return True
    return retry_due(feed, ledger, now)


RETRY_FIRST_S = 15 * 60
RETRY_CAP_S = 6 * 3600


def retry_due(feed: Feed, ledger: Ledger, now: datetime) -> bool:
    """A scheduled feed whose last runs failed tries again after 15 min, 30 min, 1 h ... up to 6 h, until one works (it does not wait for tomorrow's schedule)."""
    n, when = ledger.failure_streak(feed.name)
    if n == 0 or not when:
        return False
    t = datetime.fromisoformat(when)
    t = t if t.tzinfo else t.replace(tzinfo=timezone.utc)
    return now >= t + timedelta(seconds=min(RETRY_CAP_S, RETRY_FIRST_S * (2 ** (n - 1))))
