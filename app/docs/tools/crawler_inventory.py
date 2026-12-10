"""Inventory of every crawler source, read from the code and the live-schema DDL (no network, no DB).

For each source folder: internet hosts in the code, env keys it reads (names only), client libraries (how it fetches),
DB tables it writes, dedupe clauses (ON CONFLICT ...). For each table in the DDL dumps: columns, primary key, unique
constraints, indexes. Output: one JSON file the crawling analysis page embeds.

usage: python -I crawler_inventory.py <fortress-collectors dir> <shadow-schema dir> <out.json>
"""
from __future__ import annotations

import json
import os
import re
import sys
from collections import defaultdict

HOST = re.compile(r"https?://([a-zA-Z0-9.-]+\.[a-zA-Z]{2,})")
ENV = re.compile(r"""(?:getenv|environ\.get|environ\[|env\(|os\.environ\.setdefault\()\s*\(?\s*["']([A-Z][A-Z0-9_]{2,})["']""")
INSERT = re.compile(r"(?is)\b(?:INSERT\s+INTO|COPY|UPDATE)\s+([a-z_][a-z0-9_]*\.)?\{?([a-z_][a-z0-9_]*)\}?[\s(]")
CONFLICT = re.compile(r"(?is)ON\s+CONFLICT\s*(\([^)]*\)|ON\s+CONSTRAINT\s+\w+)?\s*DO\s+(NOTHING|UPDATE)")
LIBS = {
    "playwright": "Playwright (headless Chromium)", "selenium": "Selenium (Chrome)", "undetected_chromedriver": "undetected-chromedriver",
    "telethon": "Telethon (Telegram MTProto API)", "apify_client": "Apify API (paid)", "ensembledata": "EnsembleData API (paid)",
    "praw": "Reddit API (PRAW)", "googleapiclient": "YouTube Data API", "yt_dlp": "yt-dlp", "tweepy": "X API (tweepy)",
    "requests": "requests (HTTP)", "httpx": "httpx (HTTP)", "aiohttp": "aiohttp (async HTTP)", "trafilatura": "trafilatura (article text)",
    "bs4": "BeautifulSoup (HTML parsing)", "feedparser": "RSS (feedparser)", "mastodon": "Mastodon.py API", "aiotieba": "aiotieba (Baidu Tieba)",
    "botasaurus": "Botasaurus (anti-bot browser)", "nodriver": "nodriver (CDP browser)", "curl_cffi": "curl_cffi (browser TLS fingerprint)",
    "psycopg2": "Postgres (psycopg2)", "psycopg": "Postgres (psycopg 3)", "asyncpg": "Postgres (asyncpg)", "sqlalchemy": "SQLAlchemy",
    "opensearchpy": "OpenSearch client", "twilio": "Twilio SMS", "smtplib": "SMTP mail", "apscheduler": "APScheduler", "fasttext": "fastText",
}
SKIP_HOSTS = ("example.com", "localhost", "w3.org", "schema.org", "github.com", "python.org", "readthedocs", "mozilla.org",
              "googleapis.com/auth", "json-schema.org", "apache.org", "xmlsoap.org", "purl.org", "openxmlformats")
SQL_WORDS = {"select", "set", "on", "the", "a", "to", "into", "from", "where", "values", "table", "only", "stdin", "stdout",
             "if", "temp", "temporary", "returning", "and", "or", "public", "raw"}


def scan_dir(path: str) -> dict:
    hosts, envs, libs, tables, conflicts = defaultdict(int), set(), set(), defaultdict(int), []
    files = 0
    for dp, dns, fns in os.walk(path):
        dns[:] = [d for d in dns if d not in {".git", "node_modules", "__pycache__", "venv", "myenv", ".venv", "tests", "test"}]
        for fn in fns:
            if not fn.endswith((".py", ".sh", ".js", ".ts", ".yaml", ".yml", ".json")) or fn.startswith("test_"):
                continue
            try:
                txt = open(os.path.join(dp, fn), encoding="utf-8", errors="replace").read()
            except OSError:
                continue
            if len(txt) > 3_000_000:
                continue
            files += 1
            if fn.endswith(".json") and len(txt) > 200_000:
                continue
            for h in HOST.findall(txt):
                h = h.lower().rstrip(".")
                if not any(s in h for s in SKIP_HOSTS) and not re.match(r"^\d", h):
                    hosts[h] += 1
            if fn.endswith((".py", ".sh")):
                envs |= set(ENV.findall(txt))
                envs |= set(re.findall(r"\$\{?([A-Z][A-Z0-9_]{3,})\}?", txt)) if fn.endswith(".sh") else set()
                for mod in LIBS:
                    if re.search(rf"^\s*(?:import|from)\s+{mod}\b", txt, re.M):
                        libs.add(LIBS[mod])
                for schema, t in INSERT.findall(txt):
                    t = t.lower()
                    if t not in SQL_WORDS and not t.startswith(("_stage", "tmp", "temp")) and len(t) > 3:
                        tables[(schema or "").rstrip(".") + ("." if schema else "") + t] += 1
                for c in CONFLICT.findall(txt):
                    conflicts.append(" ".join(c).strip())
    return {"files": files, "hosts": sorted(hosts, key=lambda h: -hosts[h])[:25], "env": sorted(envs),
            "libs": sorted(libs), "tables": sorted(tables), "conflicts": sorted(set(conflicts))[:12]}


