// Local stores. `evidence.sqlite` is a rebuildable cache of the source databases; `labels.sqlite` holds the human labels
// (append-only) and must be backed up.
import fs from 'node:fs';
import path from 'node:path';
import Database from 'better-sqlite3';
import { cfg } from './config.js';
import { feedDupKey, hashtagsOf } from './text.js';

export function openDb(file, schema) {
  fs.mkdirSync(path.dirname(file), { recursive: true });
  const db = new Database(file);
  db.pragma('journal_mode = WAL');
  db.pragma('synchronous = NORMAL');
  db.pragma('busy_timeout = 5000');
  db.exec(schema);
  return db;
}

const EVIDENCE_SCHEMA = `
CREATE TABLE IF NOT EXISTS factchecks(
  id TEXT PRIMARY KEY, org TEXT, site TEXT, channel TEXT, country TEXT, tier TEXT, url TEXT, lang TEXT,
  title TEXT, claim TEXT, title_en TEXT, claim_en TEXT,
  rating TEXT, rating_raw TEXT, rating_basis TEXT, summary TEXT, body TEXT,
  published TEXT, claim_date TEXT, image TEXT, updated_at TEXT,
  dupkey TEXT, canon INTEGER DEFAULT 1, emb INTEGER DEFAULT 0);
CREATE INDEX IF NOT EXISTS fc_pub ON factchecks(published);
CREATE INDEX IF NOT EXISTS fc_rating ON factchecks(rating);
CREATE INDEX IF NOT EXISTS fc_org ON factchecks(org);
CREATE INDEX IF NOT EXISTS fc_lang ON factchecks(lang);
CREATE INDEX IF NOT EXISTS fc_country ON factchecks(country);
CREATE INDEX IF NOT EXISTS fc_dup ON factchecks(dupkey);
CREATE INDEX IF NOT EXISTS fc_emb ON factchecks(emb);
CREATE INDEX IF NOT EXISTS fc_emb_pub ON factchecks(emb, published);

CREATE TABLE IF NOT EXISTS feed(
  id TEXT PRIMARY KEY, platform TEXT, source_table TEXT, source_id TEXT, author TEXT, title TEXT, text TEXT, url TEXT,
  lang TEXT, posted_at TEXT, engagement INTEGER, synced_at TEXT);
CREATE INDEX IF NOT EXISTS feed_time ON feed(posted_at);
CREATE INDEX IF NOT EXISTS feed_plat ON feed(platform, posted_at);

CREATE TABLE IF NOT EXISTS news(
  id TEXT PRIMARY KEY, domain TEXT, url TEXT, title TEXT, excerpt TEXT, published_at TEXT, scraped_at TEXT,
  date_basis TEXT, country TEXT, lang TEXT, emb INTEGER DEFAULT 0);
CREATE INDEX IF NOT EXISTS news_when ON news(scraped_at);
CREATE INDEX IF NOT EXISTS news_emb ON news(emb);
CREATE INDEX IF NOT EXISTS news_emb_when ON news(emb, scraped_at);

CREATE TABLE IF NOT EXISTS sync_state(k TEXT PRIMARY KEY, v TEXT);
`;

const LABEL_SCHEMA = `
CREATE TABLE IF NOT EXISTS review_items(
  ref TEXT PRIMARY KEY, kind TEXT NOT NULL, platform TEXT, author TEXT, url TEXT, lang TEXT, posted_at TEXT,
  text TEXT NOT NULL, created_at TEXT NOT NULL);

CREATE TABLE IF NOT EXISTS review_events(
  id INTEGER PRIMARY KEY AUTOINCREMENT, ref TEXT NOT NULL REFERENCES review_items(ref),
  reviewer_id TEXT NOT NULL, reviewer_name TEXT NOT NULL, created_at TEXT NOT NULL,
  skipped INTEGER NOT NULL DEFAULT 0, skip_reason TEXT,
  verdict TEXT, confidence TEXT, nothing_to_check INTEGER NOT NULL DEFAULT 0, note TEXT,
  claim_spans TEXT NOT NULL DEFAULT '[]', prop_spans TEXT NOT NULL DEFAULT '[]');
CREATE INDEX IF NOT EXISTS ev_ref ON review_events(ref);
CREATE INDEX IF NOT EXISTS ev_rev ON review_events(reviewer_id, ref);

CREATE TABLE IF NOT EXISTS reviewers(
  reviewer_id TEXT PRIMARY KEY, username TEXT NOT NULL, full_name TEXT NOT NULL DEFAULT '', role TEXT NOT NULL DEFAULT 'user',
  first_seen TEXT NOT NULL, last_seen TEXT NOT NULL, logins INTEGER NOT NULL DEFAULT 0);
CREATE TABLE IF NOT EXISTS reviewer_activity(
  reviewer_id TEXT NOT NULL, minute TEXT NOT NULL, page TEXT, PRIMARY KEY(reviewer_id, minute)) WITHOUT ROWID;

CREATE TRIGGER IF NOT EXISTS ev_no_update BEFORE UPDATE ON review_events BEGIN SELECT RAISE(ABORT, 'review_events is append-only'); END;
CREATE TRIGGER IF NOT EXISTS ev_no_delete BEFORE DELETE ON review_events BEGIN SELECT RAISE(ABORT, 'review_events is append-only'); END;
CREATE TRIGGER IF NOT EXISTS it_no_update BEFORE UPDATE OF text, ref ON review_items BEGIN SELECT RAISE(ABORT, 'review text is immutable'); END;
`;

