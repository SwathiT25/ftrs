"""Fetch-gap report (the lead's condition for the news open-web exception): nothing may be lost silently.

For a crawl run (or several) it answers, per URL:
  * did we fetch it, and after how many attempts (retries that recovered are counted);
  * if not, WHY, in one of a few classes, and what happens next;
  * which URLs the ORIGINAL crawler fetched and we did not (the gap), grouped by host;
  * which hosts to review for the allow-list (our gateway refused them, but the original fetched them);
  * which URLs to fetch again (retry queue).

Inputs
  --results   the crawler's own per-URL records: GDELT writes logs/gdelt_daily_scrape_<window>.jsonl (+ _retry.jsonl)
              in the news-work volume; files or directories, any number. A URL's final state is its best one
              across the window file and its retry file (DONE beats everything).
  --original  optional: one URL per line, what the original crawler fetched for the same windows. Produce it with a
              READ-ONLY query, never a write:  SELECT sourceurl FROM raw.scraped_articles WHERE <window>
              (default_transaction_read_only=on). Without it the report still covers our own failures.
  --deny      optional: the gateway's news deny list (egress/allowlists/news-deny.txt), to flag gap hosts that our
              own policy blocks.
  --access-log optional: Squid access log(s) for the same period: adds the gateway's refusal code per host.

Output (--out DIR): report.md (summary), gaps.csv (original fetched, we did not), failures.csv (every URL we did not
fetch), allowlist_review.txt (hosts to review, with counts and reason), retry_queue.txt (URLs worth fetching again).

usage: python fetch_gap_report.py --results /data/news-work --original live_urls.txt --deny ../allowlists/news-deny.txt
                                  --out report-2026-12-02
"""
from __future__ import annotations

import argparse
import csv
import json
import os
import re
import sys
from collections import Counter, defaultdict
from pathlib import Path
from urllib.parse import urlsplit

# class -> (plain meaning, what happens next, worth retrying)
CLASSES = {
    "policy":   ("our gateway rule refused it (ERR_FC_*)", "review the host; if allowed, it is fetched on retry", False),
    "gateway":  ("the gateway itself was busy or unreachable", "retried by the crawler; retry queue", True),
    "site":     ("the site failed: timeout, DNS, connect, TLS, HTTP error", "retried by the crawler; retry queue", True),
    "breaker":  ("the crawler stopped trying the domain after repeated failures", "retry queue (next window)", True),
    "content":  ("fetched but unusable: paywall, blank or thin page", "no retry; the original has the same limit", False),
    "other":    ("anything not recognised above", "inspect", True),
}
WINDOW = re.compile(r"(\d{4}-\d{2}-\d{2})_(\d{2})(\d{2})_to_(\d{2})(\d{2})")
ORDER = {"DONE": 5, "SKIPPED": 3, "PENDING": 2, "FAILED": 1, "DROPPED": 0}


def classify(rec: dict) -> str:
    status, err = rec.get("status"), str(rec.get("error") or "")
    if status == "DONE":
        return "done"
    if status in ("SKIPPED", "PENDING"):
        return "content"
    if status == "DROPPED" or "circuit breaker" in err:
        return "breaker"
    if rec.get("egress_denied") and str(rec.get("egress_denied")).startswith("ERR_FC_") or "ERR_FC_" in err:
        return "policy"
    if "site_unreachable_via_gateway" in err or "egress_denied: proxy 50" in err:
        return "site"   # Squid 502/503 without our deny header = the site, not a rule (fork f7aad01)
    if "ProxyError" in err or "ProxyConnectionError" in err:
        return "gateway"
    if re.search(r"Timeout|Connector|SSL|Certificate|Disconnect|HTTP error|DNS|Connection", err):
        return "site"
    return "other"


def reason(rec: dict) -> str:
    err = str(rec.get("error") or "")
    m = re.search(r"ERR_[A-Z_]+", err) or re.search(r"ERR_[A-Z_]+", str(rec.get("egress_denied") or ""))
    if m:
        return m.group(0)
    if rec.get("http_status"):
        return f"HTTP {rec['http_status']}"
    return err.split(":")[0][:60] or rec.get("status", "")


def host(url: str) -> str:
    try:
        return (urlsplit(url).hostname or "").lower()
    except ValueError:
        return ""


def iter_files(paths: list[str]):
    for p in paths:
        p = Path(p)
        if p.is_dir():
            yield from sorted(p.rglob("*.jsonl"))
        elif p.is_file():
            yield p


