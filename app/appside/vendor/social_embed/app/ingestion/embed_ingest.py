#!/usr/bin/env python3
"""
Embed content for all non-YouTube-transcript tables in shaktidb_social and
store the vectors back on each row (embedding vector(1024) column).

Idempotent: only processes rows where embedding IS NULL and the source text
is non-empty, so it's safe to re-run as new content lands.

Prefers translated_<col> over the raw source column when the translated
column exists on the table (populated by translation/run.py, see
run_translation.py) and is non-empty, so embeddings/FAISS search operate on
English text regardless of the post's original language. Falls back to the
raw column when no translated_<col> column exists yet (e.g. translation
hasn't run against this table/DB), so this stays a no-op change until
translation actually lands.
"""
import os
import time
import requests
import psycopg2
import psycopg2.extras as extras

from app.config import EMBED, PG

DST = PG.as_dsn_kwargs()
EMBEDDING_URL = EMBED.base_url
EMBEDDING_MODEL = EMBED.model
BATCH = 64

# (table, primary_key_col, source_columns, join_separator_sql)
# join_separator_sql is only used when len(source_columns) > 1, and must be
# a valid SQL string literal (e.g. "' '" or "E'\\n'").
TABLE_SPECS = [
    # pk is "id" (surrogate), not "url" - url alone no longer uniquely identifies a row
    # (see uq_facebook_url_keywords UNIQUE(url, keywords) in the DB).
    ("facebook_posts", "id", ["post_text"], None),
    ("instagram_posts", "id", ["caption"], None),
    ("pinterest_posts", "id", ["title", "description"], "' '"),
    ("reddit_posts", "id", ["title", "body"], "E'\\n'"),
    ("snapchat_posts", "id", ["title", "caption"], "' '"),
    ("telegram_posts", "id", ["text"], None),
    # pk is "id" (surrogate), not "post_url" - same reasoning as facebook_posts above.
    ("linkedin_posts", "id", ["title", "main_text"], "E'\\n'"),
    ("youtube_comments", "comment_id", ["comment_text"], None),
    # Title + description only, deliberately not transcript_text - transcripts stay
    # keyword-search-only for now (text_search already covers them); embedding full
    # transcripts needs the chunk+summarize pipeline, not a flat per-row embedding.
    ("youtube_videos", "video_id", ["video_title", "video_description"], "E'\\n'"),
    ("twitter_posts", "id", ["text"], None),
    ("whatsapp_posts", "id", ["text"], None),
    ("mastodon_posts", "id", ["content_text"], None),
    # pk is "post_id" (Truth Social's own status id, VARCHAR(50) PRIMARY KEY).
    # text_plain is already HTML-stripped by truth_social/collector.py; the
    # translated_text_plain column (populated by translation/run.py) is
    # preferred automatically when present -- see _text_expr().
    ("truthsocial_posts", "post_id", ["text_plain"], None),
    # pk is "post_id" (TikTok's own aweme_id, VARCHAR(64) PRIMARY KEY).
    # "desc" (the caption) is the only prose column - quoted throughout
    # _text_expr/build_select_sql since it's a reserved word.
    ("tiktok_posts", "post_id", ["desc"], None),
    # pk is "id" (surrogate BIGSERIAL; video_url is a long UNIQUE redirect URL).
    # title is Chinese - the translated_title column (populated by
    # translation/run.py) is preferred automatically when present, see _text_expr().
    ("baidu_video_posts", "id", ["title"], None),
    # pk is "id" (surrogate BIGSERIAL; baidu_images has no other unique key). The only
    # prose column is the Chinese title of the page the image was found on -
    # translated_source_page_title (populated by translation/run.py) is preferred
    # automatically when present, see _text_expr().
    ("baidu_images", "id", ["source_page_title"], None),
    # pk is "id" (surrogate BIGSERIAL; post_url is UNIQUE but is a long url). title + content
    # (Chinese thread title and opening text) are joined with a newline like reddit's
    # title/body; translated_title / translated_content (populated by translation/run.py)
    # are preferred automatically when present, see _text_expr().
    ("baidu_tieba_posts", "id", ["title", "content"], "E'\\n'"),
    # pk is "tweet_id" (the tweet's own id, TEXT PRIMARY KEY). text is the only prose column;
    # translated_text (populated by translation/run.py) is preferred automatically when
    # present, see _text_expr().
    ("x_posts", "tweet_id", ["text"], None),
    # pk is "id" (surrogate BIGSERIAL; weibo_id is the post's own id, UNIQUE). text is the only
    # prose column (Chinese); translated_text (populated by translation/run.py) is preferred
    # automatically when present, see _text_expr().
    ("weibo_posts", "id", ["text"], None),
    # pk is "id" (surrogate BIGSERIAL; post_id is ChirpWire's own thread id, UNIQUE). post_text is
    # the only prose column (Arabic/English/Bengali/...); translated_post_text (populated by
    # translation/run.py) is preferred automatically when present, see _text_expr().
    ("chirpwire_posts", "id", ["post_text"], None),
    # pk is "id" (surrogate BIGSERIAL; dedupe_key is the collector's own UNIQUE hash).
    # message_content is the only prose column (Matrix chat messages: English, Urdu, Kashmiri
    # ...; image-only messages have none and are skipped by the NOT NULL / non-blank gate);
    # translated_message_content (populated by translation/run.py) is preferred automatically
    # when present, see _text_expr().
    ("kashmirfight_posts", "id", ["message_content"], None),
    # pk is "id" (surrogate BIGSERIAL; message_id is Rocket.Chat's own _id, UNIQUE). text is the
    # only prose column (chat messages; system messages such as 'user joined' and image-only
    # messages have none and are skipped by the NOT NULL / non-blank gate); translated_text
    # (populated by translation/run.py) is preferred automatically when present, see
    # _text_expr(). "text" is quoted in the generated SQL like every column reference.
    ("rocketchat_messages", "id", ["text"], None),
    # pk is "id" (surrogate BIGSERIAL; message_id is Discord's own snowflake, UNIQUE). content is the
    # only prose column (Discord messages in many languages); translated_content (populated by
    # translation/run.py) is preferred automatically when present, see _text_expr(). The embedding
    # / text_search columns are created by db_scripts/discord_schema.sql.
    ("discord_posts", "id", ["content"], None),
    # pk is "id" (surrogate BIGSERIAL; article_key is UNIQUE). title + content_text are
    # joined with a newline; translated_title / translated_content_text are preferred automatically.
    ("wechat_posts", "id", ["title", "content_text"], "E'\\n'"),
    # pk is "id" (surrogate BIGSERIAL). message is the prose column; translated_message preferred automatically.
    ("facebook_profile_posts", "id", ["message"], None),
]


