#!/usr/bin/env python3
"""Resumable, missing-ID-only sync of social and SATP source rows to OpenSearch.

The script deliberately uses deterministic document IDs, streams rows from PostgreSQL,
reuses stored social vectors, embeds only rows without a vector, and checkpoints after
each source batch. It does not change index settings or delete/replace existing docs.
"""
from __future__ import annotations

import argparse
import glob
import hashlib
import importlib.util
import json
import os
import re
import sys
import time
from datetime import date, datetime, timezone
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

import psycopg2
import psycopg2.extras
import requests
import urllib3
from dotenv import dotenv_values


ROOT = Path(__file__).resolve().parent
SOCIAL_ENV_PATH = Path('/home/pazil/Social Media/social_media/.env')
PIPELINE_ENV_PATH = ROOT / 'gdelt_scraper' / 'gdelt_daily_pipeline' / '.env'
CHECKPOINT_PATH = ROOT / 'gdelt_scraper' / 'logs' / 'social_satp_index_checkpoint.json'
SATP_SYNC_PATH = Path('/home/pazil/satp_data_new/scripts/satp_index_sync.py')
SOCIAL_INDEX = 'social-posts'
SATP_INDEX = 'satp-v1'
DIMENSION = 1024
DB_FETCH_SIZE = 128
INDEX_BATCH_SIZE = 64
EMBED_BATCH_SIZE = 32
PAUSE_BETWEEN_BULKS_S = 0.2
SOCIAL_WITHOUT_VECTOR_COLUMN = {'discord_posts', 'facebook_profile_posts'}
GUARD_CALLS = 0
urllib3.disable_warnings(urllib3.exceptions.InsecureRequestWarning)


