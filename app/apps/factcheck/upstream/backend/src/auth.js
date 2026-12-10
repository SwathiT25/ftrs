// Sign-in through the Fortress SNSF platform. Nothing is copied from its user table and no password is ever stored here: the
// login is forwarded to Fortress's own endpoint, and the token it hands back is checked with its /api/auth/me on every
// request (a checked token is trusted for a short time, so a disabled account loses access within about a minute).
import crypto from 'node:crypto';

export class AuthError extends Error {
  constructor(status, message) { super(message); this.status = status; }
}

const sha = (s) => crypto.createHash('sha256').update(s).digest('hex');

/** Fortress answers with three different error shapes; flatten them into one sentence that is safe to show. */
function messageOf(body, fallback) {
  if (!body || typeof body !== 'object') return fallback;
  const d = body.detail !== undefined ? body.detail : body;
  if (typeof d === 'string') return d;
  if (Array.isArray(d)) return d.map((x) => x?.msg).filter(Boolean).join('; ') || fallback;
  if (d && typeof d === 'object') return (typeof d.detail === 'string' && d.detail) || (typeof d.error === 'string' && d.error) || fallback;
  return typeof body.error === 'string' ? body.error : fallback;
}

export function shapeUser(u) {
  if (!u || typeof u.username !== 'string' || !u.username) return null;
  return {
    id: u.id ?? null,
    username: u.username.trim().toLowerCase(),
    fullName: String(u.full_name || '').trim(),
    role: u.role === 'admin' ? 'admin' : 'user',
    allowedModules: Array.isArray(u.allowed_modules) ? u.allowed_modules.filter((k) => typeof k === 'string') : null,
  };
}

export class Auth {
  constructor({ url, cacheMs = 60000, graceMs = 600000, module = '', timeoutMs = 8000, fetchImpl = globalThis.fetch, now = Date.now }) {
    if (!url) throw new Error('EDUI_AUTH=fortress needs EDUI_FORTRESS_URL (for example http://192.168.200.26:8300).');
    Object.assign(this, { url, cacheMs, graceMs, module, timeoutMs, fetchImpl, now });
    this.cache = new Map();   // sha256(token) -> { user, at }; the token itself is never kept
  }

  async #call(path, { method = 'GET', body, token, ip, ua } = {}) {
    const headers = { Accept: 'application/json' };
    if (body !== undefined) headers['Content-Type'] = 'application/json';
    if (token) headers.Authorization = `Bearer ${token}`;
    if (ip) { headers['X-Real-IP'] = ip; headers['X-Forwarded-For'] = ip; }   // so Fortress's sign-in log shows the person's address, not this server's
    if (ua) headers['User-Agent'] = String(ua).slice(0, 300);
    let res;
    try {
      res = await this.fetchImpl(this.url + path, { method, headers, body: body !== undefined ? JSON.stringify(body) : undefined, signal: AbortSignal.timeout(this.timeoutMs) });
    } catch {
      throw new AuthError(503, 'Cannot reach the sign-in service. Please try again in a moment.');
    }
    let data = null;
    try { data = await res.json(); } catch { /* not JSON */ }
    return { status: res.status, ok: res.ok, data };
  }

  async login(username, password, ip, ua) {
    const r = await this.#call('/api/auth/login', { method: 'POST', body: { username, password }, ip, ua });
    if (r.status === 429) throw new AuthError(429, messageOf(r.data, 'Too many sign-in attempts. Please wait a few minutes.'));
    if (r.status === 401 || r.status === 403 || r.status === 400 || r.status === 422) throw new AuthError(401, messageOf(r.data, 'Wrong username or password.'));
    if (!r.ok) throw new AuthError(503, 'The sign-in service had a problem. Please try again.');
    const user = shapeUser(r.data?.user);
    const token = r.data?.access_token;
    if (!user || typeof token !== 'string' || !token) throw new AuthError(503, 'The sign-in service sent an unexpected answer.');
    this.cache.set(sha(token), { user, at: this.now() });
    return { token, user, logId: r.data?.log_id ?? null };
  }

  /** The signed-in person for a token, or null when the token is not (or no longer) valid. */
  async verify(token) {
    if (!token || typeof token !== 'string' || token.length > 4096) return null;
    const key = sha(token);
    const hit = this.cache.get(key);
    const t = this.now();
    if (hit && t - hit.at < this.cacheMs) return hit.user;
    let r;
    try {
      r = await this.#call('/api/auth/me', { token });
    } catch (e) {
      if (hit && t - hit.at < this.graceMs) return hit.user;      // Fortress is unreachable: someone already signed in keeps working for a while
      throw e;
    }
    if (r.status === 401 || r.status === 403) { this.cache.delete(key); return null; }
    if (!r.ok) {
      if (hit && t - hit.at < this.graceMs) return hit.user;
      throw new AuthError(503, 'The sign-in service had a problem. Please try again.');
    }
    const user = shapeUser(r.data);
    if (!user) { this.cache.delete(key); return null; }
    if (this.cache.size > 500) this.cache.delete(this.cache.keys().next().value);
    this.cache.set(key, { user, at: t });
    return user;
  }

  async logout(token, ip) {
    this.cache.delete(sha(token || ''));
    if (!token) return;
    try { await this.#call('/api/auth/logout', { method: 'POST', body: {}, token, ip }); } catch { /* the token is dropped here either way */ }
  }

  /** May this person use the fact-check tool? Only matters when an account has a restricted module list and a module key is configured. */
  allowed(user) {
    if (!this.module || user.role === 'admin' || !user.allowedModules) return true;
    return user.allowedModules.includes(this.module);
  }
}
