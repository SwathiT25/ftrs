import fs from 'node:fs';
import os from 'node:os';
import path from 'node:path';

const ROOT = path.resolve(import.meta.dirname, '..', '..');

function parseEnvFile(file) {
  const out = {};
  try {
    for (let line of fs.readFileSync(file, 'utf8').split('\n')) {
      line = line.trim();
      if (!line || line.startsWith('#') || !line.includes('=')) continue;
      if (line.startsWith('export ')) line = line.slice(7).trimStart();
      const i = line.indexOf('=');
      let v = line.slice(i + 1).trim();
      if (v.length >= 2 && v[0] === v[v.length - 1] && '\'"'.includes(v[0])) v = v.slice(1, -1);
      out[line.slice(0, i).trim()] = v;
    }
  } catch { /* a missing file just means no values */ }
  return out;
}

const home = os.homedir();
// Settings (non-secret). A real environment variable always wins over the file.
// ONE file holds everything: settings, database access (FNP_*) and the optional Gemma key (SGLANG_*). Default <repo>/backend.env, or the
// file named by EDUI_ENV_FILE. Real environment variables win over the file. The older separate files (evidence-desk.env, the credentials
// file and gemma.env) are still read as fallbacks, so an existing install keeps working.
const mainFile = parseEnvFile(process.env.EDUI_ENV_FILE || path.join(ROOT, 'backend.env'));
const settings = { ...parseEnvFile(path.join(ROOT, 'evidence-desk.env')), ...mainFile, ...process.env };
// Database credentials come from the existing credentials file, outside this folder, or (containers) from FNP_* environment variables,
// which win over the file. They are never logged or copied.
const credFile = settings.EDUI_CRED_FILE || path.join(home, '.config', 'fnp', 'realtime.env');
const creds = { ...parseEnvFile(credFile), ...Object.fromEntries(Object.entries({ ...mainFile, ...process.env }).filter(([k, v]) => k.startsWith('FNP_') && v !== '')) };

const num = (k, d) => { const v = Number(settings[k]); return Number.isFinite(v) && settings[k] !== undefined && settings[k] !== '' ? v : d; };

// Gemma (OpenAI-compatible, shared) for claim suggestions. The key is read from the environment or from a file outside this folder
// (default ~/.config/edui/gemma.env with SGLANG_BASE_URL, SGLANG_MODEL, SGLANG_API_KEY); it is never logged or stored here.
const gemmaFile = parseEnvFile(settings.EDUI_GEMMA_ENV || path.join(home, '.config', 'edui', 'gemma.env'));
const gemmaSrc = { ...mainFile, ...process.env };
const gemma = { ...gemmaFile, ...Object.fromEntries(['SGLANG_BASE_URL', 'SGLANG_MODEL', 'SGLANG_API_KEY'].filter((k) => gemmaSrc[k]).map((k) => [k, gemmaSrc[k]])) };

