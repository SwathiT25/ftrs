import os, sys
sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
from _b_helpers import *

mod = load_module(f"{SM}/facebook/utils/FacebookPipelineRunLogger.py", "fb_logger_mod")
cls = mod.FacebookPipelineRunLogger
check(getattr(cls, "_central_bridge_platform", None) == "facebook", "facebook: class decorated with central_bridge('facebook')")
ids = drive_legacy(cls, "facebook_keyword_scraper", "KEYWORD", "facebook", "facebook",
                   lambda L: L.log_error(RuntimeError("boom"), "boom friendly"),
                   stdlib_logger="FacebookScraper")
cleanup(ids)
finish()
