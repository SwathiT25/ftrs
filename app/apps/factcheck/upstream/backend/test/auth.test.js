import test from 'node:test';
import assert from 'node:assert/strict';
import fs from 'node:fs';
import http from 'node:http';
import os from 'node:os';
import path from 'node:path';
import { openEvidence, openLabels } from '../src/store.js';
import { Catalog } from '../src/catalog.js';
import { Reviews, reviewerId } from '../src/review.js';
import { Auth } from '../src/auth.js';
import { buildApp } from '../src/app.js';

// ---- a stand-in for Fortress's login service ----------------------------------------------------------------------------
const accounts = {
  alice: { pw: 'pw-alice', token: 'tok-alice', user: { id: 7, username: 'Alice', full_name: 'Alice A', role: 'user', allowed_modules: ['fact-check'] } },
  root: { pw: 'pw-root', token: 'tok-root', user: { id: 1, username: 'root', full_name: 'The Admin', role: 'admin' } },
  bob: { pw: 'pw-bob', token: 'tok-bob', user: { id: 9, username: 'bob', full_name: 'Bob', role: 'user', allowed_modules: ['adsb-data'] } },
};
const seen = { logins: [], me: 0, logouts: 0 };
let down = false;
const fortress = http.createServer((req, res) => {
  let raw = '';
  req.on('data', (c) => { raw += c; });
  req.on('end', () => {
    const send = (code, obj) => { res.writeHead(code, { 'Content-Type': 'application/json' }); res.end(JSON.stringify(obj)); };
    if (down) return send(503, { detail: 'down' });
    const byToken = Object.values(accounts).find((a) => `Bearer ${a.token}` === req.headers.authorization);
    if (req.url === '/api/auth/login') {
      const b = JSON.parse(raw || '{}');
      seen.logins.push({ realIp: req.headers['x-real-ip'], forwarded: req.headers['x-forwarded-for'], ua: req.headers['user-agent'] });
      const a = accounts[b.username];
      if (!a || a.pw !== b.password) return send(401, { detail: { error: 'invalid_credentials', detail: 'Invalid username or password.' } });
      return send(200, { access_token: a.token, user: a.user, log_id: 5 });
    }
    if (req.url === '/api/auth/me') { seen.me++; return byToken ? send(200, byToken.user) : send(401, { detail: { error: 'unauthorized', detail: 'bad token' } }); }
    if (req.url === '/api/auth/logout') { seen.logouts++; return send(200, { ok: true }); }
    return send(404, {});
  });
});
await new Promise((r) => fortress.listen(0, '127.0.0.1', r));
const url = `http://127.0.0.1:${fortress.address().port}`;

// ---- the app, with sign-in on ---------------------------------------------------------------------------------------------
const dir = fs.mkdtempSync(path.join(os.tmpdir(), 'edui-auth-'));
const db = openEvidence(dir);
const labels = openLabels(dir);
const practice = openLabels(path.join(dir, 'practice'));
const cat = new Catalog(db);
const reviews = new Reviews(labels, db);
const reviewsTest = new Reviews(practice, db);
const auth = new Auth({ url, cacheMs: 60000, graceMs: 600000, module: 'fact-check' });
const app = await buildApp({ db, cat, reviews, reviewsTest, auth, syncer: null, staticDir: '/nonexistent' });
const host = { host: 'localhost' };
const call = (method, u, token, payload, extra = {}) => app.inject({ method, url: u, payload, headers: { ...host, ...(token ? { authorization: `Bearer ${token}` } : {}), ...extra } });
const login = async (username, password, extra) => app.inject({ method: 'POST', url: '/api/auth/login', payload: { username, password }, headers: { ...host, ...extra } });

