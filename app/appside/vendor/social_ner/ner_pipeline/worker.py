"""
The worker: polls each enabled table for rows that are pending (entities IS NULL), have text, and
are ready (English, or translated, or the translation grace period expired); runs NER; writes
{"entities": [...]} back.

Safe to run several replicas: rows are claimed with FOR UPDATE SKIP LOCKED and the UPDATE only
touches rows that are still pending, so nothing is processed or overwritten twice.

Nothing is ever skipped permanently: a row that is not ready yet is simply not selected (or is
deferred for a few minutes) and is picked up by a later poll.
"""
import logging
import signal
import time

from psycopg2.extras import Json

from . import config as C
from .db import RETRYABLE, connect
from .extract import pick_source, postprocess, prep, should_wait_for_translation
from .handles import add_handles

log = logging.getLogger("ner.worker")
DEFER_SECONDS = 300  # how long a "mixed-script English post still waiting for its translation" is set aside


class Worker:
    def __init__(self, settings, model, use_since=True):
        self.s, self.model, self.use_since = settings, model, use_since
        self.conn = None
        self.stop = False
        self.bad = {}       # table -> {id: True} ids that crashed the model this run (retried after restart)
        self.deferred = {}  # table -> {id: retry_after_epoch}

    # ------------------------------------------------------------------ plumbing
    def _conn(self):
        if self.conn is None or self.conn.closed:
            self.conn = connect()
        return self.conn

    def _drop_conn(self):
        try:
            if self.conn is not None:
                self.conn.close()
        except Exception:
            pass
        self.conn = None

    def install_signal_handlers(self):
        def _stop(*_):
            log.info("stop requested - finishing the current batch")
            self.stop = True
        signal.signal(signal.SIGINT, _stop)
        signal.signal(signal.SIGTERM, _stop)

    def tables(self):
        names = self.s.tables
        return [C.BY_NAME[n] for n in names] if names else [t for t in C.TABLES if t.enabled]

    def _skip_ids(self, t):
        now = time.time()
        d = self.deferred.setdefault(t.table, {})
        for k in [k for k, v in d.items() if v <= now]:
            del d[k]
        return sorted(set(self.bad.get(t.table, {})) | set(d))

    def _params(self, t):
        return {"since": self.s.since, "grace": self.s.grace_minutes, "limit": self.s.fetch_rows,
                "skip": self._skip_ids(t)}

    # ------------------------------------------------------------------ inference
    def _source(self, row):
        _id, lang, text, tr = row[:4]
        return prep(pick_source(lang, text, tr)[0])

    def _infer(self, t, rows):
        """-> list of (id, entities | None). None = this row crashed the model."""
        srcs = [self._source(r) for r in rows]
        try:
            raws = self.model.extract(srcs)
            pairs = list(zip(rows, srcs, raws))
        except Exception:
            log.exception("%s: batch failed, retrying row by row", t.table)
            pairs = []
            for r, s in zip(rows, srcs):
                try:
                    pairs.append((r, s, self.model.extract([s])[0]))
                except Exception:
                    log.error("%s: row %s crashed the model - skipped until restart", t.table, r[0])
                    pairs.append((r, s, None))
        out = []
        for row, src, raw in pairs:
            id_, lang, text, tr = row[:4]
            if raw is None:
                self.bad.setdefault(t.table, {})[str(id_)] = True
                out.append((id_, None))
                continue
            ents = postprocess(src, raw) if src.strip() else []
            if self.s.add_handles:
                ents = add_handles(ents, text or tr or "")
            out.append((id_, ents))
        return out

    # ------------------------------------------------------------------ one batch
    def process_batch(self, t, dry_run=False):
        """Claim up to fetch_rows pending rows of table t, extract, write. Returns rows claimed."""
        conn = self._conn()
        try:
            with conn.cursor() as cur:
                cur.execute(C.build_select(t, use_since=self.use_since, use_grace=self.s.grace_minutes > 0),
                            self._params(t))
                rows = cur.fetchall()
                if not rows:
                    conn.rollback()
                    return 0
                # a post labelled English but mostly non-Latin should use its translation: wait for it
                # until the grace period has expired (age_ok = row[4])
                ready, wait = [], []
                for r in rows:
                    (wait if should_wait_for_translation(r[1], r[2], r[3]) and not r[4] else ready).append(r)
                if wait:
                    until = time.time() + DEFER_SECONDS
                    for r in wait:
                        self.deferred.setdefault(t.table, {})[str(r[0])] = until
                    log.debug("%s: %d row(s) waiting for translation", t.table, len(wait))
                results = self._infer(t, ready) if ready else []
                if dry_run:
                    for id_, ents in results:
                        top = sorted(ents or [], key=lambda e: -e["score"])[:5]
                        print(f"[dry-run] {t.table} {id_}: {[(e['entity'], e['entity_type'], e['score']) for e in top]}")
                    conn.rollback()
                    return len(rows)
                upd = C.build_update(t)
                for id_, ents in results:
                    if ents is not None:
                        cur.execute(upd, (Json({"entities": ents}), id_))
            conn.commit()
            return len(rows)
        except Exception:
            try:
                conn.rollback()
            except Exception:
                pass
            raise

    # ------------------------------------------------------------------ loops
    def run_once(self, dry_run=False, limit_rows=0):
        """Drain every table once. Returns {table: rows_processed}."""
        counts = {}
        for t in self.tables():
            n = 0
            while not self.stop:
                try:
                    got = self.process_batch(t, dry_run=dry_run)
                except RETRYABLE as e:
                    log.warning("%s: database error (%s) - will retry next cycle", t.table, str(e).strip()[:100])
                    self._drop_conn()
                    time.sleep(self.s.poll_seconds)
                    break
                n += got
                if got < self.s.fetch_rows or dry_run or (limit_rows and n >= limit_rows):
                    break
            if n:
                log.info("%s: %d rows processed", t.table, n)
            counts[t.table] = n
        return counts

    def run_forever(self):
        log.info("worker started: %d tables, since=%s, grace=%sm, poll=%ss",
                 len(self.tables()), self.s.since, self.s.grace_minutes, self.s.poll_seconds)
        while not self.stop:
            total = sum(self.run_once().values())
            if total == 0 and not self.stop:
                for _ in range(self.s.poll_seconds):
                    if self.stop:
                        break
                    time.sleep(1)
        self._drop_conn()
        log.info("worker stopped")

    # ------------------------------------------------------------------ read-only reports
    def status(self):
        """Pending rows per table (normal backlog, includes rows still waiting for translation)."""
        out = {}
        conn = self._conn()
        for t in self.tables():
            with conn.cursor() as cur:
                cur.execute(C.build_count(t, use_since=self.use_since, use_grace=self.s.grace_minutes > 0),
                            {**self._params(t), "skip": []})
                out[t.table] = cur.fetchone()[0]
            conn.rollback()
        return out

    def audit(self, older_than_minutes):
        """Rows that SHOULD have entities by now: pending, have text, older than the threshold.
        Anything > 0 means something is stuck (worker down, crashing row, translation never arrives
        with grace=0, NER_SINCE set too late...)."""
        out = {}
        conn = self._conn()
        for t in self.tables():
            with conn.cursor() as cur:
                cur.execute(C.build_audit(t, use_since=self.use_since),
                            {"since": self.s.since, "older": older_than_minutes})
                out[t.table] = cur.fetchone()[0]
            conn.rollback()
        return out
