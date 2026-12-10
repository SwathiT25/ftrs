"""Run scope for scrapers that have no *PipelineRunLogger class (Reddit, WhatsApp, LinkedIn,
Pinterest, Twitter).

    from central_logging.run_scope import central_run, report_run

    @central_run("reddit", "reddit_keyword_scraper", target_type="KEYWORD")
    def run(output_folder, logger=None): ...

Inside the function (or in the existing "record run" helper) feed the counters you already have:

    report_run(status="success", targets_loaded=n_kw, targets_processed=n_kw,
               items_processed=found, items_saved=inserted, duplicates=dups, errors=0, message="...")

The decorator opens the run (RUNNING row), mirrors stdlib logging into the monthly file + DB,
and always closes it - FAILED if the function raises (exception is re-raised unchanged).
Fail-open: if central logging itself breaks, the scraper runs exactly as before.
"""
from __future__ import annotations
import functools, logging
from contextvars import ContextVar
from typing import Callable, Optional

try:
    from central_logging.scraper_run_logger import ScraperRunLogger
except ImportError:  # pragma: no cover
    from scraper_run_logger import ScraperRunLogger  # type: ignore

_CURRENT: ContextVar[Optional[ScraperRunLogger]] = ContextVar("central_current_run", default=None)
_STATUS: ContextVar[dict] = ContextVar("central_run_status", default={})
_MAP = {"success": "SUCCESS", "completed": "SUCCESS", "partial_success": "PARTIAL", "partial": "PARTIAL",
        "failed": "FAILED", "failure": "FAILED", "error": "FAILED", "skipped": "SKIPPED", "running": None}


def current_run() -> Optional[ScraperRunLogger]:
    return _CURRENT.get()


def report_run(*, status: Optional[str] = None, message: Optional[str] = None, **counters) -> None:
    """Set absolute counters / final status on the active central run. Safe to call anywhere."""
    try:
        run = _CURRENT.get()
        if run is None:
            return
        run.set_counters(**{k: v for k, v in counters.items() if k in (
            "targets_loaded", "targets_processed", "items_processed", "items_saved", "duplicates", "errors")})
        if status:
            _STATUS.get()["status"] = _MAP.get(str(status).lower(), str(status).upper())
        if message:
            _STATUS.get()["message"] = str(message)
    except Exception:
        pass


def central_run(platform: str, scraper_name: Optional[str] = None, *, target_type: Optional[str] = None):
    def deco(fn: Callable):
        @functools.wraps(fn)
        def wrapper(*a, **k):
            try:
                run = ScraperRunLogger(platform, scraper_name or fn.__name__, target_type=target_type)
                handler = run.logging_handler()
                logging.getLogger().addHandler(handler)
                extra_attached = run.attach_to_nonpropagating(handler)
                status_state = {}
                run_token = _CURRENT.set(run)
                status_token = _STATUS.set(status_state)
                active_token = run.activate_context(run)
            except Exception:
                return fn(*a, **k)               # fail-open
            try:
                result = fn(*a, **k)
            except BaseException as exc:         # incl. SystemExit/KeyboardInterrupt
                try:
                    clean_exit = isinstance(exc, SystemExit) and exc.code in (None, 0)
                    if clean_exit:
                        run.finish_run(status=status_state.get("status"), message=status_state.get("message"))
                    else:
                        import traceback as _tb
                        run.log("ERROR", "Unhandled exception\n" + "".join(
                            _tb.format_exception(type(exc), exc, exc.__traceback__)).rstrip(), logger_name="uncaught")
                        run.finish_run(status="FAILED", error=f"{type(exc).__name__}: {exc}")
                except Exception:
                    pass
                raise
            else:
                try:
                    st = status_state.get("status")
                    if not st and isinstance(result, int) and not isinstance(result, bool) and result != 0:
                        st = "FAILED"            # CLI-style main() returning a non-zero exit code
                    if not st:
                        st = "PARTIAL" if run.errors and run.items_saved else ("FAILED" if run.errors and not run.items_saved and not run.targets_processed else None)
                    run.finish_run(status=st, message=status_state.get("message"))
                except Exception:
                    pass
                return result
            finally:
                try:
                    logging.getLogger().removeHandler(handler)
                    for _lg in extra_attached:
                        _lg.removeHandler(handler)
                except Exception:
                    pass
                run.reset_context(active_token)
                _STATUS.reset(status_token)
                _CURRENT.reset(run_token)
        return wrapper
    return deco