export const cfg = {
  root: ROOT,
  host: settings.EDUI_HOST || '127.0.0.1',
  port: num('EDUI_PORT', 8767),
  dataDir: settings.EDUI_DATA_DIR || path.join(ROOT, 'data'),
  semanticUrl: settings.EDUI_SEMANTIC_URL || 'http://127.0.0.1:8768',
  // copy human labels into the shared database; never on a throwaway/test instance (EDUI_SYNC=0) or when EDUI_LABELS_PG=0
  labelsToPg: settings.EDUI_LABELS_PG !== '0' && settings.EDUI_SYNC !== '0',
  labelsToPgAfterId: num('EDUI_LABELS_PG_AFTER', 0),   // local label events up to this id are not copied (e.g. test rows)
  // EDUI_INSIGHTS=0 switches off everything added after the review tool (similar-post spread, amplification, entities, feed embeddings)
  // and the app behaves as before. Pre-annotation has its own switch, EDUI_PREANNOTATE=0.
  insights: settings.EDUI_INSIGHTS !== '0',
  preannotate: settings.EDUI_PREANNOTATE === '1' || (settings.EDUI_PREANNOTATE !== '0' && settings.EDUI_SYNC !== '0'),   // a throwaway instance (EDUI_SYNC=0) opts in with EDUI_PREANNOTATE=1
  feedEmbedDays: num('EDUI_FEED_EMBED_DAYS', 7),
  gemma: { url: (gemma.SGLANG_BASE_URL || '').replace(/\/+$/, ''), model: gemma.SGLANG_MODEL || '', key: gemma.SGLANG_API_KEY || '', concurrency: num('EDUI_GEMMA_CONCURRENCY', 2) },
  // Fortress chat "Apply fact-check": a short summary written by a model from the results found. Off (fixed-format summary) unless a URL and model are set.
  brief: { url: (settings.EDUI_BRIEF_URL || '').replace(/\/+$/, ''), model: settings.EDUI_BRIEF_MODEL || '', key: settings.EDUI_BRIEF_KEY || '', timeoutMs: num('EDUI_BRIEF_TIMEOUT_MS', 12000) },
  blindShare: num('EDUI_BLIND_SHARE', 0.2),           // share of review items shown without suggestions, to measure anchoring
  adminToken: settings.EDUI_ADMIN_TOKEN || '',
  // EDUI_AUTH=fortress: people sign in with their Fortress SNSF account (checked against that platform's own login, nothing is copied) and
  // the reviewer is the login username. Anything else (the default) leaves the app open and asks reviewers for a name, as before.
  auth: {
    mode: settings.EDUI_AUTH === 'fortress' ? 'fortress' : 'off',
    url: (settings.EDUI_FORTRESS_URL || '').replace(/\/+$/, ''),
    cacheMs: num('EDUI_AUTH_CACHE_S', 60) * 1000,       // how long a checked token is trusted before it is checked again
    graceMs: num('EDUI_AUTH_GRACE_S', 600) * 1000,      // how long a previously checked token keeps working if Fortress cannot be reached
    module: settings.EDUI_AUTH_MODULE || '',            // when set, accounts with a restricted module list need this key (admins always pass)
    timeoutMs: num('EDUI_AUTH_TIMEOUT_MS', 8000),
  },
  reviewerSalt: settings.EDUI_REVIEWER_SALT || 'evidence-desk',
  sync: {
    enabled: settings.EDUI_SYNC !== '0',
    factcheckEveryMin: num('EDUI_FC_EVERY_MIN', 10),
    feedEveryMin: num('EDUI_FEED_EVERY_MIN', 5),
    newsEveryMin: num('EDUI_NEWS_EVERY_MIN', 10),
    feedDays: num('EDUI_FEED_DAYS', 30),            // posts kept locally for the live feed; older dates are read on demand
    feedCapPerTable: num('EDUI_FEED_CAP', 60000),
    newsDays: num('EDUI_NEWS_DAYS', 3650),          // effectively the whole trusted-news archive
    newsCap: num('EDUI_NEWS_CAP', 600000),
    liveMaxRangeDays: 31,
    liveQueryMs: 20000,
  },
  db: {
    factcheck: { host: creds.FNP_FCDB_HOST, port: Number(creds.FNP_FCDB_PORT), database: creds.FNP_FCDB_NAME, user: creds.FNP_FCDB_USER, password: creds.FNP_FCDB_PASSWORD },
    news: { host: creds.FNP_RT_HOST, port: Number(creds.FNP_RT_NEWS_PORT), database: creds.FNP_RT_NEWS_DB, user: creds.FNP_RT_NEWS_USER, password: creds.FNP_RT_NEWS_PASSWORD },
    social: { host: creds.FNP_RT_HOST, port: Number(creds.FNP_RT_SOCIAL_PORT), database: creds.FNP_RT_SOCIAL_DB, user: creds.FNP_RT_SOCIAL_USER, password: creds.FNP_RT_SOCIAL_PASSWORD },
  },
};