test('anything but health, config and login needs a sign-in', async () => {
  assert.equal((await call('GET', '/api/health')).statusCode, 200);
  assert.deepEqual((await call('GET', '/api/auth/config')).json(), { mode: 'fortress' });
  for (const u of ['/api/overview', '/api/feed', '/api/review/stats', '/api/review/export', '/api/admin/reviewers']) assert.equal((await call('GET', u)).statusCode, 401, u);
  assert.equal((await call('POST', '/api/check', null, { text: 'a long enough claim about a bridge' })).statusCode, 401);
  assert.equal((await call('GET', '/api/overview', 'not-a-real-token')).statusCode, 401, 'Fortress rejects the token');
});

test('login: wrong password, then success; the person\'s own address goes to Fortress', async () => {
  const bad = await login('alice', 'nope');
  assert.equal(bad.statusCode, 401);
  assert.match(bad.json().error, /Invalid username or password/);
  assert.equal((await login('', '')).statusCode, 400);
  const ok = await login('alice', 'pw-alice', { 'user-agent': 'test-browser/1' });
  assert.equal(ok.statusCode, 200);
  const b = ok.json();
  assert.equal(b.token, 'tok-alice');
  assert.equal(b.user.username, 'alice', 'usernames are lower-cased');
  assert.equal(b.user.fullName, 'Alice A');
  const last = seen.logins.at(-1);
  assert.ok(last.realIp && last.forwarded === last.realIp, 'the caller address is sent as X-Real-IP and X-Forwarded-For');
  assert.equal(last.ua, 'test-browser/1');
});

test('a checked token is trusted briefly; a person already signed in survives a Fortress outage', async () => {
  const before = seen.me;
  await call('GET', '/api/auth/me', 'tok-alice');
  await call('GET', '/api/auth/me', 'tok-alice');
  assert.ok(seen.me - before <= 1, 'checked at most once for two calls');
  down = true;
  assert.equal((await call('GET', '/api/auth/me', 'tok-alice')).statusCode, 200, 'cached person keeps working');
  assert.equal((await call('GET', '/api/auth/me', 'tok-root')).statusCode, 503, 'someone never checked cannot sign in while Fortress is down');
  down = false;
});

test('the reviewer is the signed-in username, whatever the browser claims', async () => {
  const ref = (await call('POST', '/api/check', 'tok-alice', { text: 'Some pasted claim about a bridge collapse yesterday' })).json().reviewRef;
  const saved = await call('POST', '/api/review', 'tok-alice', { ref, text: 'Some pasted claim about a bridge collapse yesterday', verdict: 'FAKE' }, { 'x-reviewer': encodeURIComponent('Mallory') });
  assert.equal(saved.statusCode, 200, saved.body);
  const row = labels.prepare('SELECT reviewer_id, reviewer_name FROM review_events').get();
  assert.equal(row.reviewer_name, 'alice');
  assert.equal(row.reviewer_id, reviewerId('alice'));
});

test('module access: an account limited to other modules is refused when a module key is set', async () => {
  const r = await login('bob', 'pw-bob');
  assert.equal(r.statusCode, 200, 'sign-in itself works');
  assert.equal((await call('GET', '/api/auth/me', 'tok-bob')).statusCode, 403);
  assert.equal((await call('GET', '/api/auth/me', 'tok-root')).statusCode, 200, 'admins are never limited');
});

test('administrators see the team; ordinary reviewers do not', async () => {
  await login('root', 'pw-root');
  assert.equal((await call('GET', '/api/admin/reviewers', 'tok-alice')).statusCode, 403);
  await call('POST', '/api/auth/heartbeat', 'tok-alice', { page: 'review' });
  const t = (await call('GET', '/api/admin/reviewers', 'tok-root')).json();
  const alice = t.reviewers.find((p) => p.username === 'alice');
  assert.equal(alice.labels, 1);
  assert.equal(alice.fullName, 'Alice A');
  assert.equal(alice.byVerdict.FAKE, 1);
  assert.ok(alice.activeMinutes >= 1, 'the heartbeat and the review calls count as active time');
  assert.ok(alice.logins >= 1);
  const list = (await call('GET', '/api/admin/labels?reviewer=' + reviewerId('alice'), 'tok-root')).json().items;
  assert.equal(list.length, 1);
  assert.equal(list[0].reviewer.name, 'alice');
  assert.match(list[0].snippet, /bridge collapse/);
});

