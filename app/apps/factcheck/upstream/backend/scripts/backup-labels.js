// Daily backup of the human-label store (labels.sqlite). Uses SQLite's online backup, so it is safe while the app runs.
// Keeps the 30 newest copies in data/backups/.
import fs from 'node:fs';
import path from 'node:path';
import Database from 'better-sqlite3';
import { cfg } from '../src/config.js';

const src = path.join(cfg.dataDir, 'labels.sqlite');
if (!fs.existsSync(src)) { console.log('no labels yet, nothing to back up'); process.exit(0); }
const dir = path.join(cfg.dataDir, 'backups');
fs.mkdirSync(dir, { recursive: true });
const stamp = new Date().toISOString().slice(0, 10);
const dest = path.join(dir, `labels-${stamp}.sqlite`);
const db = new Database(src, { readonly: true });
await db.backup(dest);
db.close();
const n = new Database(dest, { readonly: true }).prepare('SELECT count(*) AS n FROM review_events').get().n;
console.log(`backed up ${n} label events to ${dest}`);
const old = fs.readdirSync(dir).filter((f) => /^labels-\d{4}-\d{2}-\d{2}\.sqlite$/.test(f)).sort().reverse().slice(30);
for (const f of old) fs.rmSync(path.join(dir, f));
