import { feedDupKey, hashtagsOf } from './text.js';
// The local evidence catalog: SQLite rows plus the in-memory keyword indexes built from them.
import { BM25 } from './bm25.js';
import { fcSearchText, newsSearchText } from './sources.js';

const FC_COLS = ['id', 'org', 'site', 'channel', 'country', 'tier', 'url', 'lang', 'title', 'claim', 'title_en', 'claim_en', 'rating', 'rating_raw',
  'rating_basis', 'summary', 'body', 'published', 'claim_date', 'image', 'updated_at', 'dupkey'];
const NEWS_COLS = ['id', 'domain', 'url', 'title', 'excerpt', 'published_at', 'scraped_at', 'date_basis', 'country', 'lang'];

export class Catalog {
  constructor(db) {
    this.tagIns = db.prepare("SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'feed_tags'").get() ? db.prepare('INSERT OR IGNORE INTO feed_tags(post_id, tag) VALUES(?, ?)') : null;
    this.db = db;
    this.fc = new BM25();
    this.news = new BM25();
    this.stmts = {
      fcUpsert: db.prepare(`INSERT INTO factchecks(${FC_COLS.join(',')}, canon, emb) VALUES(${FC_COLS.map((c) => '@' + c).join(',')}, 1, 0)
        ON CONFLICT(id) DO UPDATE SET ${FC_COLS.filter((c) => c !== 'id').map((c) => `${c}=excluded.${c}`).join(',')}`),
      fcGet: db.prepare('SELECT * FROM factchecks WHERE id = ?'),
      fcCanon: db.prepare(`UPDATE factchecks SET canon = CASE WHEN id = (
          SELECT f2.id FROM factchecks f2 WHERE f2.dupkey = ? ORDER BY (f2.rating_basis = 'fact_checker') DESC, (f2.channel = 'web') DESC, (f2.published IS NULL), f2.published DESC, f2.id LIMIT 1)
        THEN 1 ELSE 0 END WHERE dupkey = ?`),
      fcAlso: db.prepare('SELECT id, org, channel, url, rating FROM factchecks WHERE dupkey = ? AND id <> ? ORDER BY published DESC LIMIT 6'),
      newsUpsert: db.prepare(`INSERT OR IGNORE INTO news(${NEWS_COLS.join(',')}, emb) VALUES(${NEWS_COLS.map((c) => '@' + c).join(',')}, 0)`),
      newsGet: db.prepare('SELECT * FROM news WHERE id = ?'),
      feedByDup: db.prepare('SELECT id FROM feed WHERE dupkey = ? LIMIT 1'),
      feedTouch: db.prepare('UPDATE feed SET engagement = COALESCE(@engagement, engagement), text_en = COALESCE(@text_en, text_en), synced_at = @synced_at WHERE id = @id'),
      feedUpsert: db.prepare(`INSERT INTO feed(id, platform, source_table, source_id, author, title, text, url, lang, posted_at, engagement, synced_at, text_en, dupkey)
        VALUES(@id, @platform, @source_table, @source_id, @author, @title, @text, @url, @lang, @posted_at, @engagement, @synced_at, @text_en, @dupkey)
        ON CONFLICT(id) DO UPDATE SET engagement = excluded.engagement, synced_at = excluded.synced_at, text_en = COALESCE(excluded.text_en, feed.text_en)`),
    };
  }

  loadIndexes() {
    this.fc.reset(); this.news.reset();
    for (const r of this.db.prepare('SELECT id, title, claim, title_en, claim_en FROM factchecks').iterate()) this.fc.add(r.id, fcSearchText(r));
    for (const r of this.db.prepare('SELECT id, title, excerpt, scraped_at FROM news').iterate()) this.news.add(r.id, newsSearchText(r), Math.floor(Date.parse(r.scraped_at) / 1000));
  }

  upsertFactchecks(rows) {
    const touched = new Set();
    this.db.transaction(() => {
      for (const r of rows) {
        const old = this.stmts.fcGet.get(r.id);
        if (old) touched.add(old.dupkey);
        this.stmts.fcUpsert.run(r);
        touched.add(r.dupkey);
      }
      for (const k of touched) if (k) this.stmts.fcCanon.run(k, k);
    })();
    for (const r of rows) this.fc.add(r.id, fcSearchText(r));
  }

  upsertNews(rows) {
    const fresh = [];
    this.db.transaction(() => { for (const r of rows) if (this.stmts.newsUpsert.run(r).changes) fresh.push(r); })();
    for (const r of fresh) this.news.add(r.id, newsSearchText(r), Math.floor(Date.parse(r.scraped_at) / 1000));
    return fresh.length;
  }

  upsertFeed(rows) {
    this.db.transaction(() => {
      for (const r of rows) {
        const row = { text_en: null, ...r }, dupkey = feedDupKey(row);
        const have = this.stmts.feedByDup.get(dupkey);
        if (have && have.id !== row.id) this.stmts.feedTouch.run({ id: have.id, engagement: row.engagement ?? null, text_en: row.text_en, synced_at: row.synced_at });   // another copy of a post we already hold
        else { this.stmts.feedUpsert.run({ ...row, dupkey }); if (this.tagIns) for (const t of hashtagsOf(row.text)) this.tagIns.run(row.id, t); }
      }
    })();
  }

  pruneNews(cutoffIso) {
    const ids = this.db.prepare('SELECT id FROM news WHERE scraped_at < ?').all(cutoffIso).map((r) => r.id);
    if (!ids.length) return 0;
    this.db.transaction(() => { const d = this.db.prepare('DELETE FROM news WHERE id = ?'); for (const id of ids) d.run(id); })();
    for (const id of ids) this.news.remove(id);
    this.news.compactIfNeeded((id) => { const r = this.stmts.newsGet.get(id); return r ? newsSearchText(r) : ''; });
    return ids.length;
  }

  pruneFeed(cutoffIso) {
    if (this.tagIns) this.db.prepare('DELETE FROM feed_tags WHERE post_id IN (SELECT id FROM feed WHERE posted_at < ?)').run(cutoffIso);
    return this.db.prepare('DELETE FROM feed WHERE posted_at < ?').run(cutoffIso).changes;
  }

  factcheck(id) { return this.stmts.fcGet.get(id) || null; }
  newsItem(id) { return this.stmts.newsGet.get(id) || null; }
  /** When the trusted-news archive begins (earliest article collected), or null while it is empty. */
  newsStart() { return this.db.prepare('SELECT min(scraped_at) AS m FROM news').get().m || null; }
  also(dupkey, id) { return dupkey ? this.stmts.fcAlso.all(dupkey, id) : []; }
}
