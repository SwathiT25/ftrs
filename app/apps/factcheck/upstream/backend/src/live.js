// On-demand reads of social posts older than the local cache. Read-only, one short query per platform table,
// limited to a date range of at most a month so a person waiting never triggers a full-table scan.
import { cfg } from './config.js';
import { selectT } from './pg.js';
import { SOCIAL, socialRangeSql, socialByIdSql, mapPost } from './sources.js';

const tablesFor = (platforms) => Object.keys(SOCIAL).filter((t) => !platforms.length || platforms.includes(SOCIAL[t].platform));

/** Posts in [from, to) from the source database, merged newest first: { items, hasMore }. */
export async function liveFeed({ from, to, platforms = [], q = '', page = 1, size = 20 }) {
  const need = page * size;
  const syncedAt = new Date().toISOString();
  const text = q ? '%' + q.replace(/([%_\\])/g, '\\$1') + '%' : null;   // LIKE wildcards in the search words are literal
  const all = [];
  let failed = 0;
  for (const table of tablesFor(platforms)) {
    try {
      const sql = socialRangeSql(SOCIAL[table], !!text, Math.min(need + 1, 400)).replace('{table}', table);
      const rows = await selectT('social', sql, text ? [from, to, text] : [from, to], cfg.sync.liveQueryMs);
      for (const r of rows) { const p = mapPost(table, r, syncedAt); if (p) all.push(p); }
    } catch { failed++; }
  }
  all.sort((a, b) => (a.posted_at < b.posted_at ? 1 : a.posted_at > b.posted_at ? -1 : 0));
  return { items: all.slice((page - 1) * size, page * size), hasMore: all.length > need, failedTables: failed };
}

/** A single post by our id ("<table>:<source id>"), or null. */
export async function livePost(id) {
  const m = /^([a-z_]+):(.{1,160})$/.exec(String(id || ''));
  if (!m || !SOCIAL[m[1]]) return null;
  try {
    const rows = await selectT('social', socialByIdSql(SOCIAL[m[1]]).replace('{table}', m[1]), [m[2]], cfg.sync.liveQueryMs);
    return rows.length ? mapPost(m[1], rows[0], new Date().toISOString()) : null;
  } catch { return null; }
}
