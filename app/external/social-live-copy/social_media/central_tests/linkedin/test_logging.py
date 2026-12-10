import os, sys, logging
sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
from _b_helpers import *

# avoid the legacy logger creating linkedIn/logs/... in the source tree: pre-register a handler
for n in ("linkedin_keyword_monitor",):
    logging.getLogger(n).addHandler(logging.NullHandler())
mod = load_module(f"{SM}/linkedIn/utils/PipelineRunLogger.py", "li_logger_mod")
cls = mod.PipelineRunLogger
check(getattr(cls, "_central_bridge_platform", None) == "linkedin", "linkedin: class decorated with central_bridge('linkedin')")
def factory(name, item_type):   # _cleanup_logger() removes handlers on finish -> re-arm each time
    logging.getLogger(name).addHandler(logging.NullHandler())
    return cls(name, item_type)


ids = drive_legacy(factory, "linkedin_keyword_monitor", "POST", "linkedin", "linkedIn",
                   lambda L: L.exception(RuntimeError("boom"), "boom friendly"))
cleanup(ids)
finish()
