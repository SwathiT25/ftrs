"""BaiduTieba: central_bridge('baidu-tieba', owns_run_row=True) on the real BaiduTiebaPipelineRunLogger."""
import sys
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from _groupd_common import *

P = SM_ROOT / "BaiduTieba" / "utils" / "BaiduTiebaPipelineRunLogger.py"
check("source has @central_bridge(\"baidu-tieba\", owns_run_row=True)",
      source_has(P, '@central_bridge("baidu-tieba", owns_run_row=True)'))
L = load_class(P, "BaiduTiebaPipelineRunLogger", "_tieba_run_log_test")   # same import style as _start_run_logger
check("central_logging found from utils/ (real decorator active, not the no-op fallback)",
      getattr(L, "_central_bridge_platform", None) == "baidu-tieba")
check("start/log_error/finish_success are bridged", all(hasattr(getattr(L, n), "__wrapped__") for n in
      ("start", "log_error", "finish_success", "finish_failed")))

calls = dict(
    start=lambda l: l.start(),
    warn=lambda l: l.warning("tieba soft warning") if hasattr(l, "warning") else __import__("logging").getLogger().warning("tieba soft warning"),
    ok=lambda l: (l.set_targets_loaded(4), l.set_items_saved(2)),
    finish_ok=lambda l: l.finish_success(),
    err=lambda l: l.log_error("tieba hard error", "boom"),
    exc=lambda l: l.log_run_error("tieba run-level error"),
    finish_fail=lambda l: l.finish_failed(),
    loaded=4, saved=2, warn_text="tieba soft warning")
drive_real_legacy(L, "baidu-tieba", "BaiduTieba", calls, "baidu-tieba", owns_row=True)
finish()
