// Copies human labels into the `human_labels` schema of the shared PostgreSQL database, so the labels live in a queryable,
// centrally backed-up place for training.
//
// The local file (labels.sqlite) is still written first and stays the working copy: a label is never lost if the database is
// unreachable, and the copy simply catches up later. This module is the only place that writes to PostgreSQL. It uses its own
// small connection, touches only the `human_labels` schema, and runs only the fixed statements below (nothing built from user text).
import pg from 'pg';
import { cfg } from './config.js';

const log = (...a) => console.log(new Date().toISOString(), ...a);

const DDL = [
  'CREATE SCHEMA IF NOT EXISTS human_labels',
  `CREATE TABLE IF NOT EXISTS human_labels.review_items(
     ref text PRIMARY KEY, kind text NOT NULL, platform text, author text, url text, lang text, posted_at text,
     text text NOT NULL, created_at timestamptz NOT NULL)`,
  `CREATE TABLE IF NOT EXISTS human_labels.review_events(
     source_event_id bigint PRIMARY KEY, ref text NOT NULL REFERENCES human_labels.review_items(ref),
     reviewer_id text NOT NULL, reviewer_name text NOT NULL, created_at timestamptz NOT NULL,
     skipped boolean NOT NULL DEFAULT false, skip_reason text,
     verdict text, confidence text, nothing_to_check boolean NOT NULL DEFAULT false, note text,
     claim_spans jsonb NOT NULL DEFAULT '[]', prop_spans jsonb NOT NULL DEFAULT '[]')`,
  "ALTER TABLE human_labels.review_events ADD COLUMN IF NOT EXISTS match_judgments jsonb NOT NULL DEFAULT '[]'",
  "ALTER TABLE human_labels.review_events ADD COLUMN IF NOT EXISTS suggestions_meta jsonb NOT NULL DEFAULT '{}'",
  'CREATE INDEX IF NOT EXISTS review_events_ref ON human_labels.review_events(ref)',
  'CREATE INDEX IF NOT EXISTS review_events_verdict ON human_labels.review_events(verdict)',
  `CREATE OR REPLACE FUNCTION human_labels.refuse_change() RETURNS trigger LANGUAGE plpgsql AS
     $$ BEGIN RAISE EXCEPTION 'human_labels is append-only'; END $$`,
  'DROP TRIGGER IF EXISTS events_no_change ON human_labels.review_events',
  `CREATE TRIGGER events_no_change BEFORE UPDATE OR DELETE ON human_labels.review_events
     FOR EACH ROW EXECUTE FUNCTION human_labels.refuse_change()`,
  'DROP TRIGGER IF EXISTS items_no_change ON human_labels.review_items',
  `CREATE TRIGGER items_no_change BEFORE UPDATE OR DELETE ON human_labels.review_items
     FOR EACH ROW EXECUTE FUNCTION human_labels.refuse_change()`,
];

const INS_ITEM = `INSERT INTO human_labels.review_items(ref, kind, platform, author, url, lang, posted_at, text, created_at)
  VALUES($1,$2,$3,$4,$5,$6,$7,$8,$9::timestamptz) ON CONFLICT (ref) DO NOTHING`;
const INS_EVENT = `INSERT INTO human_labels.review_events(source_event_id, ref, reviewer_id, reviewer_name, created_at, skipped, skip_reason,
    verdict, confidence, nothing_to_check, note, claim_spans, prop_spans, match_judgments, suggestions_meta)
  VALUES($1,$2,$3,$4,$5::timestamptz,($6::int)::boolean,$7,$8,$9,($10::int)::boolean,$11,$12::jsonb,$13::jsonb,$14::jsonb,$15::jsonb) ON CONFLICT (source_event_id) DO NOTHING`;

export class LabelSink {
  constructor(labelsDb, { enabled = cfg.labelsToPg } = {}) {
    this.db = labelsDb; this.enabled = enabled;
    this.pool = null; this.ready = false; this.busy = false; this.timer = null; this.stopped = false;
    this.status = { enabled, ready: false, copied: 0, lastOkAt: null, error: null };
  }

  connect() {
    if (this.pool) return this.pool;
    const c = cfg.db.factcheck;
    if (!c?.host || !c.user || !c.password) throw new Error('labels database is not configured');
    this.pool = new pg.Pool({ ...c, max: 1, connectionTimeoutMillis: 10000, idleTimeoutMillis: 30000,
      options: '-c statement_timeout=20000 -c idle_in_transaction_session_timeout=30000', application_name: 'evidence-desk-labels' });
    this.pool.on('error', () => { /* idle connection errors must not crash the process */ });
    return this.pool;
  }

  start() {
    if (!this.enabled || this.timer) return;
    const tick = async () => {
      if (this.stopped) return;
      await this.sync();
      if (!this.stopped) this.timer = setTimeout(tick, 60000);
    };
    this.timer = setTimeout(tick, 5000);
  }
  stop() { this.stopped = true; clearTimeout(this.timer); }

  /** Called right after a label is saved so the copy happens within seconds. */
  kick() { if (this.enabled && !this.stopped) setTimeout(() => this.sync(), 500); }

  async sync() {
    if (!this.enabled || this.busy || this.stopped) return;
    this.busy = true;
    const st = this.status;
    try {
      const p = this.connect();
      if (!this.ready) { for (const sql of DDL) await p.query(sql); this.ready = true; st.ready = true; }
      const top = Number((await p.query('SELECT coalesce(max(source_event_id), 0) AS m FROM human_labels.review_events')).rows[0].m);
      let after = Math.max(top, cfg.labelsToPgAfterId), copied = 0;
      for (;;) {
        const evs = this.db.prepare('SELECT * FROM review_events WHERE id > ? ORDER BY id LIMIT 200').all(after);
        if (!evs.length) break;
        const client = await p.connect();
        try {
          await client.query('BEGIN');
          for (const ref of new Set(evs.map((e) => e.ref))) {
            const it = this.db.prepare('SELECT * FROM review_items WHERE ref = ?').get(ref);
            if (it) await client.query(INS_ITEM, [it.ref, it.kind, it.platform, it.author, it.url, it.lang, it.posted_at, it.text, it.created_at]);
          }
          for (const e of evs) {
            await client.query(INS_EVENT, [e.id, e.ref, e.reviewer_id, e.reviewer_name, e.created_at, e.skipped, e.skip_reason,
              e.verdict, e.confidence, e.nothing_to_check, e.note, e.claim_spans, e.prop_spans, e.match_judgments || '[]', e.suggestions_meta || '{}']);
          }
          await client.query('COMMIT');
        } catch (err) { try { await client.query('ROLLBACK'); } catch { /* connection gone */ } throw err; } finally { client.release(); }
        after = evs[evs.length - 1].id; copied += evs.length;
      }
      st.copied += copied; st.error = null; st.lastOkAt = new Date().toISOString();
      if (copied) log(`labels: ${copied} copied to the shared database`);
    } catch (e) {
      let m = String(e.message || e);
      if (cfg.db.factcheck?.password) m = m.split(cfg.db.factcheck.password).join('***');
      st.error = m.slice(0, 200); log('labels copy failed:', st.error);
    } finally { this.busy = false; }
  }

  async close() { try { await this.pool?.end(); } catch { /* already closed */ } }
}