# table -> source PK, embedded columns, join separator, platform and useful metadata.
# Translation-aware text follows social_media/app/ingestion/embed_ingest.py.
SOCIAL = {
    'facebook_posts': dict(pk='id', text=['post_text'], platform='facebook', timestamp='timestamp', url='url', author='author_name', keyword='keywords', verified='is_verified', engagement={'reactions':'reactions_count','comments':'comments_count','shares':'shares_count'}),
    'instagram_posts': dict(pk='id', text=['caption'], platform='instagram', timestamp='posted_at', url='post_url', author='user_name', keyword='keyword', hashtags='hashtags', verified='is_verified', engagement={'likes':'likes_count','comments':'comment_count','shares':'shares_count'}),
    'pinterest_posts': dict(pk='id', text=['title','description'], sep=' ', platform='pinterest', timestamp='posted_at', url='pin_url', author='creator_name', keyword='keyword', hashtags='hashtags', engagement={'comments':'comment_count'}),
    'reddit_posts': dict(pk='id', text=['title','body'], sep='\n', platform='reddit', timestamp='posted_at', url='url', author='author', keyword='keyword', estimated=True),
    'snapchat_posts': dict(pk='id', text=['title','caption'], sep=' ', platform='snapchat', timestamp='posted_at', url='spotlight_url', author='creator', keyword='keyword', hashtags='hashtags', language='language', engagement={'views':'view_count','likes':'likes','comments':'comments','shares':'shares'}, estimated=False),
    'telegram_posts': dict(pk='id', text=['text'], platform='telegram', timestamp='posted_at', url='post_url', author='channel_name', language='language', engagement={'views':'views','forwards':'forwards'}),
    'linkedin_posts': dict(pk='id', text=['title','main_text'], sep='\n', platform='linkedin', timestamp='posted_at', url='post_url', author='author_page', keyword='keyword', hashtags='hashtags', engagement={'comments':'comment_count','reactions':'reaction_count'}, precision='date_only'),
    'youtube_comments': dict(pk='comment_id', text=['comment_text'], platform='youtube_comment', timestamp='published_at', author='author_display_name', engagement={'likes':'like_count'}, url_from_video=True),
    'youtube_videos': dict(pk='video_id', text=['video_title','video_description'], sep='\n', platform='youtube_video', timestamp='video_published_at', url='video_url', author='channel_name', keyword='keyword', verified='is_verified', importance='importance_score', engagement={'views':'video_view_count','likes':'video_like_count','comments':'video_comment_count'}),
    'twitter_posts': dict(pk='id', text=['text'], platform='twitter', timestamp='posted_at', url='post_url', author='author_username', keyword='keyword', hashtags='hashtags', language='language', verified='is_verified', engagement={'likes':'like_count','retweets':'retweet_count','replies':'reply_count','impressions':'impression_count','bookmarks':'bookmark_count','quotes':'quote_count'}),
    'whatsapp_posts': dict(pk='id', text=['text'], platform='whatsapp', timestamp='posted_at', url='external_link', author='channel_id', language='language'),
    'mastodon_posts': dict(pk='id', text=['content_text'], platform='mastodon', timestamp='created_at', url='url', author='account_acct', language='language', engagement={'reblogs':'reblogs_count','likes':'favourites_count','replies':'replies_count'}),
    'truthsocial_posts': dict(pk='post_id', text=['text_plain'], platform='truthsocial', timestamp='created_at', url='url', author='author_handle', language='language', engagement={'replies':'replies_count','reblogs':'reblogs_count','likes':'favourites_count'}),
    'tiktok_posts': dict(pk='post_id', text=['desc'], platform='tiktok', timestamp='create_time_local', url='share_url', author='author_username', language='language', engagement={'views':'play_count','likes':'digg_count','comments':'comment_count','shares':'share_count'}),
    'baidu_video_posts': dict(pk='id', text=['title'], platform='baidu_video', timestamp='posted_time', url='video_url', author='author', language='language', importance='score', engagement={'views':'view_count','likes':'likes','comments':'comment_count','shares':'share_count'}),
    'baidu_images': dict(pk='id', text=['source_page_title'], platform='baidu_image', timestamp='posted_time', url='source_page_url', author='source_site', language='language'),
    'baidu_tieba_posts': dict(pk='id', text=['title','content'], sep='\n', platform='baidu_tieba', timestamp='posted_time', url='post_url', author='author_name', language='language', engagement={'likes':'like_count','replies':'reply_count'}),
    'x_posts': dict(pk='tweet_id', text=['text'], platform='x', timestamp='posted_at', url='post_url', author='author_username', language='language', verified='is_verified', hashtags='hashtags', engagement={'likes':'like_count','retweets':'retweet_count','replies':'reply_count','impressions':'impression_count','bookmarks':'bookmark_count','quotes':'quote_count'}),
    'chirpwire_posts': dict(pk='id', text=['post_text'], platform='chirpwire', timestamp='posted_at', url='thread_url', author='author_handle', hashtags='hashtags', language='language', engagement={'likes':'likes_count','reposts':'reposts_count','comments':'comments_count'}),
    'discord_posts': dict(pk='id', text=['content'], platform='discord', timestamp='timestamp', url='url', author='author', keyword='keyword_used', estimated=True),
    'facebook_profile_posts': dict(pk='id', text=['message'], platform='facebook_profile', timestamp='posted_time', url='url', author='author_name', verified='is_verified', engagement={'comments':'comments_count','reactions':'reactions_count','shares':'reshare_count'}),
    'kashmirfight_posts': dict(pk='id', text=['message_content'], platform='kashmirfight', timestamp='posted_at', url='source_url', author='username', language='language'),
    'rocketchat_messages': dict(pk='id', text=['text'], platform='rocketchat', timestamp='posted_at', url='channel_url', author='author_name', language='language'),
    'weibo_posts': dict(pk='id', text=['text'], platform='weibo', timestamp='posted_at', url='post_url', author='author_name', language='language', engagement={'reposts':'reposts_count','comments':'comments_count','likes':'attitudes_count'}),
    'wechat_posts': dict(pk='id', text=['title', 'content_text'], platform='wechat', timestamp='published_at', url='article_url', author='account_name', language='language'),
}


def load_checkpoint() -> dict[str, Any]:
    if CHECKPOINT_PATH.exists():
        try:
            return json.loads(CHECKPOINT_PATH.read_text())
        except Exception:
            print('Checkpoint is unreadable; refusing to overwrite it.', flush=True)
            raise
    return {'social': {}, 'satp': {}}


def save_checkpoint(state: dict[str, Any]) -> None:
    CHECKPOINT_PATH.parent.mkdir(parents=True, exist_ok=True)
    tmp = CHECKPOINT_PATH.with_suffix('.tmp')
    tmp.write_text(json.dumps(state, ensure_ascii=False, default=str))
    os.replace(tmp, CHECKPOINT_PATH)


