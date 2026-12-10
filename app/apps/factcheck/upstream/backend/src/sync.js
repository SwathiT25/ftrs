// Background copy of the source databases into the local cache, plus the queue that sends new texts to the semantic service.
// Everything is read-only against the sources, sequential, and in small batches. A failure is logged and retried next cycle.
import { cfg } from './config.js';
import { select } from './pg.js';
import { getState, setState } from './store.js';
import * as semantic from './semantic.js';
import {
  FC_COLUMNS, mapFactcheck, fcEmbedText, SOCIAL, socialSql, mapPost, NEWS_SQL, NEWS_FIRST, NEWS_PAGE, mapNews, newsEmbedText,
} from './sources.js';

const log = (...a) => console.log(new Date().toISOString(), ...a);
const sleep = (ms) => new Promise((r) => setTimeout(r, ms));

export class Syncer {
  constructor(db, catalog) {
    this.db = db; this.cat = catalog;
    this.status = { factchecks: {}, feed: {}, news: {}, embedding: {} };
    this.timers = [];
    this.stopped = false;
    this.cycle = { feed: 0 };
    this.embedBusy = false;
    this.lastIdCheck = {};
  }

  start() {
    const c = cfg.sync;
    const loop = (name, fn, everyMin, firstDelayMs) => {
      const run = async () => {
        if (this.stopped) return;
        const t0 = Date.now();
        try { await fn(); this.status[name].lastOkAt = new Date().toISOString(); this.status[name].error = null; }
        catch (e) { this.status[name].error = String(e.message || e).slice(0, 200); log(`${name} sync failed:`, this.status[name].error); }
        this.status[name].lastSecs = Math.round((Date.now() - t0) / 100) / 10;
        if (!this.stopped) this.timers.push(setTimeout(run, everyMin * 60000));
      };
      this.timers.push(setTimeout(run, firstDelayMs));
    };
    loop('factchecks', () => this.syncFactchecks(), c.factcheckEveryMin, 500);
    loop('feed', () => this.syncFeed(), c.feedEveryMin, 3000);
    loop('news', () => this.syncNews(), c.newsEveryMin, 6000);
    const embedTick = async () => {
      if (this.stopped) return;
      await this.embedAll().catch((e) => log('embed failed:', String(e.message || e).slice(0, 160)));
      if (!this.stopped) this.timers.push(setTimeout(embedTick, 20000));
    };
    this.timers.push(setTimeout(embedTick, 15000));
  }

  stop() { this.stopped = true; this.timers.forEach(clearTimeout); }

  // ---- fact-checks ----------------------------------------------------------------------------------------------------

  async syncFactchecks() {
    const wm = getState(this.db, 'fc_watermark');                 // updated_at as text from the source
    const wmId = getState(this.db, 'fc_watermark_id', '');
    const st = this.status.factchecks;
    if (wm) {
      const head = (await select('factcheck', 'SELECT count(*)::int AS n, max(updated_at)::text AS m FROM fact_checks'))[0];
      st.sourceRows = head.n;
      if (head.m && head.m <= wm) return;                          // nothing changed since the last pass
    }
    let lastTs = wm || '1970-01-01 00:00:00', lastId = wm ? wmId : '', total = 0;
    for (;;) {
      const rows = await select('factcheck',
        `SELECT ${FC_COLUMNS} FROM fact_checks WHERE (updated_at, id) > ($1::timestamp, $2) ORDER BY updated_at, id LIMIT 3000`, [lastTs, lastId]);
      if (!rows.length) break;
      const mapped = rows.map((r) => mapFactcheck(r)).filter(Boolean);
      if (mapped.length) this.cat.upsertFactchecks(mapped);
      total += mapped.length;
      const last = rows[rows.length - 1];
      lastTs = last.updated_txt; lastId = String(last.id);
      setState(this.db, 'fc_watermark', lastTs); setState(this.db, 'fc_watermark_id', lastId);
      st.loaded = (st.loaded || 0) + mapped.length;
      if (rows.length < 3000) break;
      await sleep(100);
    }
    if (total) log(`fact-checks: ${total} rows synced`);
    st.rows = this.db.prepare('SELECT count(*) AS n FROM factchecks').get().n;
  }

  // ---- social feed ----------------------------------------------------------------------------------------------------