test('downloads are for administrators; they can ask for real names', async () => {
  assert.equal((await call('GET', '/api/review/export', 'tok-alice')).statusCode, 403);
  const pseudo = (await call('GET', '/api/review/export', 'tok-root')).body.trim().split('\n').map(JSON.parse)[0].labels[0];
  assert.equal(pseudo.reviewer_name, undefined);
  const named = (await call('GET', '/api/review/export?names=1', 'tok-root')).body.trim().split('\n').map(JSON.parse)[0].labels[0];
  assert.equal(named.reviewer_name, 'alice');
  const csv = (await call('GET', '/api/review/export?format=csv&names=1', 'tok-root')).body;
  assert.match(csv.split('\n')[0], /reviewer_name/);
});

test('practice mode: only administrators, and it never touches the real label set', async () => {
  const ref = (await call('POST', '/api/check', 'tok-root', { text: 'Another pasted claim about a railway accident' })).json().reviewRef;
  const body = { ref, text: 'Another pasted claim about a railway accident', verdict: 'LEGIT' };
  const realBefore = labels.prepare('SELECT count(*) AS n FROM review_events').get().n;
  assert.equal((await call('POST', '/api/review', 'tok-root', body, { 'x-test-mode': '1' })).statusCode, 200);
  assert.equal(labels.prepare('SELECT count(*) AS n FROM review_events').get().n, realBefore, 'real labels unchanged');
  assert.equal(practice.prepare('SELECT count(*) AS n FROM review_events').get().n, 1, 'saved in the practice file');
  // an ordinary reviewer cannot switch practice mode on: the label goes to the real set
  await call('POST', '/api/review', 'tok-alice', body, { 'x-test-mode': '1' });
  assert.equal(labels.prepare('SELECT count(*) AS n FROM review_events').get().n, realBefore + 1);
  assert.equal(practice.prepare('SELECT count(*) AS n FROM review_events').get().n, 1);
});

test('"Reviewed by N" counts people, not decisions, and knows whether you are one of them', async () => {
  const ref = labels.prepare("SELECT ref FROM review_events WHERE reviewer_name = 'alice'").get().ref;
  const mine = reviews.reviewedBy([ref, 'feed:none:1'], reviewerId('alice'));
  assert.deepEqual(mine[ref], { n: 1, me: true });
  assert.equal(mine['feed:none:1'], undefined, 'items nobody reviewed are left out');
  assert.deepEqual(reviews.reviewedBy([ref], reviewerId('someone-else'))[ref], { n: 1, me: false });
  assert.deepEqual(reviews.reviewedBy([], ''), {});
  assert.equal(JSON.stringify(mine).includes('FAKE'), false, 'no verdict in the badge data');
});

test('logout drops the cached token', async () => {
  const before = seen.logouts;
  assert.equal((await call('POST', '/api/auth/logout', 'tok-alice', {})).statusCode, 200);
  assert.equal(seen.logouts, before + 1);
});

test('with sign-in off the app behaves as before', async () => {
  const open = await buildApp({ db, cat, reviews, syncer: null, staticDir: '/nonexistent' });
  assert.deepEqual((await open.inject({ method: 'GET', url: '/api/auth/config', headers: host })).json(), { mode: 'off' });
  assert.equal((await open.inject({ method: 'GET', url: '/api/review/stats', headers: { ...host, 'x-reviewer': encodeURIComponent('Asha K') } })).statusCode, 200);
  assert.equal((await open.inject({ method: 'GET', url: '/api/admin/reviewers', headers: host })).statusCode, 404);
});

test.after(async () => { await new Promise((r) => fortress.close(r)); db.close(); labels.close(); practice.close(); fs.rmSync(dir, { recursive: true, force: true }); });
