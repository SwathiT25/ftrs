"""RocketChat: pipeline_logger uses central_bridge('rocket-chat', owns_run_row=True): central key must equal the legacy scraper_runs platform."""
import sys
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from _groupd_common import *
sys.path.insert(0, str(SM_ROOT / "RocketChat"))
P = SM_ROOT / "RocketChat" / "utils" / "pipeline_logger.py"
check('source has @central_bridge("rocket-chat", owns_run_row=True)', source_has(P, '@central_bridge("rocket-chat", owns_run_row=True)'))
check("central platform key 'rocket-chat' maps to the RocketChat folder", __import__("central_logging.scraper_run_logger", fromlist=["x"]).PLATFORM_DIRS["rocket-chat"] == "RocketChat")
from utils.pipeline_logger import RocketChatPipelineRunLogger as L
check("legacy rows keep platform 'rocket-chat' (backend/view filter accepts both)", L.PLATFORM == "rocket-chat")
calls = dict(
    start=lambda l: l.start(),
    warn=lambda l: __import__("logging").getLogger("rocketchat").warning("rc soft warning"),
    ok=lambda l: (l.set_targets_loaded(3), l.set_items_processed(9), l.set_items_saved(4)),
    finish_ok=lambda l: l.finish_success(),
    err=lambda l: l.log_error("rc hard error", "boom"),
    exc=lambda l: l.log_run_error("rc run-level error"),
    finish_fail=lambda l: l.finish_failed("boom"),
    loaded=3, saved=4, warn_text="rc soft warning")
drive_real_legacy(L, "rocket-chat", "RocketChat", calls, "rocketchat", owns_row=True)
finish()
