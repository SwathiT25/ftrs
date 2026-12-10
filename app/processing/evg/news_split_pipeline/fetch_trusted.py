"""Fetch N random articles from raw.scraped_articles_trusted (READ-ONLY) into outputs/trusted50/trial_articles.json.
Credentials come from environment variables only (never written to disk):
  NEWSDB_HOST NEWSDB_PORT NEWSDB_NAME NEWSDB_USER NEWSDB_PASSWORD
Run on a machine that can reach the database, from news_split_pipeline/:
  NEWSDB_HOST=10.10.116.215 NEWSDB_PORT=13355 NEWSDB_NAME=shaktidb_news NEWSDB_USER=<user> NEWSDB_PASSWORD=... \
  ../venv/bin/python fetch_trusted.py            # or any python with psycopg2
"""
import json, os, pathlib, sys
import psycopg2

N = int(sys.argv[1]) if len(sys.argv) > 1 else 50
out = pathlib.Path(__file__).resolve().parent / "outputs" / "trusted50"; out.mkdir(parents=True, exist_ok=True)
c = psycopg2.connect(host=os.environ["NEWSDB_HOST"], port=int(os.environ["NEWSDB_PORT"]), dbname=os.environ["NEWSDB_NAME"],
                     user=os.environ["NEWSDB_USER"], password=os.environ["NEWSDB_PASSWORD"], connect_timeout=20)
c.set_session(readonly=True)
cur = c.cursor()
cur.execute("set statement_timeout = '60s'")
cur.execute("select setseed(0.42)")                      # reproducible sample
cur.execute("select id from raw.scraped_articles_trusted order by random() limit %s", (N * 12,))   # ids only (cheap); oversample, then filter
cand = [r[0] for r in cur.fetchall()]
arts, skipped = [], {"error": 0, "short": 0, "long": 0, "language": 0}
for rid in cand:
    if len(arts) >= N:
        break
    try:                                                  # one row at a time: a damaged row must not kill the run
        cur.execute("select article_title, article_content, sourceurl, source, published_date, language, country, author "
                    "from raw.scraped_articles_trusted where id = %s", (rid,))
        title, text, url, source, pub, lang, country, author = cur.fetchone()
    except Exception:
        c.rollback(); cur = c.cursor(); cur.execute("set statement_timeout = '60s'"); skipped["error"] += 1; continue
    text = (text or "").strip()
    if len(text) < 300: skipped["short"] += 1; continue
    if len(text) > 40000: skipped["long"] += 1; continue
    if lang and not str(lang).lower().startswith("en"): skipped["language"] += 1; continue
    arts.append({"article_id": f"raw.scraped_articles_trusted:{rid}", "title": title or "", "text": text,
                 "meta": {"stratum": "trusted", "domain": None, "source_url": url, "source": source,
                          "published_date": str(pub) if pub else None, "language": lang, "country": country, "author": author}})
(out / "trial_articles.json").write_text(json.dumps(arts, ensure_ascii=False))
L = sorted(len(a["text"]) for a in arts)
print(f"fetched {len(arts)} articles -> {out/'trial_articles.json'} | skipped {skipped} | chars min/median/max: {L[0]}/{L[len(L)//2]}/{L[-1]}")