def get_active_satp_dsn() -> str:
    if os.environ.get('SATP_DB_DSN'):
        return os.environ['SATP_DB_DSN']
    for env_path in glob.glob('/proc/[0-9]*/environ'):
        pid = env_path.split('/')[2]
        try:
            cmd = Path(f'/proc/{pid}/cmdline').read_bytes().replace(b'\0', b' ').decode(errors='ignore')
            if 'run_satp_tracked.py' not in cmd:
                continue
            values = {}
            for item in Path(env_path).read_bytes().split(b'\0'):
                if b'=' in item:
                    k, v = item.split(b'=', 1)
                    values[k.decode(errors='ignore')] = v.decode(errors='ignore')
            dsn = values.get('SATP_DB_DSN') or values.get('AUDIT_DB_DSN')
            if dsn:
                return dsn
        except (OSError, PermissionError):
            continue
    raise RuntimeError('Could not obtain the active SATP DB connection from its running process.')


def os_client():
    env = dotenv_values(PIPELINE_ENV_PATH)
    url = env.get('OPENSEARCH_URL', 'https://10.10.180.241:9200').rstrip('/')
    password = env.get('OPENSEARCH_PASSWORD')
    if not password:
        raise RuntimeError('OPENSEARCH_PASSWORD is not configured in the pipeline environment.')
    session = requests.Session()
    session.auth = (env.get('OPENSEARCH_USER', 'admin'), password)
    session.verify = False
    session.headers.update({'Content-Type': 'application/json'})
    return url, session, env


def social_connection():
    env = dotenv_values(SOCIAL_ENV_PATH)
    return psycopg2.connect(
        host=env['PG_HOST'], port=int(env.get('PG_PORT', '5432')),
        dbname=env['PG_DBNAME'], user=env['PG_USER'], password=env['PG_PASSWORD'],
        connect_timeout=15, application_name='social_satp_opensearch_backfill',
    )


def endpoint_config(env: dict[str, str | None]) -> tuple[str, str]:
    base = env.get('EMBEDDING_URL')
    model = env.get('EMBEDDING_MODEL') or 'bge-m3'
    if not base:
        raise RuntimeError('EMBEDDING_URL is not configured in the social environment.')
    return base, model


def current_doc_ids(url: str, session: requests.Session, index: str) -> set[str]:
    response = session.post(
        f'{url}/{index}/_search?scroll=2m',
        json={'size': 10000, '_source': False, 'sort': ['_doc'], 'query': {'match_all': {}}},
        timeout=90,
    )
    response.raise_for_status()
    data = response.json()
    scroll_id = data.get('_scroll_id')
    hits = data.get('hits', {}).get('hits', [])
    result = {hit['_id'] for hit in hits}
    print(f'{index}: loaded {len(result):,} existing IDs', flush=True)
    try:
        while hits and scroll_id:
            response = session.post(f'{url}/_search/scroll', json={'scroll': '2m', 'scroll_id': scroll_id}, timeout=90)
            response.raise_for_status()
            data = response.json()
            scroll_id = data.get('_scroll_id', scroll_id)
            hits = data.get('hits', {}).get('hits', [])
            result.update(hit['_id'] for hit in hits)
            if len(result) % 100000 < len(hits):
                print(f'{index}: scanned {len(result):,} IDs', flush=True)
    finally:
        if scroll_id:
            try:
                session.delete(f'{url}/_search/scroll', json={'scroll_id': [scroll_id]}, timeout=15)
            except requests.RequestException:
                pass
    print(f'{index}: existing ID scan complete ({len(result):,})', flush=True)
    return result


def resource_guard(url: str, session: requests.Session) -> None:
    global GUARD_CALLS
    GUARD_CALLS += 1
    if GUARD_CALLS != 1 and GUARD_CALLS % 20:
        return
    r = session.get(f'{url}/_plugins/_knn/stats', timeout=20)
    r.raise_for_status()
    data = r.json()
    if data.get('circuit_breaker_triggered'):
        raise RuntimeError('KNN circuit breaker is triggered; stopping before more writes.')
    for node in data.get('nodes', {}).values():
        pct = float(node.get('graph_memory_usage_percentage') or 0)
        if node.get('cache_capacity_reached') or pct >= 70:
            raise RuntimeError(f'KNN graph cache safety stop: usage={pct:.1f}%, capacity_reached={node.get("cache_capacity_reached")}')
    r = session.get(f'{url}/_nodes/stats/jvm?filter_path=nodes.*.jvm.mem.heap_used_percent', timeout=20)
    r.raise_for_status()
    nodes = r.json().get('nodes', {}).values()
    heap = max((int(n.get('jvm', {}).get('mem', {}).get('heap_used_percent', 0)) for n in nodes), default=0)
    if heap >= 80:
        raise RuntimeError(f'JVM heap safety stop: max heap used={heap}%')