def load_results(paths: list[str]) -> dict[str, dict]:
    best: dict[str, dict] = {}
    for f in iter_files(paths):
        retry_file = f.stem.endswith("_retry")
        for line in f.open(encoding="utf-8", errors="replace"):
            try:
                rec = json.loads(line)
            except ValueError:
                continue
            url = rec.get("url")
            if not url:
                continue
            rec = {k: rec.get(k) for k in ("status", "error", "retryable", "http_status", "attempts", "egress_denied")}
            rec["attempts"] = int(rec.get("attempts") or 1)
            rec["in_retry_pass"] = retry_file
            m = WINDOW.search(f.stem)
            rec["window"] = m.groups() if m else None
            prev = best.get(url)
            if prev is None:
                best[url] = rec
                continue
            rec["attempts"] += prev["attempts"] if retry_file or prev["in_retry_pass"] else 0
            if ORDER.get(rec["status"], -1) >= ORDER.get(prev["status"], -1):
                rec["recovered_by_retry"] = rec["status"] == "DONE" and prev["status"] != "DONE"
                best[url] = rec
            else:
                prev["attempts"] = max(prev["attempts"], rec["attempts"])
    return best


def load_lines(path: str | None) -> set[str]:
    if not path:
        return set()
    return {l.strip() for l in open(path, encoding="utf-8", errors="replace") if l.strip() and not l.startswith("#")}


def deny_hosts(path: str | None) -> list[str]:
    return [h.lstrip(".").lower() for h in load_lines(path) if not h.startswith("#")]


def is_denied(h: str, deny: list[str]) -> bool:
    return any(h == d or h.endswith("." + d) for d in deny)