export function openEvidence(dir = cfg.dataDir) {
  const db = openDb(path.join(dir, 'evidence.sqlite'), EVIDENCE_SCHEMA);
  // recent posts get meaning vectors too (EDUI_INSIGHTS), so similar posts can be found; 0 = not sent yet, 1 = sent, 2 = nothing to embed
  if (cfg.insights && !db.prepare('PRAGMA table_info(feed)').all().some((c) => c.name === 'emb')) {
    db.exec('ALTER TABLE feed ADD COLUMN emb INTEGER DEFAULT 0; CREATE INDEX IF NOT EXISTS feed_emb ON feed(emb, posted_at)');
  }
  if (!db.prepare('PRAGMA table_info(feed)').all().some((c) => c.name === 'dupkey')) {
    // Older rows: the same post stored many times (Instagram: about 97% of the rows). Keep the oldest copy of each, once.
    db.exec(`ALTER TABLE feed ADD COLUMN dupkey TEXT;
      UPDATE feed SET dupkey = platform || '|' || coalesce(author, '') || '|' || coalesce(posted_at, '') || '|' || substr(coalesce(text, ''), 1, 80);
      DELETE FROM feed WHERE rowid NOT IN (SELECT min(rowid) FROM feed GROUP BY dupkey);
      CREATE INDEX IF NOT EXISTS feed_dup ON feed(dupkey);`);
  }
  // version 2 of the key (Facebook and Instagram by author + exact time, text compared without links): recompute once and drop the copies it reveals
  const kv = db.prepare("SELECT v FROM sync_state WHERE k = 'feed_dupkey_v'").get();
  if (kv?.v !== '2') {
    const upd = db.prepare('UPDATE feed SET dupkey = ? WHERE rowid = ?');
    const all = db.prepare('SELECT rowid AS rid, platform, author, posted_at, substr(text, 1, 600) AS text FROM feed').all();
    db.transaction(() => {
      for (const r of all) upd.run(feedDupKey(r), r.rid);
      db.exec('DELETE FROM feed WHERE rowid NOT IN (SELECT min(rowid) FROM feed GROUP BY dupkey)');
      db.prepare("INSERT OR REPLACE INTO sync_state(k, v) VALUES('feed_dupkey_v', '2')").run();
    })();
  }
  if (cfg.insights) {
    // hashtags of every post we hold, for the hashtag card and the pattern detector (EDUI_INSIGHTS=0 leaves this out)
    db.exec('CREATE TABLE IF NOT EXISTS feed_tags(post_id TEXT NOT NULL, tag TEXT NOT NULL, PRIMARY KEY (post_id, tag)) WITHOUT ROWID; CREATE INDEX IF NOT EXISTS feed_tags_tag ON feed_tags(tag)');
    if (db.prepare("SELECT v FROM sync_state WHERE k = 'feed_tags_v'").get()?.v !== '1') {
      const ins = db.prepare('INSERT OR IGNORE INTO feed_tags(post_id, tag) VALUES(?, ?)');
      const all = db.prepare("SELECT id, text FROM feed WHERE text LIKE '%#%'").all();
      db.transaction(() => {
        db.exec('DELETE FROM feed_tags');
        for (const r of all) for (const t of hashtagsOf(r.text)) ins.run(r.id, t);
        db.prepare("INSERT OR REPLACE INTO sync_state(k, v) VALUES('feed_tags_v', '1')").run();
      })();
    }
    db.exec('DELETE FROM feed_tags WHERE post_id NOT IN (SELECT id FROM feed)');
  }
  if (!db.prepare('PRAGMA table_info(feed)').all().some((c) => c.name === 'text_en')) db.exec('ALTER TABLE feed ADD COLUMN text_en TEXT');   // the source's English translation, when it has one
  return db;
}
export function openLabels(dir = cfg.dataDir) {
  const db = openDb(path.join(dir, 'labels.sqlite'), LABEL_SCHEMA);
  // reviewers' judgments of the matches the app showed (same claim / same topic / unrelated); added after the first release
  if (!db.prepare('PRAGMA table_info(review_events)').all().some((c) => c.name === 'match_judgments')) {
    db.exec("ALTER TABLE review_events ADD COLUMN match_judgments TEXT NOT NULL DEFAULT '[]'");
  }
  // what the reviewer did with the model suggestions they were shown (accepted / rejected / ignored), and whether the item was blind
  if (!db.prepare('PRAGMA table_info(review_events)').all().some((c) => c.name === 'suggestions_meta')) {
    db.exec("ALTER TABLE review_events ADD COLUMN suggestions_meta TEXT NOT NULL DEFAULT '{}'");
  }
  return db;
}

export function getState(db, k, d = null) {
  const r = db.prepare('SELECT v FROM sync_state WHERE k = ?').get(k);
  return r ? r.v : d;
}
export function setState(db, k, v) {
  db.prepare('INSERT INTO sync_state(k, v) VALUES(?, ?) ON CONFLICT(k) DO UPDATE SET v = excluded.v').run(k, String(v));
}