def embed(texts: list[str], endpoint: str, model: str, session: requests.Session) -> list[list[float]]:
    response = session.post(endpoint, json={'model': model, 'input': [text[:8000] for text in texts]}, timeout=180)
    response.raise_for_status()
    data = response.json().get('data', [])
    data.sort(key=lambda item: item.get('index', 0))
    vectors = [item.get('embedding') for item in data]
    if len(vectors) != len(texts) or any(not isinstance(v, list) or len(v) != DIMENSION for v in vectors):
        raise RuntimeError(f'Embedding response mismatch: expected {len(texts)} vectors of {DIMENSION} dimensions; received {len(vectors)}')
    return vectors


def vector_from_db(value: Any) -> list[float] | None:
    if value is None:
        return None
    try:
        vector = json.loads(value) if isinstance(value, str) else value
        if isinstance(vector, list) and len(vector) == DIMENSION:
            return vector
    except (ValueError, TypeError):
        return None
    return None


def normalized_text(row: dict[str, Any], cols: list[str], sep: str) -> str:
    parts = []
    for col in cols:
        translated = row.get(f'translated_{col}')
        value = translated if translated is not None and str(translated).strip() else row.get(col)
        if value is not None and str(value).strip():
            parts.append(str(value))
    return ' '.join(sep.join(parts).split())


def as_iso(value: Any) -> Any:
    if isinstance(value, (datetime, date)):
        return value.isoformat()
    if isinstance(value, (int, float)) and value > 1_000_000_000:
        seconds = value / 1000 if value > 100_000_000_000 else value
        try:
            return datetime.fromtimestamp(seconds, timezone.utc).isoformat()
        except (OverflowError, OSError, ValueError):
            return str(value)
    return value


def parse_hashtags(value: Any) -> list[str] | None:
    if value is None:
        return None
    if isinstance(value, str):
        try:
            parsed = json.loads(value)
            if isinstance(parsed, list):
                value = parsed
            else:
                value = [value]
        except ValueError:
            value = re.split(r'[,\s]+', value.strip())
    if isinstance(value, (list, tuple, set)):
        return [str(item).lstrip('#') for item in value if item is not None and str(item).strip()]
    return [str(value)]


def as_long(value: Any) -> int | None:
    if value is None or isinstance(value, bool):
        return None
    try:
        return int(float(value))
    except (ValueError, TypeError, OverflowError):
        return None


def build_social_doc(table: str, row: dict[str, Any], embedding: list[float], text: str) -> tuple[str, dict[str, Any]]:
    spec = SOCIAL[table]
    pk = str(row[spec['pk']])
    doc_id = f'{table}:{pk}'
    doc: dict[str, Any] = {
        'table': table, 'pk': pk, 'platform': spec['platform'], 'text': text,
        'embedding': embedding,
        'timestamp_is_estimated': bool(spec.get('estimated', False)),
    }
    ts = spec.get('timestamp')
    timestamp = row.get(ts) if ts else None
    if timestamp is None:
        for col in ('posted_at','timestamp','created_at','published_at','video_published_at','published_date','posted_time','create_time_local','collected_at','collected_time','scraped_at'):
            if row.get(col) is not None:
                timestamp = row[col]
                if col in ('collected_at','collected_time','scraped_at'):
                    doc['timestamp_is_estimated'] = True
                break
    if timestamp is not None:
        doc['timestamp'] = as_iso(timestamp)
    if spec.get('precision'):
        doc['timestamp_precision'] = spec['precision']
    url = row.get(spec['url']) if spec.get('url') else None
    if spec.get('url_from_video') and row.get('video_id'):
        url = f'https://www.youtube.com/watch?v={row["video_id"]}'
    if url:
        doc['url'] = str(url)
    if spec.get('author') and row.get(spec['author']) is not None:
        doc['author'] = str(row[spec['author']])
    if spec.get('verified') and row.get(spec['verified']) is not None:
        doc['is_verified'] = bool(row[spec['verified']])
    if spec.get('language') and row.get(spec['language']) is not None:
        doc['language'] = str(row[spec['language']])
    if spec.get('hashtags'):
        tags = parse_hashtags(row.get(spec['hashtags']))
        if tags:
            doc['hashtags'] = tags
    if spec.get('importance') and row.get(spec['importance']) is not None:
        try:
            doc['importance_score'] = float(row[spec['importance']])
        except (ValueError, TypeError):
            pass
    engagement = {}
    for normalized, col in spec.get('engagement', {}).items():
        value = as_long(row.get(col))
        if value is not None:
            engagement[normalized] = value
    if engagement:
        doc['engagement'] = engagement
    return doc_id, doc