def parse_ddl(path: str) -> dict:
    """pg_dump-style DDL -> {table: {columns:[[name,type]], pk:[...], unique:[[...]], indexes:[...]}}"""
    out: dict = {}
    txt = open(path, encoding="utf-8", errors="replace").read()
    for m in re.finditer(r"CREATE TABLE (?:IF NOT EXISTS )?([\w.\"]+)\s*\((.*?)\n\)", txt, re.S):
        name = m.group(1).replace('"', "").split(".")[-1]
        cols, pk, uniq = [], [], []
        for line in m.group(2).split("\n"):
            line = line.strip().rstrip(",")
            if not line:
                continue
            if line.upper().startswith(("CONSTRAINT", "PRIMARY KEY", "UNIQUE", "CHECK", "FOREIGN KEY", "EXCLUDE")):
                k = re.search(r"PRIMARY KEY\s*\(([^)]*)\)", line, re.I)
                if k:
                    pk = [c.strip().strip('"') for c in k.group(1).split(",")]
                u = re.search(r"UNIQUE\s*\(([^)]*)\)", line, re.I)
                if u:
                    uniq.append([c.strip().strip('"') for c in u.group(1).split(",")])
                continue
            parts = line.split(None, 1)
            if len(parts) == 2:
                typ = re.split(r"\s+(?:NOT NULL|DEFAULT|NULL|PRIMARY KEY|UNIQUE|GENERATED|COLLATE|REFERENCES)\b", parts[1], 1, flags=re.I)[0]
                cols.append([parts[0].strip('"'), typ.strip()])
                if re.search(r"PRIMARY KEY", parts[1], re.I):
                    pk = [parts[0].strip('"')]
        out[name] = {"columns": cols, "pk": pk, "unique": uniq, "indexes": []}
    for m in re.finditer(r"ALTER TABLE (?:ONLY )?([\w.\"]+)\s+ADD CONSTRAINT \S+ (PRIMARY KEY|UNIQUE) \(([^)]*)\)", txt):
        t = m.group(1).replace('"', "").split(".")[-1]
        cols = [c.strip().strip('"') for c in m.group(3).split(",")]
        if t in out:
            if m.group(2) == "PRIMARY KEY":
                out[t]["pk"] = cols
            else:
                out[t]["unique"].append(cols)
    for m in re.finditer(r"CREATE (UNIQUE )?INDEX (?:IF NOT EXISTS )?\S+ ON (?:ONLY )?([\w.\"]+)(?: USING (\w+))? \(([^;]*)\);", txt):
        t = m.group(2).replace('"', "").split(".")[-1]
        if t in out:
            out[t]["indexes"].append(("unique " if m.group(1) else "") + (m.group(3) or "btree") + " (" + m.group(4)[:120] + ")")
    return out


def main(root: str, ddl_dir: str, out_path: str) -> int:
    lanes = {
        "social": os.path.join(root, "lanes/social/upstream/social-media-centralization/social_media"),
        "news": os.path.join(root, "lanes/news/upstream"),
        "adsb": os.path.join(root, "lanes/adsb/upstream"),
        "imagery": os.path.join(root, "lanes/imagery/upstream"),
    }
    sources = {}
    for lane, base in lanes.items():
        if not os.path.isdir(base):
            continue
        for d in sorted(os.listdir(base)):
            p = os.path.join(base, d)
            if os.path.isdir(p) and not d.startswith((".", "_")) and d not in {"utils", "tools", "sql", "central_tests"}:
                sources[f"{lane}/{d}"] = scan_dir(p)
        # top-level files of the lane root (social main.py, ingest.py ...)
        top = {"files": 0, "hosts": [], "env": [], "libs": [], "tables": [], "conflicts": []}
        sources[f"{lane}/(root files)"] = top
    schema = {os.path.splitext(f)[0]: parse_ddl(os.path.join(ddl_dir, f)) for f in sorted(os.listdir(ddl_dir)) if f.endswith(".sql")}
    json.dump({"sources": sources, "schema": schema}, open(out_path, "w", encoding="utf-8"), indent=1)
    print(f"{len(sources)} source folders, " + ", ".join(f"{k}: {len(v)} tables" for k, v in schema.items()))
    return 0


if __name__ == "__main__":
    if len(sys.argv) != 4:
        sys.exit(__doc__)
    sys.exit(main(*sys.argv[1:]))