def gateway_codes(paths: list[str]) -> dict[str, Counter]:
    by_host: dict[str, Counter] = defaultdict(Counter)
    for p in paths or []:
        for line in open(p, encoding="utf-8", errors="replace"):
            m = re.search(r"(ERR_[A-Z_]+)", line)
            h = re.search(r"\s(?:CONNECT\s)?(?:https?://)?([a-z0-9.-]+\.[a-z]{2,})(?::\d+)?[/\s]", line, re.I)
            if m and h:
                by_host[h.group(1).lower()][m.group(1)] += 1
    return by_host


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="Fetch-gap report: what we did not fetch, why, and against the original")
    ap.add_argument("--results", nargs="+", required=True)
    ap.add_argument("--original")
    ap.add_argument("--deny")
    ap.add_argument("--access-log", nargs="*")
    ap.add_argument("--out", required=True)
    ap.add_argument("--top", type=int, default=25)
    a = ap.parse_args(argv)

    res = load_results(a.results)
    if not res:
        sys.exit("no per-URL records found in --results")
    original, deny, gw = load_lines(a.original), deny_hosts(a.deny), gateway_codes(a.access_log or [])
    out = Path(a.out); out.mkdir(parents=True, exist_ok=True)

    cls = {u: classify(r) for u, r in res.items()}
    done = {u for u, c in cls.items() if c == "done"}
    recovered = sum(1 for u in done if res[u].get("recovered_by_retry"))
    multi = sum(1 for u in done if res[u]["attempts"] > 1)
    counts = Counter(cls.values())

    with open(out / "failures.csv", "w", newline="", encoding="utf-8") as fh:
        w = csv.writer(fh); w.writerow(["url", "host", "class", "reason", "attempts", "retryable", "in_original"])
        for u, c in sorted(cls.items()):
            if c != "done":
                r = res[u]; w.writerow([u, host(u), c, reason(r), r["attempts"], r.get("retryable"), u in original])

    gap = sorted(original - done)
    gap_class = Counter()
    gap_hosts: dict[str, Counter] = defaultdict(Counter)
    with open(out / "gaps.csv", "w", newline="", encoding="utf-8") as fh:
        w = csv.writer(fh); w.writerow(["url", "host", "our_state", "class", "reason", "attempts", "host_in_deny_list", "gateway_codes"])
        for u in gap:
            h = host(u)
            if u in res:
                c, r = cls[u], res[u]; st, why, att = r["status"], reason(r), r["attempts"]
            else:
                c, st, why, att = "not_attempted", "", "URL not in our candidate set for these windows", 0
            if is_denied(h, deny):
                c = "policy" if c in ("not_attempted", "other") else c
            gap_class[c] += 1; gap_hosts[h][c] += 1
            w.writerow([u, h, st, c, why, att, is_denied(h, deny), " ".join(f"{k}:{v}" for k, v in gw.get(h, {}).items())])

    review = []
    for h, c in gap_hosts.items():
        if c["policy"] or is_denied(h, deny) or any(k.startswith("ERR_FC_") for k in gw.get(h, {})):
            review.append((sum(c.values()), h, "policy refusal (our rule) but the original fetched it"))
    review.sort(reverse=True)
    with open(out / "allowlist_review.txt", "w", encoding="utf-8") as fh:
        fh.write("# hosts to review for the allow-list: the original crawler fetched these, our gateway rule refused them.\n"
                 "# decide per host: allow (remove from news-deny / add a rule) -> fetched on the next retry, or keep blocked.\n")
        for n, h, why in review:
            fh.write(f"{h}\t{n} URL(s)\t{why}\n")

    retry = sorted(u for u, c in cls.items() if c != "done" and CLASSES.get(c, ("", "", False))[2])
    per_window = Counter(res[u]["window"] for u in retry if res[u].get("window"))
    with open(out / "retry_windows.txt", "w", encoding="utf-8") as fh:
        fh.write("# GDELT re-scrapes per window (it reads the window's pending URLs itself). One line per window with\n"
                 "# retryable failures; run inside the news lane (cwd /app/news/gdelt), after any allow-list change.\n")
        for (d, h1, m1, h2, m2), n in sorted(per_window.items()):
            fh.write(f"python -u gdelt_scraper/gdelt_daily_pipeline/scrape_daily_urls.py --date {d} --start-time {h1}:{m1} "
                     f"--end-time {h2}:{m2} --max-retries 2 --result-suffix _retry   # {n} URLs\n")
    (out / "retry_queue.txt").write_text("\n".join(retry) + ("\n" if retry else ""), encoding="utf-8")

    total = len(res)
    lines = [f"# Fetch-gap report", "",
             f"Per-URL records: **{total:,}** URLs from {sum(1 for _ in iter_files(a.results))} result file(s).", "",
             "## What happened to every URL", "", "| Outcome | URLs | Share | Meaning | Next step |", "|---|---:|---:|---|---|",
             f"| fetched | {len(done):,} | {len(done) / total:.1%} | stored | - |"]
    for c in ("site", "gateway", "breaker", "policy", "content", "other"):
        if counts[c]:
            m, nxt, _ = CLASSES[c]
            lines.append(f"| {c} | {counts[c]:,} | {counts[c] / total:.1%} | {m} | {nxt} |")
    lines += ["", f"Retries: **{multi:,}** fetched URLs needed more than one attempt; **{recovered:,}** were recovered by the "
              f"retry pass. Retry queue: **{len(retry):,}** URLs (`retry_queue.txt`) in **{len(per_window)}** window(s); the "
              f"commands to re-run them are in `retry_windows.txt`.", ""]
    if original:
        both = len(original & done)
        lines += ["## Against the original crawler", "",
                  f"Original fetched **{len(original):,}** URLs; we fetched **{both:,}** of them ({both / len(original):.1%}). "
                  f"We also fetched **{len(done - original):,}** the original did not.", "",
                  f"Gap (original fetched, we did not): **{len(gap):,}** URLs (`gaps.csv`).", "",
                  "| Why we missed it | URLs |", "|---|---:|"]
        for c, n in gap_class.most_common():
            lines.append(f"| {c} | {n:,} |")
        lines += ["", f"Top hosts in the gap:", "", "| Host | URLs | Why |", "|---|---:|---|"]
        for h, c in sorted(gap_hosts.items(), key=lambda kv: -sum(kv[1].values()))[: a.top]:
            lines.append(f"| {h} | {sum(c.values()):,} | {', '.join(f'{k} {v}' for k, v in c.most_common())} |")
        lines += ["", f"Hosts to review for the allow-list: **{len(review)}** (`allowlist_review.txt`)."]
    else:
        lines += ["_No --original list given: the comparison with the original crawler is not in this report._"]
    lines += ["", "## Top failure reasons (all URLs we did not fetch)", "", "| Reason | URLs |", "|---|---:|"]
    for why, n in Counter(reason(res[u]) for u, c in cls.items() if c != "done").most_common(a.top):
        lines.append(f"| {why} | {n:,} |")
    (out / "report.md").write_text("\n".join(lines) + "\n", encoding="utf-8")
    print("\n".join(lines[:20]))
    print(f"... written to {out}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