def write_bulk(url: str, session: requests.Session, index: str, docs: list[tuple[str, dict[str, Any]]]) -> int:
    if not docs:
        return 0
    pending = list(docs)
    for attempt in range(7):
        lines = []
        for doc_id, source in pending:
            lines.append(json.dumps({'index': {'_index': index, '_id': doc_id}}, ensure_ascii=False))
            lines.append(json.dumps(source, ensure_ascii=False, default=str, separators=(',', ':')))
        body = ('\n'.join(lines) + '\n').encode('utf-8')
        response = session.post(f'{url}/_bulk?refresh=false', data=body, headers={'Content-Type':'application/x-ndjson'}, timeout=180)
        if response.status_code in (429, 502, 503, 504):
            time.sleep(min(60, 2 ** attempt))
            continue
        if response.status_code >= 400:
            raise RuntimeError(f'OpenSearch bulk HTTP {response.status_code}: {response.text[:2000]}')
        result = response.json()
        failed = []
        errors = []
        for entry, doc in zip(result.get('items', []), pending):
            status = entry.get('index', {}).get('status', 500)
            if status >= 300:
                if status in (429, 502, 503, 504):
                    failed.append(doc)
                else:
                    errors.append(entry['index'].get('error'))
        if errors:
            raise RuntimeError(f'OpenSearch bulk item failure: {json.dumps(errors[:2], default=str)[:1000]}')
        if not failed:
            return len(pending)
        pending = failed
        time.sleep(min(60, 2 ** attempt))
    raise RuntimeError(f'OpenSearch bulk retry limit exceeded; remaining={len(pending)}')


def load_satp_module():
    spec = importlib.util.spec_from_file_location('satp_index_sync', SATP_SYNC_PATH)
    module = importlib.util.module_from_spec(spec)
    assert spec and spec.loader
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


def cast_pk(value: Any, sample: Any) -> Any:
    if value is None:
        return None
    if isinstance(sample, int):
        return int(value)
    return str(value)


