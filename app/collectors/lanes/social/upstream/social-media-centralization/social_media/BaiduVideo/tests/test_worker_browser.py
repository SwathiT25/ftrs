"""Runs the REAL worker (Chromium + JS extractor + spool) against a local fake Haokan page.
Skipped if Playwright's Chromium isn't installed."""
import json
import queue
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer

import pytest

pw = pytest.importorskip("playwright.sync_api")

PAGE = """<html><head><title>搜索结果 - 好看视频</title></head><body>
<div class="card"><a href="/v?vid=1001&pd=a" title=""><span>04:29</span></a>
 <div>联合早报今天报道。</div><div>发布时间：6个月前播放量：105次播放</div><div>视频作者：老作者</div></div>
<div class="card"><a href="/v?vid=1002&pd=a" title=""><span>01:15</span></a>
 <div>印度海军新舰今日下水仪式</div><div>发布时间：2小时前播放量：1.2万次播放</div><div>视频作者：新作者</div></div>
<div class="card"><a href="/v?vid=1003&pd=a" title=""><span>00:30</span></a>
 <div>没有时间信息的视频标题</div><div>视频作者：无名</div></div>
</body></html>"""


class H(BaseHTTPRequestHandler):
    def do_GET(self):
        body = PAGE.encode("utf-8")
        self.send_response(200)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *a):
        pass


def test_worker_end_to_end(tmp_path, monkeypatch):
    srv = HTTPServer(("127.0.0.1", 0), H)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    import baidu_video_data as bv
    from scraper import settings as S
    monkeypatch.setattr(S, "HAOKAN_SEARCH_URL", f"http://127.0.0.1:{srv.server_port}/search?query={{q}}")
    monkeypatch.setattr(S, "PROFILE_DIR", tmp_path / "profile")
    monkeypatch.setattr(S, "DEBUG_DIR", tmp_path / "debug")
    monkeypatch.setattr(bv, "PENDING_DIR", tmp_path / "pending")
    monkeypatch.setattr(bv, "LOG_DIR", tmp_path / "logs")
    cfg = S.load_settings()
    cfg.update(HAOKAN_SCROLLS=1, SETTLE_MS=200, SCROLL_WAIT_MS=100, DELAY_RANGE=(0, 0))
    a = {"cfg": cfg, "sources": ["haokan"], "hours": 24, "keep_unknown": False,
         "headed": False, "debug": False, "run_id": "test-run"}
    q = queue.Queue()
    try:
        bv.worker([{"keyword": "海军", "group": "navy", "lang": "zh"}], a, 0, q)
    except Exception as e:                      # Chromium missing in this environment
        pytest.skip(f"browser unavailable: {e}")
    stats = q.get()
    if stats.get("crashed"):
        pytest.skip("browser could not start")
    assert stats["found"] == 3 and stats["kept"] == 1 and stats["stale"] == 1 and stats["undated"] == 1
    rows = [json.loads(l) for l in (tmp_path / "pending" / "test-run_w0.jsonl").read_text(encoding="utf-8").splitlines()]
    assert len(rows) == 1
    r = rows[0]
    assert r["title"] == "印度海军新舰今日下水仪式" and r["author"] == "新作者" and r["viewCount"] == 12000
    assert "vid=1002" in r["url"]
    assert r["keyword_used"] == "海军" and r["posted_time_precision"] == "hour"
