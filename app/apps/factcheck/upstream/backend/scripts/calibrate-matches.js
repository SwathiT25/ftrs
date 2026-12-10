// Reads the reviewers' match judgments (local labels.sqlite, read-only) and prints recommended match bands next to the current ones.
// It changes nothing: copy the numbers into RR_BANDS in src/match.js yourself once there are enough labels.
//   node scripts/calibrate-matches.js [--json]
import path from 'node:path';
import Database from 'better-sqlite3';
import { cfg } from '../src/config.js';
import { RR_BANDS } from '../src/match.js';
import { calibrate, MIN_PER_KIND } from '../src/calibrate.js';
import { ASSUMED } from '../src/insights.js';

const db = new Database(path.join(cfg.dataDir, 'labels.sqlite'), { readonly: true });
const cols = db.prepare('PRAGMA table_info(review_events)').all().map((c) => c.name);
const rows = [];
if (cols.includes('match_judgments')) {
  const latest = 'id IN (SELECT max(id) FROM review_events GROUP BY ref, reviewer_id) AND skipped = 0';
  for (const e of db.prepare(`SELECT ref, reviewer_id, match_judgments FROM review_events WHERE ${latest}`).iterate()) {
    for (const j of JSON.parse(e.match_judgments || '[]')) rows.push({ ref: e.ref, reviewer: e.reviewer_id, ...j });
  }
}
const res = calibrate(rows);
if (process.argv.includes('--json')) { console.log(JSON.stringify({ current: RR_BANDS, ...res }, null, 2)); process.exit(0); }

console.log(`Judgments read: ${rows.length}  (needs ${MIN_PER_KIND}+ per kind before the numbers mean much)`);
console.log(`Matches judged by more than one reviewer: ${res.matchesJudgedByMoreThanOne}; reviewers split with no majority: ${res.disagreements}\n`);
for (const [kind, r] of Object.entries(res.kinds)) {
  const cur = kind === 'post' ? { veryClose: '-', close: ASSUMED.similarRerank, related: '-' } : RR_BANDS[kind === 'factcheck' ? 'fc' : 'news'];
  console.log(`${kind === 'factcheck' ? 'Fact-checks' : kind === 'post' ? 'Similar posts (the spread card)' : 'News'}: ${r.n} judged (same ${r.same}, topic ${r.topic}, unrelated ${r.unrelated})${r.enough ? '' : '  [too few: treat as a hint]'}`);
  if (r.note) { console.log(`  ${r.note}\n`); continue; }
  console.log('                 current   recommended');
  console.log(`  Very close     ${String(cur.veryClose).padEnd(9)} ${r.veryClose ?? 'not enough clear matches yet'}`);
  console.log(`  Close          ${String(cur.close).padEnd(9)} ${r.close}   (precision ${r.closePrecision}, recall ${r.closeRecall})`);
  console.log(`  Related        ${String(cur.related).padEnd(9)} ${r.related}\n`);
}