def process_social(conn, url, os_session, embed_session, endpoint, model, ids, checkpoint, dry_run=False):
    summary = {}
    for table, cfg in SOCIAL.items():
        state = checkpoint['social'].get(table, {})
        if state.get('complete') and not dry_run:
            continue
        pkcol = cfg['pk']
        last_pk = None if dry_run else state.get('last_pk')
        with conn.cursor() as meta_cur:
            meta_cur.execute("SELECT column_name FROM information_schema.columns WHERE table_schema='public' AND table_name=%s", (table,))
            available = {item[0] for item in meta_cur.fetchall()}
        requested = [pkcol, *cfg['text']]
        requested.extend(f'translated_{col}' for col in cfg['text'])
        requested.extend(['posted_at','timestamp','created_at','published_at','video_published_at','published_date','posted_time','create_time_local','collected_at','collected_time','scraped_at','video_id'])
        for key in ('timestamp','url','author','keyword','verified','hashtags','language','importance'):
            if cfg.get(key):
                requested.append(cfg[key])
        requested.extend(cfg.get('engagement', {}).values())
        selected = list(dict.fromkeys(col for col in requested if col in available))
        select_cols = ', '.join(f'"{col}"' for col in selected)
        select = f'SELECT {select_cols} FROM public."{table}"'
        params = []
        if last_pk is not None:
            select += f' WHERE "{pkcol}" > %s'
            params.append(last_pk)
        select += f' ORDER BY "{pkcol}"'
        cursor_name = 'social_' + re.sub(r'\W+', '_', table)
        scanned = added = no_text = no_vector = 0
        with conn.cursor(name=cursor_name, cursor_factory=psycopg2.extras.RealDictCursor) as cur:
            cur.itersize = DB_FETCH_SIZE
            cur.execute(select, params)
            while True:
                rows = cur.fetchmany(DB_FETCH_SIZE)
                if not rows:
                    break
                pending = []
                missing_rows = []
                for raw in rows:
                    row = dict(raw)
                    scanned += 1
                    text = normalized_text(row, cfg['text'], cfg.get('sep', ' '))
                    if not text:
                        no_text += 1
                        continue
                    pk = str(row[pkcol])
                    doc_id = f'{table}:{pk}'
                    if doc_id in ids:
                        continue
                    missing_rows.append((doc_id, row, text))
                if dry_run:
                    added += len(missing_rows)
                    continue
                vector_by_pk = {}
                if missing_rows and table not in SOCIAL_WITHOUT_VECTOR_COLUMN:
                    keys = [row[pkcol] for _, row, _ in missing_rows]
                    with conn.cursor() as vector_cur:
                        vector_cur.execute(f'SELECT "{pkcol}", embedding::text FROM public."{table}" WHERE "{pkcol}" = ANY(%s)', (keys,))
                        vector_by_pk = {str(pk): value for pk, value in vector_cur.fetchall()}
                pending = []
                for doc_id, row, text in missing_rows:
                    vector = vector_from_db(vector_by_pk.get(str(row[pkcol])))
                    if vector is None:
                        no_vector += 1
                    pending.append((doc_id, row, text, vector))
                missing_texts = [item[2][:8000] for item in pending if item[3] is None]
                vectors = []
                for start in range(0, len(missing_texts), EMBED_BATCH_SIZE):
                    vectors.extend(embed(missing_texts[start:start+EMBED_BATCH_SIZE], endpoint, model, embed_session))
                vector_iter = iter(vectors)
                bulk = []
                for doc_id, row, text, vector in pending:
                    if vector is None:
                        vector = next(vector_iter)
                    final_id, doc = build_social_doc(table, row, vector, text)
                    bulk.append((final_id, doc))
                for start in range(0, len(bulk), INDEX_BATCH_SIZE):
                    batch = bulk[start:start+INDEX_BATCH_SIZE]
                    resource_guard(url, os_session)
                    wrote = write_bulk(url, os_session, SOCIAL_INDEX, batch)
                    added += wrote
                    ids.update(doc_id for doc_id, _ in batch)
                    time.sleep(PAUSE_BETWEEN_BULKS_S)
                checkpoint['social'][table] = {'last_pk': rows[-1][pkcol], 'complete': False}
                save_checkpoint(checkpoint)
                if scanned and scanned % 50000 < len(rows):
                    print(f'SOCIAL {table}: scanned={scanned:,}, added={added:,}, no_text={no_text:,}, generated_vectors={no_vector:,}', flush=True)
                if dry_run:
                    checkpoint['social'][table] = {'last_pk': rows[-1][pkcol], 'complete': False}
        if not dry_run:
            checkpoint['social'][table] = {'complete': True}
            save_checkpoint(checkpoint)
        summary[table] = {'scanned': scanned, 'added': added, 'empty_text': no_text, 'generated_vectors': no_vector}
        print(f'SOCIAL {table}: scanned={scanned:,}, added={added:,}, empty_text={no_text:,}, generated_vectors={no_vector:,}', flush=True)
    return summary