  async syncFeed() {
    const c = cfg.sync;
    this.cycle.feed++;
    const now = Date.now();
    const wide = this.cycle.feed % 12 === 1;                        // every hour: re-read the last 3 days for late rows
    const st = this.status.feed;
    st.tables = st.tables || {};
    if (!getState(this.db, 'fix_fb_tz_v1')) {   // facebook_posts times were stored 5.5 h ahead before the correction: re-read them
      this.db.prepare("DELETE FROM feed WHERE source_table = 'facebook_posts'").run();
      this.db.prepare("DELETE FROM sync_state WHERE k = 'feed_wm:facebook_posts'").run();
      setState(this.db, 'fix_fb_tz_v1', '1');
    }
    const syncedAt = new Date().toISOString();
    for (const table of Object.keys(SOCIAL)) {
      if (this.stopped) return;
      const wm = getState(this.db, `feed_wm:${table}`);
      const full = now - c.feedDays * 86400000;
      const lo = !wm ? new Date(full) : wide ? new Date(Math.max(full, now - 3 * 86400000)) : new Date(Math.max(full, new Date(wm).getTime() - 6 * 3600000));
      try {
        let kt = null, kid = null, n = 0, newest = wm ? new Date(wm) : null;
        const sql = socialSql(SOCIAL[table], false).replace('{table}', table);
        const sqlPage = socialSql(SOCIAL[table], true).replace('{table}', table);
        while (n < c.feedCapPerTable) {
          const rows = kt === null ? await select('social', sql, [lo, 1000]) : await select('social', sqlPage, [lo, kt, kid, 1000]);
          if (!rows.length) break;
          const mapped = rows.map((r) => mapPost(table, r, syncedAt)).filter(Boolean);
          if (mapped.length) this.cat.upsertFeed(mapped);
          n += rows.length;
          const last = rows[rows.length - 1];
          if (!newest || rows[0].ts > newest) newest = rows[0].ts;
          kt = last.ts; kid = last.sid;
          if (rows.length < 1000) break;
          await sleep(150);
        }
        if (newest) setState(this.db, `feed_wm:${table}`, newest.toISOString());
        st.tables[table] = { ok: true, read: n };
      } catch (e) {
        st.tables[table] = { ok: false, error: String(e.message || e).slice(0, 140) };
      }
      await sleep(200);
    }
    const cutoff = new Date(now - (c.feedDays + 2) * 86400000).toISOString();
    this.cat.pruneFeed(cutoff);
    if (cfg.insights) {   // posts older than the embedding window leave the vector index and are not counted as missing
      const since = new Date(now - cfg.feedEmbedDays * 86400000);
      await semantic.prune('feed', Math.floor(since.getTime() / 1000));
      this.db.prepare('UPDATE feed SET emb = 2 WHERE COALESCE(emb, 0) <> 2 AND posted_at < ?').run(since.toISOString());
    }
    st.rows = this.db.prepare('SELECT count(*) AS n FROM feed').get().n;
    st.newest = this.db.prepare('SELECT max(posted_at) AS m FROM feed').get().m;
  }

  // ---- trusted news --------------------------------------------------------------------------------------------------

  async syncNews() {
    const c = cfg.sync;
    const st = this.status.news;
    const now = Date.now();
    // a publication date from the future cannot be right: fall back to the date collected
    this.db.prepare("UPDATE news SET published_at = NULL, date_basis = 'scraped' WHERE published_at > ?").run(new Date(now + 12 * 3600000).toISOString());
    const wm = getState(this.db, 'news_wm');
    // the first pass after the window was widened reads the whole archive once; later passes only re-read the latest half hour
    const backfilled = getState(this.db, 'news_backfill_v1');
    const lo = new Date(wm && backfilled ? Math.max(now - c.newsDays * 86400000, new Date(wm).getTime() - 30 * 60000) : now - c.newsDays * 86400000);
    let kt = null, kid = null, n = 0, added = 0, newest = wm ? new Date(wm) : null;
    while (n < c.newsCap) {
      const rows = kt === null ? await select('news', NEWS_SQL + NEWS_FIRST, [lo, 2000]) : await select('news', NEWS_SQL + NEWS_PAGE, [lo, kt, kid, 2000]);
      if (!rows.length) break;
      const mapped = rows.map((r) => mapNews(r)).filter(Boolean);
      if (mapped.length) added += this.cat.upsertNews(mapped);
      n += rows.length;
      const last = rows[rows.length - 1];
      if (!newest || rows[0].ts > newest) newest = rows[0].ts;
      kt = last.ts; kid = last.sid;
      if (rows.length < 2000) break;
      await sleep(150);
    }
    if (newest) setState(this.db, 'news_wm', newest.toISOString());
    if (!backfilled) setState(this.db, 'news_backfill_v1', '1');
    const cutoff = new Date(now - c.newsDays * 86400000);
    const dropped = this.cat.pruneNews(cutoff.toISOString());
    if (dropped) await semantic.prune('news', Math.floor(cutoff.getTime() / 1000));
    if (added) log(`news: ${added} new articles (${dropped} aged out)`);
    st.rows = this.db.prepare('SELECT count(*) AS n FROM news').get().n;
    st.newest = this.db.prepare('SELECT max(COALESCE(published_at, scraped_at)) AS m FROM news').get().m;
  }

  // ---- embeddings ----------------------------------------------------------------------------------------------------

