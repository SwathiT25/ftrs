"""Mirror a platform's existing *PipelineRunLogger into the central logger.

Usage - ONE line above the legacy class, nothing else changes:

    from central_logging.legacy_bridge import central_bridge

    @central_bridge("facebook")
    class FacebookPipelineRunLogger: ...

The legacy class keeps doing exactly what it does today (its own run table, its
return values, its exceptions). The bridge runs AFTER each legacy call, inside
try/except, so it can never alter or break scraper behaviour.

Counter mapping (legacy names -> central columns):
  items_loaded / items_enabled_total        -> targets_loaded     (keywords, channels, profiles ...)
  items_processed                           -> targets_processed  (targets actually completed)
  rows_collected                            -> items_processed    (posts/videos/messages seen)
  rows_inserted / posts_new                 -> items_saved        (new rows written to the DB)
  duplicates                                -> duplicates
  log_error / log_run_error / exception     -> errors (+ ERROR log line)
  finish_success / partial_success / failed / skipped -> SUCCESS / PARTIAL / FAILED / SKIPPED
"""
from __future__ import annotations

import atexit, functools, logging, sys
from typing import Any, Callable

try:
    from central_logging.scraper_run_logger import ScraperRunLogger
except ImportError:                       # package imported as top-level in some scrapers
    from scraper_run_logger import ScraperRunLogger   # type: ignore


def _n(args: tuple, kwargs: dict, default: int = 1) -> int:
    for v in list(args[:1]) + [kwargs.get("count"), kwargs.get("n"), kwargs.get("value")]:
        if isinstance(v, (int, float)) and not isinstance(v, bool):
            return int(v)
    return default


def central_bridge(platform: str, *, owns_run_row: bool = False,
                   attach_stdlib_logging: bool = True, scraper_name: str | None = None):
    """owns_run_row=True: legacy logger writes the shared scraper_runs row itself (Baidu Tieba)."""

    def deco(cls):
        def central(self) -> ScraperRunLogger | None:
            c = self.__dict__.get("_central")
            if c is not None:
                return c
            try:
                name = (scraper_name or getattr(self, "pipeline_name", None)
                        or getattr(self, "PIPELINE_NAME", None) or cls.__name__)
                c = ScraperRunLogger(
                    platform, str(name), run_id=str(getattr(self, "run_id", "") or "") or None,
                    target_type=(getattr(self, "item_type", None) or getattr(self, "TARGET_TYPE", None)),
                    adopt_existing=owns_run_row)
                self.__dict__["_central"] = c
                self.__dict__["_central_context_token"] = c.activate_context(c)
                if attach_stdlib_logging:
                    h = c.logging_handler()
                    # Several legacy loggers set propagate=False. Attach to the scraper's
                    # own logger when available so its messages still reach the monthly
                    # central file; fall back to root for classes without a logger field.
                    owner = getattr(self, "logger", None)
                    if not isinstance(owner, logging.Logger):
                        owner = logging.getLogger()
                    owner.addHandler(h)
                    self.__dict__["_central_extra"] = c.attach_to_nonpropagating(h)
                    self.__dict__["_central_handler"] = h
                    self.__dict__["_central_handler_owner"] = owner
                atexit.register(_on_exit, self)
                return c
            except Exception:
                return None

        def _detach(self):
            for _lg in self.__dict__.pop("_central_extra", []) or []:
                try:
                    _lg.removeHandler(self.__dict__.get("_central_handler"))
                except Exception:
                    pass
            h = self.__dict__.pop("_central_handler", None)
            owner = self.__dict__.pop("_central_handler_owner", None) or logging.getLogger()
            if h is not None:
                try:
                    owner.removeHandler(h)
                except Exception:
                    pass
            token = self.__dict__.pop("_central_context_token", None)
            c = self.__dict__.get("_central")
            if token is not None and c is not None:
                c.reset_context(token)

        def _on_exit(self):
            c = self.__dict__.get("_central")
            if c is not None and not c._finished:
                exc = sys.exc_info()[1]
                c.finish_run(status="FAILED", error="Process exited before the run was finished"
                             + (f" ({exc!r})" if exc else ""))
            _detach(self)

        def wrap(name: str, after: Callable[[Any, ScraperRunLogger, tuple, dict, Any], None],
                 create: bool = False):
            orig = getattr(cls, name, None)
            if orig is None:
                return

            @functools.wraps(orig)
            def w(self, *a, **k):
                result = orig(self, *a, **k)             # legacy behaviour FIRST, untouched
                try:
                    c = central(self) if (create or "_central" in self.__dict__) else self.__dict__.get("_central")
                    if c is None and not create:
                        c = central(self)               # method used without start(): create lazily
                    if c is not None:
                        after(self, c, a, k, result)
                except Exception:
                    pass
                return result
            setattr(cls, name, w)

        S = lambda attr: (lambda self, c, a, k, r: setattr(c, attr, max(0, _n(a, k, 0))))
        I = lambda attr: (lambda self, c, a, k, r: setattr(c, attr, getattr(c, attr) + max(0, _n(a, k, 1))))
        skip_counters = owns_run_row

        def cnt(fn):
            return (lambda self, c, a, k, r: None) if skip_counters else fn

        wrap("start", lambda self, c, a, k, r: None, create=True)
        for nm in ("set_items_loaded", "set_items_enabled_total", "set_targets_loaded"):
            wrap(nm, cnt(S("targets_loaded")))
        wrap("increment_items_loaded", cnt(I("targets_loaded")))
        for nm in ("set_items_processed", "set_targets_processed"):
            wrap(nm, cnt(S("targets_processed")))
        wrap("increment_items_processed", cnt(I("targets_processed")))
        for nm in ("set_rows_collected",):
            wrap(nm, cnt(S("items_processed")))
        wrap("increment_rows_collected", cnt(I("items_processed")))
        wrap("increment_rows_inserted", cnt(I("items_saved")))
        wrap("increment_posts_new", cnt(I("items_saved")))
        wrap("set_items_saved", cnt(S("items_saved")))
        wrap("increment_duplicates", cnt(I("duplicates")))
        wrap("set_duplicates", cnt(S("duplicates")))

        def _err(self, c, a, k, r):
            msg = (k.get("friendly_message") or (a[1] if len(a) > 1 else None)
                   or (a[0] if a else None) or "error")
            if not owns_run_row:
                c.errors += 1
            c.log("ERROR", str(msg), dedupe=True)
        for nm in ("log_error", "log_run_error", "exception", "error"):
            wrap(nm, _err)
        wrap("warning", lambda self, c, a, k, r: c.log("WARNING", str(a[0] if a else k.get("message", "")), dedupe=True))
        wrap("info", lambda self, c, a, k, r: c.log("INFO", str(a[0] if a else k.get("message", "")), dedupe=True))
        def fin(status):
            def after(self, c, a, k, r):
                msg = a[0] if a else k.get("message")
                if not c.items_processed:                 # platforms without rows_collected
                    c.items_processed = c.items_saved + c.duplicates
                c.finish_run(status=status, message=msg)
                _detach(self)
            return after
        wrap("finish_success", fin("SUCCESS"))
        wrap("finish_partial_success", fin("PARTIAL"))
        wrap("finish_failed", fin("FAILED"))
        wrap("finish_skipped", fin("SKIPPED"))
        cls._central_bridge_platform = platform
        return cls
    return deco