def connect():
    return psycopg2.connect(**DST)


def get_table_columns(conn, table):
    with conn.cursor() as cur:
        cur.execute(
            "SELECT column_name FROM information_schema.columns "
            "WHERE table_schema = 'public' AND table_name = %s",
            (table,),
        )
        return {row[0] for row in cur.fetchall()}


def _text_expr(col, existing_columns):
    """SQL expression for one source column: prefers translated_<col> (via
    translation/run.py) over the raw column when that translated column
    exists on the table and is non-empty. Both column names are
    double-quoted - a no-op for ordinary lowercase names, but required for
    tiktok_posts."desc" (a reserved word that can't appear bare as an
    identifier)."""
    translated_col = f"translated_{col}"
    if translated_col in existing_columns:
        return f'COALESCE(NULLIF(btrim("{translated_col}"), \'\'), "{col}")'
    return f'"{col}"'


def build_select_sql(conn, table, pk_col, source_cols, join_sep):
    """Builds the SELECT for process_table(), preferring translated_<col>
    text per source column when available (see _text_expr)."""
    existing_columns = get_table_columns(conn, table)
    exprs = [_text_expr(c, existing_columns) for c in source_cols]

    if len(exprs) == 1:
        txt_sql = exprs[0]
        gate_sql = f'"{source_cols[0]}" IS NOT NULL AND btrim("{source_cols[0]}") != \'\''
    else:
        concat_txt = f" || {join_sep} || ".join(f"coalesce({e}, '')" for e in exprs)
        txt_sql = f"btrim({concat_txt})"
        concat_gate = " || ".join(f'coalesce("{c}", \'\')' for c in source_cols)
        gate_sql = f"btrim({concat_gate}) != ''"

    sql = (
        f"SELECT {pk_col} AS pk, {txt_sql} AS txt FROM {table} "
        f"WHERE embedding IS NULL AND {gate_sql}"
    )
    # rewamp: bounded run. EMBED_MAX_ROWS_PER_TABLE = newest N un-embedded rows per table per run (the backlog drains over runs, newest first)
    cap = os.environ.get("EMBED_MAX_ROWS_PER_TABLE", "").strip()
    if cap.isdigit() and int(cap) > 0:
        sql += f" ORDER BY {pk_col} DESC LIMIT {int(cap)}"
    return sql


def embed_batch(texts, retries=3):
    payload = {"model": EMBEDDING_MODEL, "input": texts}
    for attempt in range(retries):
        try:
            resp = requests.post(EMBEDDING_URL, json=payload, timeout=120)
            resp.raise_for_status()
            data = resp.json()["data"]
            data.sort(key=lambda d: d["index"])
            return [d["embedding"] for d in data]
        except Exception as e:
            if attempt == retries - 1:
                raise
            print(f"    embed request failed ({e}), retrying...")
            time.sleep(2 * (attempt + 1))


def vec_literal(v):
    return '[' + ','.join(f'{x:.7f}' for x in v) + ']'


def process_table(read_conn, write_conn, table, pk_col, select_sql):
    print(f"== {table} ==")
    total = 0
    with read_conn.cursor(name=f'cur_{table}', cursor_factory=extras.RealDictCursor) as cur:
        cur.itersize = BATCH
        cur.execute(select_sql)
        while True:
            rows = cur.fetchmany(BATCH)
            if not rows:
                break
            pks = [r['pk'] for r in rows]
            texts = [r['txt'][:8000] for r in rows]  # safety cap, well under 8192-token limit
            embeddings = embed_batch(texts)

            update_sql = f"""
                UPDATE {table} AS t
                SET embedding = v.embedding
                FROM (VALUES %s) AS v(pk, embedding)
                WHERE t.{pk_col} = v.pk
            """
            values = [(pk, vec_literal(emb)) for pk, emb in zip(pks, embeddings)]
            with write_conn.cursor() as ucur:
                extras.execute_values(
                    ucur, update_sql, values,
                    template="(%s, %s::vector)",
                    page_size=BATCH,
                    fetch=False,
                )
            write_conn.commit()
            total += len(rows)
            print(f"  ...embedded {total} rows so far")
    print(f"  {table}: done, total embedded this run: {total}")
    return total


def main():
    read_conn = connect()
    write_conn = connect()
    try:
        grand_total = 0
        for table, pk_col, source_cols, join_sep in TABLE_SPECS:
            select_sql = build_select_sql(read_conn, table, pk_col, source_cols, join_sep)
            grand_total += process_table(read_conn, write_conn, table, pk_col, select_sql)
            read_conn.commit()  # close the read-only transaction between tables
        print(f"DONE. Total newly embedded rows: {grand_total}")
    finally:
        read_conn.close()
        write_conn.close()


if __name__ == '__main__':
    main()