  /** Send rows that have no vector yet to the semantic service, a small batch at a time (keeps live searches responsive). */
  async embedAll() {
    if (this.embedBusy) return;
    this.embedBusy = true;
    try {
      const sem = await semantic.status();
      if (!sem) { this.status.embedding.available = false; return; }
      this.status.embedding.available = true;
      await this.reconcile('factchecks', 'factchecks', sem);
      if (cfg.insights) await this.reconcile('feed', 'feed', sem);
      await this.reconcile('news', 'news', sem);
      await this.embedTable('factchecks', 'factchecks', 'SELECT id, claim, claim_en, title, title_en, published FROM factchecks WHERE emb = 0 ORDER BY published DESC LIMIT 64',
        (r) => ({ id: r.id, text: fcEmbedText(r), ts: r.published ? Math.floor(Date.parse(r.published) / 1000) : 0 }));
      if (cfg.insights) {   // recent posts first and before the long news back-fill: they are few and the newest matter most
        const since = new Date(Date.now() - cfg.feedEmbedDays * 86400000).toISOString();
        await this.embedTable('feed', 'feed', `SELECT id, title, text, posted_at FROM feed WHERE emb = 0 AND posted_at >= '${since}' ORDER BY posted_at DESC LIMIT 64`,
          (r) => ({ id: r.id, text: `${r.title ? r.title + '. ' : ''}${r.text || ''}`.trim().slice(0, 1500), ts: Math.floor(Date.parse(r.posted_at) / 1000) }));
      }
      await this.embedTable('news', 'news', 'SELECT id, title, excerpt, scraped_at FROM news WHERE emb = 0 ORDER BY scraped_at DESC LIMIT 64',
        (r) => ({ id: r.id, text: newsEmbedText(r), ts: Math.floor(Date.parse(r.scraped_at) / 1000) }));
    } finally { this.embedBusy = false; }
  }

  /** If the service lost vectors (file removed), mark rows as not embedded again so they are re-sent. */
  async reconcile(table, collection, sem) {
    const have = sem.collections?.[collection] ?? 0;
    const claimed = this.db.prepare(`SELECT count(*) AS n FROM ${table} WHERE emb = 1`).get().n;
    if (claimed > 0 && have < claimed * 0.98) {
      log(`${collection}: service has ${have} vectors but ${claimed} were sent; re-sending`);
      this.db.prepare(`UPDATE ${table} SET emb = 0`).run();
      return;
    }
    // A smaller gap (a batch lost between the service's saves, or one that timed out half-way) is found by comparing ids,
    // at most every 10 minutes, and only the missing rows are re-sent.
    if (claimed > have && Date.now() - (this.lastIdCheck[table] || 0) > 600000) {
      this.lastIdCheck[table] = Date.now();
      const stored = await semantic.ids(collection);
      if (!stored) return;
      const set = new Set(stored);
      const lost = this.db.prepare(`SELECT id FROM ${table} WHERE emb = 1`).all().filter((r) => !set.has(String(r.id)));
      if (!lost.length) return;
      const reset = this.db.prepare(`UPDATE ${table} SET emb = 0 WHERE id = ?`);
      this.db.transaction(() => { for (const r of lost) reset.run(r.id); })();
      log(`${collection}: ${lost.length} rows were marked embedded but have no vector; re-sending`);
    }
  }

  async embedTable(table, collection, selectSql, toDoc) {
    const st = this.status.embedding[table] = this.status.embedding[table] || {};
    const mark = this.db.prepare(`UPDATE ${table} SET emb = 1 WHERE id = ?`);
    const skip = this.db.prepare(`UPDATE ${table} SET emb = 2 WHERE id = ?`);
    const start = Date.now();
    while (!this.stopped && Date.now() - start < 120000) {
      const t0 = Date.now();
      const rows = this.db.prepare(selectSql).all();
      if (!rows.length) break;
      const t1 = Date.now();
      const docs = rows.map(toDoc).filter((d) => d.text && d.text.length >= 25 && !/^untitled\.?\s*$/i.test(d.text));
      const res = docs.length ? await semantic.upsert(collection, docs) : { added: 0 };
      if (!res) { st.error = 'semantic service unavailable'; return; }
      st.error = null;
      const t2 = Date.now();
      // rows with no usable text are marked 2 ("nothing to embed") so they are not counted as missing
      const usable = new Set(docs.map((d) => String(d.id)));
      this.db.transaction(() => { for (const r of rows) (usable.has(String(r.id)) ? mark : skip).run(r.id); })();
      st.ms = { select: t1 - t0, upsert: t2 - t1, mark: Date.now() - t2, added: res.added };
      await sleep(30);
    }
    st.done = this.db.prepare(`SELECT count(*) AS n FROM ${table} WHERE emb = 1`).get().n;
    st.total = this.db.prepare(`SELECT count(*) AS n FROM ${table} WHERE COALESCE(emb, 0) <> 2`).get().n;
  }
}
