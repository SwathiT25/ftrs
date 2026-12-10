import { cfg } from './config.js';
import { openEvidence, openLabels } from './store.js';
import { Auth } from './auth.js';
import path from 'node:path';
import { Catalog } from './catalog.js';
import { Reviews } from './review.js';
import { Syncer } from './sync.js';
import { buildApp } from './app.js';
import { closeAll } from './pg.js';
import { livePost } from './live.js';
import { LabelSink } from './labelsink.js';
import { Suggester } from './suggest.js';
import { Insights } from './insights.js';
import { ChatChecks } from './chatcheck.js';

const log = (...a) => console.log(new Date().toISOString(), ...a);

const db = openEvidence();
const labels = openLabels();
const cat = new Catalog(db);
const t0 = Date.now();
cat.loadIndexes();
log(`indexes loaded: ${cat.fc.size} fact-checks, ${cat.news.size} news articles in ${Date.now() - t0} ms`);

const reviews = new Reviews(labels, db, livePost);
const syncer = new Syncer(db, cat);
const sink = new LabelSink(labels);
const saveLabel = reviews.save.bind(reviews);
reviews.save = async (...a) => { const r = await saveLabel(...a); sink.kick(); return r; };
const suggester = cfg.preannotate ? new Suggester() : null;
const insights = cfg.insights ? new Insights(db) : null;
// sign-in through Fortress (EDUI_AUTH=fortress). Practice labels for administrators go to their own file and never reach the shared database.
const auth = cfg.auth.mode === 'fortress' ? new Auth(cfg.auth) : null;
const labelsTest = auth ? openLabels(path.join(cfg.dataDir, 'practice')) : null;
const reviewsTest = auth ? new Reviews(labelsTest, db, livePost) : null;
log(auth ? `sign-in through ${cfg.auth.url}` : 'sign-in off (open access, reviewers type a name)');
const chatChecks = new ChatChecks();
const app = await buildApp({ db, cat, reviews, reviewsTest, auth, syncer, suggester, insights, chatChecks, logger: false });

await app.listen({ host: cfg.host, port: cfg.port });
log(`Evidence Desk listening on http://${cfg.host}:${cfg.port}/ (sync ${cfg.sync.enabled ? 'on' : 'off'})`);
if (cfg.sync.enabled) syncer.start();
sink.start();
suggester?.startBackground(db);
if (cfg.sync.enabled) insights?.start();

let closing = false;
async function shutdown(sig) {
  if (closing) return;
  closing = true;
  log(`${sig}: shutting down`);
  syncer.stop();
  sink.stop();
  suggester?.stop();
  insights?.stop();
  await suggester?.store.close();
  await sink.close();
  await app.close().catch(() => {});
  await closeAll();
  db.close(); labels.close(); labelsTest?.close(); chatChecks.close();
  process.exit(0);
}
process.on('SIGTERM', () => shutdown('SIGTERM'));
process.on('SIGINT', () => shutdown('SIGINT'));
process.on('unhandledRejection', (e) => log('unhandled rejection:', String(e && e.message || e).slice(0, 200)));
