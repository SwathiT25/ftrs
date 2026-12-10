"""BaiduVideo: central_bridge('baidu-video') on the real BaiduVideoPipelineRunLogger."""
import sys
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from _groupd_common import *
sys.path.insert(0, str(SM_ROOT / "BaiduVideo"))     # `utils.common` / `utils.db` of the scraper

P = SM_ROOT / "BaiduVideo" / "utils" / "BaiduVideoPipelineRunLogger.py"
check('source has @central_bridge("baidu-video")', source_has(P, '@central_bridge("baidu-video")'))
from utils.BaiduVideoPipelineRunLogger import BaiduVideoPipelineRunLogger as L

calls = dict(
    start=lambda l: l.start(),
    warn=lambda l: l.warning("video soft warning"),
    ok=lambda l: (l.set_items_loaded(5), l.increment_items_processed(5), l.increment_rows_collected(40),
                  l.increment_rows_inserted(7), l.increment_duplicates(3)),
    finish_ok=lambda l: l.finish_success(),
    err=lambda l: l.log_error(RuntimeError("video hard error"), "video hard error"),
    exc=lambda l: l.log_run_error("video run-level error"),
    finish_fail=lambda l: l.finish_failed(),
    loaded=5, saved=7, warn_text="video soft warning")
drive_real_legacy(L, "baidu-video", "BaiduVideo", calls, "baidu-video", owns_row=False)
# counters detail
conn = db()
a = L(); a.start(); calls["ok"](a); a.finish_partial_success()
r = run_row(conn, a.__dict__["_central"].run_id)
check(f"baidu-video partial: targets {r[1]}/{r[2]}, items {r[3]}, saved {r[4]}, dup {r[5]}",
      r[0] == "PARTIAL" and (r[1], r[2], r[3], r[4], r[5]) == (5, 5, 40, 7, 3), str(r))
cleanup(conn, [str(a.__dict__["_central"].run_id)])
finish()
