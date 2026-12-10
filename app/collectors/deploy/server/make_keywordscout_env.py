"""Build OUR KeywordScout (trusted-sites) secret from the live server's ~/website-scraper/.env: same tuning (KS_*),
schema/table, but the database repointed to OUR landing DB as the news lane role, a NEW JWT_SECRET (KeywordScout's own
UI login; never reuse the live one), and the sidecar URLs of our crawler network. Prints key names only.
usage: python3 make_keywordscout_env.py <live .env> <news-db.env (PG*)> <output website-scraper.env>"""
import secrets
import sys
import urllib.parse

live, news, out = sys.argv[1:4]
kv = lambda f: dict(l.rstrip("\r\n").split("=", 1) for l in open(f) if "=" in l and not l.lstrip().startswith("#"))
src, db = kv(live), kv(news)
user, pw = db["PGUSER"], db["PGPASSWORD"]
env = {k: v for k, v in src.items() if k.startswith("KS_") or k in ("POSTGRES_SCHEMA", "POSTGRES_TABLE", "PYTHONFAULTHANDLER")}
env.update({
    "POSTGRES_HOST": "landing-pg", "POSTGRES_PORT": "5432", "POSTGRES_DB": "landing_news",
    "POSTGRES_USER": user, "POSTGRES_PASSWORD": pw,
    # KeywordScout's own working tables (runs, crawled URLs, schedules) in their own DB, as live keeps them in its own SQLite
    # file; only the articles go to landing_news (POSTGRES_*). Sharing landing_news.raw clashed with SATP's raw.pipeline_runs.
    "DATABASE_URL": f"postgresql://{urllib.parse.quote(user, safe='')}:{urllib.parse.quote(pw, safe='')}@landing-pg:5432/landing_keywordscout",
    "JWT_SECRET": secrets.token_urlsafe(48),
    "KS_DISABLE_VPN": "1",
})
env.pop("BOTASAURUS_SERVICE_URL", None)  # set by the lane feed (http://botasaurus:8802)
with open(out, "w") as fh:
    fh.write("".join(f"{k}={v}\n" for k, v in env.items()))
print("wrote", out, "keys:", sorted(env))
