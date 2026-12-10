"""News importer (app side): replicated raw article tables -> fortress-sanitize -> clean.news_articles.

Incremental and restartable: it reads rows with _ingest_seq above its watermark (appside.watermarks), in batches, in
one transaction per batch (rows + watermark together, so a crash never skips or doubles a batch). Rows with a SEVERE
flag go to appside.quarantine instead of the clean table; every row keeps its crawler run id and feed for tracing.
Connects with APP_DSN (the app copy). Never connects to landing or production.

usage: APP_DSN=postgresql://... python -m importer.news [--once] [--batch 500] [--interval 30]
Known limit: an UPDATE on landing keeps the row's _ingest_seq, so a changed article is not re-imported (articles are
insert-only today; a per-update sequence is a v2 envelope change).
"""
from __future__ import annotations
import argparse, os, sys, time
import psycopg2, psycopg2.extras
from fortress_sanitize import clean_text, clean_url

SOURCES = ["raw.scraped_articles", "raw.scraped_articles_trusted", "raw.scraped_articles_acled"]
COLUMNS = {"url": "sourceurl", "title": "article_title", "content": "article_content"}


def _cols(cur, table: str) -> set[str]:
    sch, t = table.split(".")
    cur.execute("SELECT column_name FROM information_schema.columns WHERE table_schema=%s AND table_name=%s", (sch, t))
    return {r[0] for r in cur.fetchall()}


def import_batch(conn, table: str, batch: int) -> tuple[int, int, int]:
    """Returns (rows read, clean, quarantined) for one batch; 0 read = caught up."""
    with conn, conn.cursor(cursor_factory=psycopg2.extras.DictCursor) as cur:
        cols = _cols(cur, table)
        if "_ingest_seq" not in cols:
            return 0, 0, 0
        cur.execute("INSERT INTO appside.watermarks (source_table) VALUES (%s) ON CONFLICT DO NOTHING", (table,))
        cur.execute("SELECT last_seq FROM appside.watermarks WHERE source_table=%s FOR UPDATE", (table,))
        last = cur.fetchone()[0]
        gid = "globaleventid" if "globaleventid" in cols else "NULL::bigint"
        cur.execute(f"""SELECT _ingest_seq, {COLUMNS['url']} AS url, {COLUMNS['title']} AS title,
                               {COLUMNS['content']} AS content, {gid} AS gid, _content_hash, _collected_at, _run_id, _feed
                        FROM {table} WHERE _ingest_seq > %s ORDER BY _ingest_seq LIMIT %s""", (last, batch))
        rows = cur.fetchall()
        if not rows:
            return 0, 0, 0
        clean_rows, quarantine = [], []
        for r in rows:
            u, t, c = clean_url(r["url"]), clean_text(r["title"], 2_000), clean_text(r["content"])
            flags = sorted(set(u.flags + t.flags + c.flags) - {"empty"} | ({"empty"} if c.value is None else set()))
            if u.severe or t.severe or c.severe or u.value is None:
                quarantine.append((table, r["_ingest_seq"], r["url"], flags or ["bad_url_scheme"], r["_run_id"], r["_feed"]))
            else:
                clean_rows.append((u.value, table, r["gid"], t.value, c.value, flags, r["_content_hash"], r["_collected_at"],
                                   r["_run_id"], r["_feed"], r["_ingest_seq"]))
        if clean_rows:
            psycopg2.extras.execute_values(cur, """
                INSERT INTO clean.news_articles (source_url, source_table, globaleventid, title, content, flags, content_hash,
                                                 collected_at, run_id, feed, source_seq) VALUES %s
                ON CONFLICT (source_url) DO UPDATE SET title=EXCLUDED.title, content=EXCLUDED.content, flags=EXCLUDED.flags,
                    content_hash=EXCLUDED.content_hash, collected_at=EXCLUDED.collected_at, run_id=EXCLUDED.run_id,
                    feed=EXCLUDED.feed, source_seq=EXCLUDED.source_seq, source_table=EXCLUDED.source_table, imported_at=now()
                WHERE clean.news_articles.content_hash IS DISTINCT FROM EXCLUDED.content_hash""", clean_rows)
        if quarantine:
            psycopg2.extras.execute_values(cur, """INSERT INTO appside.quarantine
                (source_table, source_seq, natural_key, flags, run_id, feed) VALUES %s ON CONFLICT DO NOTHING""", quarantine)
        cur.execute("""UPDATE appside.watermarks SET last_seq=%s, rows_in=rows_in+%s, rows_clean=rows_clean+%s,
                       rows_quarantined=rows_quarantined+%s, updated_at=now() WHERE source_table=%s""",
                    (rows[-1]["_ingest_seq"], len(rows), len(clean_rows), len(quarantine), table))
        return len(rows), len(clean_rows), len(quarantine)


def run(dsn: str, once: bool, batch: int, interval: int) -> None:
    conn = psycopg2.connect(dsn, application_name="appside.news-importer")
    while True:
        for table in SOURCES:
            total = [0, 0, 0]
            while True:
                n = import_batch(conn, table, batch)
                total = [a + b for a, b in zip(total, n)]
                if n[0] < batch:
                    break
            if total[0]:
                print(f"{table}: read {total[0]}, clean {total[1]}, quarantined {total[2]}", flush=True)
        if once:
            return
        time.sleep(interval)


if __name__ == "__main__":
    ap = argparse.ArgumentParser(); ap.add_argument("--once", action="store_true")
    ap.add_argument("--batch", type=int, default=500); ap.add_argument("--interval", type=int, default=30)
    a = ap.parse_args()
    dsn = os.environ.get("APP_DSN") or sys.exit("APP_DSN is required (the app copy, never landing or production)")
    run(dsn, a.once, a.batch, a.interval)
