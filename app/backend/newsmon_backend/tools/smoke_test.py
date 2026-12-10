#!/usr/bin/env python3
"""Checks every page's data endpoint of the running Monitoring UI backend (read-only GET requests).
Usage:  python3 tools/smoke_test.py [http://127.0.0.1:8000]
Prints one line per endpoint: OK / SLOW / FAIL with the HTTP code and time. Exit code 1 if anything FAILs."""
import json, sys, time, urllib.request, urllib.error

BASE = (sys.argv[1] if len(sys.argv) > 1 else "http://127.0.0.1:8000").rstrip("/")
SLOW = 5.0
results = []


def get(path, timeout=60):
    t0 = time.time()
    try:
        with urllib.request.urlopen(BASE + path, timeout=timeout) as r:
            body = r.read()
            return r.status, time.time() - t0, body
    except urllib.error.HTTPError as e:
        return e.code, time.time() - t0, e.read()
    except Exception as e:
        return 0, time.time() - t0, str(e).encode()


def check(label, path, optional=False):
    code, secs, body = get(path)
    ok = code == 200
    tag = "OK  " if ok and secs < SLOW else "SLOW" if ok else ("WARN" if optional else "FAIL")
    extra = ""
    if ok:
        try:
            data = json.loads(body)
            extra = f"{len(data)} keys" if isinstance(data, dict) else f"{len(data)} items"
        except Exception:
            extra = "not JSON"
    else:
        extra = body[:120].decode("utf-8", "replace").replace("\n", " ")
    print(f"{tag} {code:>3} {secs:5.1f}s  {label:<34} {path}  {extra}")
    results.append(tag)
    return body if ok else None


print(f"Backend: {BASE}\n")
check("Dashboard", "/api/dashboard")
check("Health board", "/api/health-board")
check("Health issues", "/api/health-issues?limit=25")

for src in ("satp", "gdelt", "website-scraper"):
    print(f"\n-- {src}")
    check(f"{src} overview", f"/api/{src}/overview")
    body = check(f"{src} pipelines", f"/api/{src}/pipelines")
    check(f"{src} logs", f"/api/{src}/logs")
    check(f"{src} trends / statistics", f"/api/{src}/trends")
    try:
        keys = [p.get("key") for p in json.loads(body).get("pipelines", []) if p.get("key")][:3]
    except Exception:
        keys = []
    for k in keys:
        check(f"{src} pipeline detail [{k}]", f"/api/{src}/pipelines/{k}")

print("\n-- gdelt extras")
for p in ("backlog", "throughput", "latency", "article-trace"):
    check(f"gdelt {p}", f"/api/gdelt/{p}", optional=True)

print("\n-- trusted source extras")
check("scraped-sources table", "/api/website-scraper/sites")
check("URLs (Manage)", "/api/website-scraper/sources")
check("Keywords (Manage)", "/api/website-scraper/keywords")
check("crawl jobs", "/api/website-scraper/crawl-jobs")

print("\n-- trusted source workspace (by day, content, website list)")
from datetime import datetime, timezone, timedelta
_today = (datetime.now(timezone.utc) + timedelta(hours=5, minutes=30)).strftime("%Y-%m-%d")
check("today / one day", f"/api/website-scraper/day?date={_today}")
check("calendar month", f"/api/website-scraper/month?month={_today[:7]}")
_arts = check("articles search", "/api/website-scraper/articles?q=news&page_size=5")
check("articles from a website", "/api/website-scraper/articles?source=dawn.com&page_size=5")
check("website names for filters", "/api/website-scraper/content-sources")
check("where the website list lives", "/api/website-scraper/store")
check("website groups", "/api/website-scraper/groups")
try:
    _id = json.loads(_arts)["items"][0]["id"]
    check("one article", f"/api/website-scraper/articles/{_id}")
except Exception:
    pass

print("\n-- translation (needs Translation service + its database)")
for p in ("health", "metrics?source=gdelt", "summary?source=gdelt", "languages?source=gdelt",
          "metrics?source=trusted", "summary?source=trusted"):
    check(f"translation {p}", f"/api/translation/{p}", optional=True)

fails = results.count("FAIL")
print(f"\nSummary: {results.count('OK  ')} OK, {results.count('SLOW')} slow, {results.count('WARN')} warnings (optional), {fails} FAIL")
sys.exit(1 if fails else 0)
