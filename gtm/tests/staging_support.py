"""Throwaway committed schemas for staging_db tests. Names always start with tmc_stage_ and are dropped on exit;
the production schema `tmc` is never referenced here."""

import contextlib
import random
import secrets
import threading
import time

import psycopg
from psycopg.rows import dict_row

from tmc import schema as tmc_schema
from tmc.classify import input_identity as ii
from tmc.ingest import freshness as fr
from tmc.ingest import source_plane as sp
from tmc.schema_v5 import seed_legacy_config

from config.settings import MODEL_VERSION as MODEL  # noqa: E402  (tests use the real model version string)
ST = "scraped_articles_trusted"


@contextlib.contextmanager
def throwaway_schema(dsn):
    name = f"tmc_stage_t{secrets.token_hex(4)}"
    assert name.startswith("tmc_stage_") and name != "tmc"
    conn = psycopg.connect(dsn, row_factory=dict_row)
    try:
        tmc_schema.apply(conn, name)
        seed_legacy_config(conn, name, MODEL)
        conn.commit()
        yield name
    finally:
        conn.rollback()
        with psycopg.connect(dsn, autocommit=True) as c:
            c.execute(f"DROP SCHEMA IF EXISTS {name} CASCADE")
        conn.close()


def make_source(conn, s, name="src_trusted"):
    """a table shaped like raw.scraped_articles_trusted (the columns the code reads)"""
    conn.execute(f"""CREATE TABLE {s}.{name} (
        id BIGINT PRIMARY KEY, article_title TEXT, article_content TEXT, other TEXT,
        created_at TIMESTAMP DEFAULT now(), updated_at TIMESTAMP, scraped_at TIMESTAMP DEFAULT now())""")
    conn.commit()


def spec_for(s, name="src_trusted"):
    return dict(table=f"{s}.{name}", id="id", title="article_title", content="article_content",
                version="coalesce({a}.updated_at, {a}.created_at, {a}.scraped_at)")


def new_run(conn, s):
    return conn.execute(f"INSERT INTO {s}.run_log (stage) VALUES ('test') RETURNING run_id").fetchone()["run_id"]


def insert_label(conn, s, run_id, article_id, content_hash, source_table="scraped_articles_trusted", **over):
    row = dict(source_table=source_table, article_id=article_id, model_version=MODEL, url=f"http://x/{article_id}",
               content_hash=content_hash, run_id=run_id, category_id="D01.T01.C01", topic_id="D01.T01", domain_id="D01",
               subtopic_id="D01.T01.C01.S01", category_confidence=0.9, category_margin=0.5, subtopic_confidence=0.8,
               top3='[{"id":"D01.T01.C01","p":0.9}]', embedding_source="opensearch", taxonomy_version="v4.1",
               gate_version_at_run="g0-uncalibrated")
    row.update(over)
    conn.execute(f"INSERT INTO {s}.article_label ({','.join(row)}) VALUES ({','.join(['%s'] * len(row))})", list(row.values()))


def register_config(conn, s, cid="cfg-test", role="active"):
    conn.execute(f"INSERT INTO {s}.inference_config (config_id, model_version, spec) VALUES (%s, %s, '{{}}'::jsonb) ON CONFLICT DO NOTHING", (cid, MODEL))
    conn.execute(f"INSERT INTO {s}.inference_config_state (model_version, config_id, role, decided_by) VALUES (%s, %s, %s, 'test')", (MODEL, cid, role))
    conn.commit()


class World:
    """a source table, labels and an in-memory oracle of what the source currently holds"""

    def __init__(self, dsn, s, n=4200, fingerprinted_every=2, pad="", config_id="cfg-test"):
        self.dsn, self.s, self.spec = dsn, s, spec_for(s)
        self.conn = psycopg.connect(dsn, row_factory=dict_row)
        self.w = psycopg.connect(dsn, row_factory=dict_row, autocommit=True)
        make_source(self.conn, s)
        self.config_id = config_id
        register_config(self.conn, s, config_id)
        self.state, self.label = {}, {}
        run = new_run(self.conn, s)
        rows = []
        for i in range(1, n + 1):
            t, c = f"title {i}", f"content of article {i} " + "x" * (i % 17) + pad
            self.state[i] = (t, c)
            rows.append((i, t, c, "o"))
            if i % fingerprinted_every == 0:
                insert_label(self.conn, s, run, i, sp.body_hash(c), classification_input_hash=ii.classification_input_hash(t, c),
                             inference_config_id=config_id, embedding_provenance='{"source": "test"}')
                self.label[i] = ("fp", ii.classification_input_hash(t, c))
            else:
                insert_label(self.conn, s, run, i, sp.body_hash(c))
                self.label[i] = ("legacy", sp.body_hash(c))
        with self.conn.cursor() as cur:
            cur.executemany(f"INSERT INTO {s}.src_trusted (id, article_title, article_content, other) VALUES (%s, %s, %s, %s)", rows)
        self.conn.commit()
        self.orig = dict(self.state)

    def close(self):
        self.conn.close()
        self.w.close()

    # ---- source mutations (committed through the autocommit connection)
    def set(self, i, title=None, content=None):
        t, c = self.state[i]
        t, c = (title if title is not None else t), (content if content is not None else c)
        self.w.execute(f"UPDATE {self.s}.src_trusted SET article_title = %s, article_content = %s WHERE id = %s", (t, c, i))
        self.state[i] = (t, c)

    def delete(self, i):
        self.w.execute(f"DELETE FROM {self.s}.src_trusted WHERE id = %s", (i,))
        self.state[i] = None

    def undelete(self, i, t, c):
        self.w.execute(f"INSERT INTO {self.s}.src_trusted (id, article_title, article_content, other) VALUES (%s, %s, %s, 'o')", (i, t, c))
        self.state[i] = (t, c)

    def reconcile(self, **kw):
        return fr.reconcile(self.conn, self.s, ST, spec=self.spec, **kw)

    # ---- the oracle: which labelled articles SHOULD be eligible, computed from the model state only
    def oracle_eligible(self):
        out = set()
        for i, (kind, h) in self.label.items():
            cur = self.state.get(i)
            if cur is None:
                continue
            t, c = cur
            ok = (sp.body_hash(c) == h) if kind == "legacy" else (ii.classification_input_hash(t, c) == h)
            if ok:
                out.add(i)
        return out

    def view_eligible(self):
        rows = self.conn.execute(f"SELECT article_id FROM {self.s}.v_article_label_current WHERE source_table = %s", (ST,)).fetchall()
        self.conn.rollback()
        return {r["article_id"] for r in rows}

    def observations(self):
        r = self.conn.execute(f"SELECT count(*) AS n FROM {self.s}.article_content_version").fetchone()["n"]
        self.conn.rollback()
        return r

    def digest_changed(self):
        """True if a fresh candidate scan finds any window whose digest differs from the stored one"""
        self.conn.rollback()
        self.conn.isolation_level = psycopg.IsolationLevel.REPEATABLE_READ
        with self.conn.cursor() as cur:
            cand, _, _ = fr.candidate_windows(cur, self.s, ST, self.spec)
        self.conn.rollback()
        return cand


