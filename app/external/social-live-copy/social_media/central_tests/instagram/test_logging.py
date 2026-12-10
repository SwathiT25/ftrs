import os, sys
sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
from _b_helpers import *

mod = load_module(f"{SM}/instagram/utils/InstagramPipelineRunLogger.py", "ig_logger_mod")
cls = mod.InstagramPipelineRunLogger
check(getattr(cls, "_central_bridge_platform", None) == "instagram", "instagram: class decorated with central_bridge('instagram')")
ids = drive_legacy(cls, "instagram_hashtag_scraper", "HASHTAG", "instagram", "instagram",
                   lambda L: L.log_error(RuntimeError("boom"), "boom friendly"),
                   stdlib_logger="InstagramAudit")
cleanup(ids)
finish()
