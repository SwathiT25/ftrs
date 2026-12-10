"""Egress refusal report: what the gateway refused, why, and what happens to it.

Reads Squid's access log (the `fortress` logformat in squid.conf) and prints, per lane:
  * refusals by reason (ERR_FC_* = our rule, ERR_TOO_BIG = size cap, ERR_DNS_FAIL/ERR_CONNECT_FAIL/... = the site)
  * the class of each reason and its follow-up:
        capacity -> the crawler retries it in the same run (no action)
        policy   -> NOT retried automatically; the URL stays pending in the crawler, review the host and either
                    unblock it (it is then scraped by the next run) or confirm the block
        config   -> a lane used the wrong gateway port: a bug, fix the lane
        site     -> the site failed (DNS, connect, timeout); the crawler's own retry handles it
  * the hosts behind each reason (top N), so a policy refusal can be reviewed host by host

For HTTPS the gateway sees only host:port, never the path; the URL-level record is the crawler's own results log
(GDELT: logs/gdelt_daily_scrape_<label>.jsonl, error "egress_denied: ERR_FC_*").

usage: python denial_report.py access.log [--lane news] [--since 2026-12-01T00:00] [--top 20] [--json]
  docker exec fortress-egress-squid-1 cat /var/log/squid/news-access.log | python denial_report.py - --lane news
"""
from __future__ import annotations

import argparse
import json
import re
import sys
from collections import Counter, defaultdict

LANES = {"172.30.0.11": "social", "172.30.0.12": "news", "172.30.0.15": "news", "172.30.0.16": "news",
         "172.30.0.13": "adsb", "172.30.0.14": "imagery"}
REASONS = {   # code -> (class, plain meaning)
    "ERR_FC_MAXCONN": ("capacity", "too many open connections from the lane"),
    "ERR_FC_BLOCKLIST": ("policy", "host on the news blocklist"),
    "ERR_FC_PRIVATE": ("policy", "internal / link-local address"),
    "ERR_FC_IPLITERAL": ("policy", "bare IP address instead of a host name"),
    "ERR_FC_BADPORT": ("policy", "port other than 80/443"),
    "ERR_FC_NOTALLOWED": ("policy", "host not on the lane's allowlist"),
    "ERR_FC_WRONGPORT": ("config", "lane used a gateway port that is not its own"),
    "ERR_TOO_BIG": ("policy", "response above the size cap"),
    "ERR_DNS_FAIL": ("site", "name does not resolve"),
    "ERR_CONNECT_FAIL": ("site", "site refused or unreachable"),
    "ERR_READ_TIMEOUT": ("site", "site too slow"),
    "ERR_LIFETIME_EXP": ("site", "connection lifetime exceeded"),
    "ERR_SECURE_CONNECT_FAIL": ("site", "TLS to the site failed"),
}
NEXT = {"capacity": "retried by the crawler in the same run",
        "policy": "NOT retried: stays pending; review the host, unblock or confirm",
        "config": "lane bug: fix the lane's proxy port",
        "site": "the site failed; crawler retry handles it",
        "other": "inspect"}
LINE = re.compile(r"^(?P<ts>\S+) src=(?P<src>\S+) port=\S+ method=(?P<m>\S+) host=(?P<host>\S+) status=(?P<st>\S+)"
                  r" bytes=\S+ ms=\S+ action=(?P<act>\S+)(?: err=(?P<err>\S+))?")


def host_of(h: str) -> str:
    h = re.sub(r"^[a-z]+://", "", h)
    return h.split("/", 1)[0]


def classify(rec: dict) -> str | None:
    """Reason code for a refused/failed request, None for a success."""
    err = rec.get("err") or "-"
    if err != "-":
        return err
    if rec["act"].startswith("TCP_DENIED"):
        return "DENIED_NO_REASON"   # an old log line (before the reasons were added)
    return None


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("log"); ap.add_argument("--lane"); ap.add_argument("--since")
    ap.add_argument("--top", type=int, default=10); ap.add_argument("--json", action="store_true")
    a = ap.parse_args(argv)
    fh = sys.stdin if a.log == "-" else open(a.log, encoding="utf-8", errors="replace")
    total = Counter(); reasons = defaultdict(Counter); hosts = defaultdict(lambda: defaultdict(Counter))
    for line in fh:
        m = LINE.match(line)
        if not m:
            continue
        rec = m.groupdict()
        if a.since and rec["ts"] < a.since:
            continue
        lane = LANES.get(rec["src"], rec["src"])
        if a.lane and lane != a.lane:
            continue
        total[lane] += 1
        code = classify(rec)
        if code:
            reasons[lane][code] += 1
            hosts[lane][code][host_of(rec["host"])] += 1
    out = {}
    for lane in sorted(total):
        rows = []
        for code, n in reasons[lane].most_common():
            cls, meaning = REASONS.get(code, ("other", "see Squid docs"))
            rows.append({"reason": code, "class": cls, "meaning": meaning, "count": n, "next": NEXT[cls],
                         "top_hosts": hosts[lane][code].most_common(a.top)})
        out[lane] = {"requests": total[lane], "refused_or_failed": sum(reasons[lane].values()), "reasons": rows}
    if a.json:
        print(json.dumps(out, indent=2)); return 0
    for lane, r in out.items():
        print(f"== {lane}: {r['requests']} requests, {r['refused_or_failed']} refused or failed")
        for row in r["reasons"]:
            print(f"  {row['count']:>7}  {row['reason']:<24} [{row['class']}] {row['meaning']} -> {row['next']}")
            for h, n in row["top_hosts"]:
                print(f"           {n:>7}  {h}")
    policy = sum(row["count"] for r in out.values() for row in r["reasons"] if row["class"] in ("policy", "config"))
    print(f"policy/config refusals needing review: {policy}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