def process_satp(conn, url, os_session, embed_session, endpoint, model, ids, checkpoint, dry_run=False):
    module = load_satp_module()
    summary = {}
    for table_spec in module.TABLES:
        table = table_spec.table
        state = checkpoint['satp'].get(table, {})
        if state.get('complete') and not dry_run:
            continue
        last_pk = None if dry_run else state.get('last_pk')
        pkcol = table_spec.id_col
        sql = f'SELECT * FROM raw."{table}"'
        params = []
        if last_pk is not None:
            sql += f' WHERE "{pkcol}" > %s'
            params.append(last_pk)
        sql += f' ORDER BY "{pkcol}"'
        scanned = added = empty = 0
        with conn.cursor(name='satp_' + table, cursor_factory=psycopg2.extras.RealDictCursor) as cur:
            cur.itersize = DB_FETCH_SIZE
            cur.execute(sql, params)
            while True:
                rows = cur.fetchmany(DB_FETCH_SIZE)
                if not rows:
                    break
                pending = []
                for raw in rows:
                    row = dict(raw)
                    scanned += 1
                    doc_id, doc, text = module.build_document(table_spec, row)
                    # The live index predates the current transformer naming for this
                    # table; preserve its established IDs/type to avoid duplicating 206 docs.
                    if table == 'satp_second_sight_articles':
                        doc_id = f'second_sight_article-{row[pkcol]}'
                        doc['doc_type'] = 'second_sight_article'
                    if not text:
                        empty += 1
                        continue
                    if doc_id in ids:
                        continue
                    pending.append((doc_id, doc, text))
                if not dry_run and pending:
                    vectors = []
                    for start in range(0, len(pending), EMBED_BATCH_SIZE):
                        vectors.extend(embed([item[2][:8000] for item in pending[start:start+EMBED_BATCH_SIZE]], endpoint, model, embed_session))
                    bulk = []
                    ingested = datetime.now(timezone.utc).isoformat()
                    for (doc_id, doc, text), vector in zip(pending, vectors):
                        doc.update({
                            'source_table': table,
                            'ingested_at': ingested,
                            'embedding': vector,
                            'embedding_model': model,
                            'embedding_skipped': False,
                            'embedding_truncated': len(text) > 8000,
                            'ingest_version': '1.0.0',
                        })
                        bulk.append((doc_id, doc))
                    for start in range(0, len(bulk), INDEX_BATCH_SIZE):
                        batch = bulk[start:start+INDEX_BATCH_SIZE]
                        resource_guard(url, os_session)
                        added += write_bulk(url, os_session, SATP_INDEX, batch)
                        ids.update(doc_id for doc_id, _ in batch)
                        time.sleep(PAUSE_BETWEEN_BULKS_S)
                elif dry_run:
                    added += len(pending)
                if not dry_run:
                    checkpoint['satp'][table] = {'last_pk': rows[-1][pkcol], 'complete': False}
                    save_checkpoint(checkpoint)
        if not dry_run:
            checkpoint['satp'][table] = {'complete': True}
            save_checkpoint(checkpoint)
        summary[table] = {'scanned': scanned, 'added': added, 'empty_text': empty}
        print(f'SATP {table}: scanned={scanned:,}, added={added:,}, empty_text={empty:,}', flush=True)
    return summary


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--dry-run', action='store_true', help='count missing IDs without writing or generating embeddings')
    parser.add_argument('--restart-scan', action='store_true', help='ignore completed-table checkpoints and rescan all source IDs')
    args = parser.parse_args()
    checkpoint = load_checkpoint()
    if args.restart_scan:
        checkpoint = {'social': {}, 'satp': {}}
    url, os_session, os_env = os_client()
    source_env = dotenv_values(SOCIAL_ENV_PATH)
    endpoint, model = endpoint_config(source_env)
    embed_session = requests.Session()
    social_ids = current_doc_ids(url, os_session, SOCIAL_INDEX)
    satp_ids = current_doc_ids(url, os_session, SATP_INDEX)
    resource_guard(url, os_session)
    print(f'OpenSearch={urlparse(url).hostname}, embed_model={model}, dry_run={args.dry_run}', flush=True)
    print(f'Existing docs: social={len(social_ids):,}, SATP={len(satp_ids):,}', flush=True)
    social_conn = social_connection()
    satp_conn = psycopg2.connect(get_active_satp_dsn(), connect_timeout=15, application_name='social_satp_opensearch_backfill')
    try:
        social = process_social(social_conn, url, os_session, embed_session, endpoint, model, social_ids, checkpoint, args.dry_run)
        satp = process_satp(satp_conn, url, os_session, embed_session, endpoint, model, satp_ids, checkpoint, args.dry_run)
        print('RUN_SUMMARY ' + json.dumps({'social': social, 'satp': satp}, default=str), flush=True)
    finally:
        social_conn.close()
        satp_conn.close()
        os_session.close()
        embed_session.close()


if __name__ == '__main__':
    main()
