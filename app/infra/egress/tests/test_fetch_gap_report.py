import csv, json, sys
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "tools"))
import fetch_gap_report as f


def rec(url, status, error=None, attempts=1, **kw):
    return json.dumps({"url": url, "status": status, "error": error, "attempts": attempts, "retryable": True, **kw})


def test_report_classifies_merges_retries_and_compares(tmp_path):
    w = tmp_path / "res"; w.mkdir()
    (w / "gdelt_daily_scrape_2026-12-01_0800_to_0900.jsonl").write_text("\n".join([
        rec("https://a.com/1", "DONE"),
        rec("https://b.com/1", "FAILED", "TimeoutError: Connection timeout to host", 2),
        rec("https://c.com/1", "FAILED", "egress_denied: ERR_FC_DENY_HOST", egress_denied="ERR_FC_DENY_HOST"),
        rec("https://d.com/1", "FAILED", "ClientHttpProxyError: 503, message='Service Unavailable'"),
        rec("https://e.com/1", "SKIPPED", "paywall detected"),
        rec("https://f.com/1", "FAILED", "site_unreachable_via_gateway: ERR_DNS_FAIL")]) + "\n")
    (w / "gdelt_daily_scrape_2026-12-01_0800_to_0900_retry.jsonl").write_text(rec("https://b.com/1", "DONE") + "\n")
    orig = tmp_path / "orig.txt"; orig.write_text("https://a.com/1\nhttps://c.com/1\nhttps://f.com/1\nhttps://z.com/1\n")
    deny = tmp_path / "deny.txt"; deny.write_text("c.com\n")
    out = tmp_path / "out"
    assert f.main(["--results", str(w), "--original", str(orig), "--deny", str(deny), "--out", str(out)]) == 0
    gaps = {r["url"]: r for r in csv.DictReader(open(out / "gaps.csv", encoding="utf-8"))}
    assert set(gaps) == {"https://c.com/1", "https://f.com/1", "https://z.com/1"}
    assert gaps["https://c.com/1"]["class"] == "policy" and gaps["https://f.com/1"]["class"] == "site"
    assert gaps["https://z.com/1"]["class"] == "not_attempted"
    assert "c.com" in (out / "allowlist_review.txt").read_text()
    retry = (out / "retry_queue.txt").read_text().split()
    assert "https://d.com/1" in retry and "https://f.com/1" in retry
    assert "https://c.com/1" not in retry and "https://e.com/1" not in retry and "https://b.com/1" not in retry
    report = (out / "report.md").read_text(encoding="utf-8")
    assert "**1** were recovered by the retry pass" in report
    assert "--start-time 08:00 --end-time 09:00" in (out / "retry_windows.txt").read_text()
