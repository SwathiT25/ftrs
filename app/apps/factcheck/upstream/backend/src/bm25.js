// In-memory BM25 keyword index with incremental add / remove (multilingual tokenizer from text.js).
import { tokens } from './text.js';

export class BM25 {
  constructor({ k1 = 1.2, b = 0.75 } = {}) {
    this.k1 = k1; this.b = b;
    this.reset();
  }

  reset() {
    this.ids = [];            // doc index -> id
    this.lens = [];           // doc index -> token count
    this.alive = [];          // doc index -> 1 / 0
    this.ts = [];             // doc index -> epoch seconds (0 = unknown)
    this.index = new Map();   // id -> doc index
    this.post = new Map();    // term -> { d: number[], f: number[] }
    this.total = 0;           // sum of live lengths
    this.live = 0;
  }

  get size() { return this.live; }

  add(id, text, ts = 0) {
    if (this.index.has(id)) this.remove(id);
    const toks = tokens(text);
    if (!toks.length) return;
    const tf = new Map();
    for (const t of toks) tf.set(t, (tf.get(t) || 0) + 1);
    const di = this.ids.length;
    this.ids.push(id); this.lens.push(toks.length); this.alive.push(1); this.ts.push(ts); this.index.set(id, di);
    this.total += toks.length; this.live++;
    for (const [t, f] of tf) {
      let p = this.post.get(t);
      if (!p) { p = { d: [], f: [] }; this.post.set(t, p); }
      p.d.push(di); p.f.push(f);
    }
  }

  tsOf(id) { const di = this.index.get(id); return di === undefined ? 0 : this.ts[di]; }

  remove(id) {
    const di = this.index.get(id);
    if (di === undefined) return;
    this.alive[di] = 0; this.index.delete(id);
    this.total -= this.lens[di]; this.live--;
  }

  /** Rebuild without dead entries once they dominate (call after bulk removals). */
  compactIfNeeded(texts, tsOf = () => 0) {
    if (this.ids.length - this.live < Math.max(5000, this.live * 0.25)) return false;
    const keep = [...this.index.keys()];
    const stamps = keep.map((id) => this.ts[this.index.get(id)]);
    this.reset();
    keep.forEach((id, i) => this.add(id, texts(id), stamps[i]));
    return true;
  }

  /**
   * Best documents for a query: [{ id, score, norm }]. `norm` (0..1) is the score relative to an average-length document
   * that contains every query term once, so it says how much of the query's distinctive wording the document covers.
   */
  search(query, k = 50, accept = null) {
    const qt = [...new Set(tokens(query))];
    const n = this.live;
    if (!qt.length || !n) return [];
    const avg = this.total / n || 1;
    const sc = new Float32Array(this.ids.length);
    const hits = new Uint8Array(this.ids.length);
    let maxPossible = 0, known = 0;
    for (const t of qt) {
      const p = this.post.get(t);
      if (!p) { maxPossible += 0.5 * Math.log(1 + (n + 0.5) / 0.5); continue; }   // a word nobody has used still counts against coverage
      const df = p.d.length;
      if (df > n * 0.5 && n > 1000) continue;                       // too common to say anything
      const idf = Math.log(1 + (n - df + 0.5) / (df + 0.5));
      known++;
      maxPossible += idf;      // a document of average length that has every query term once would score exactly this
      for (let i = 0; i < p.d.length; i++) {
        const di = p.d[i];
        if (!this.alive[di]) continue;
        const f = p.f[i];
        if (hits[di] < 255) hits[di]++;
        sc[di] += idf * (f * (this.k1 + 1)) / (f + this.k1 * (1 - this.b + this.b * this.lens[di] / avg));
      }
    }
    if (maxPossible <= 0) return [];
    const top = [];
    let floor = 0;
    for (let di = 0; di < sc.length; di++) {
      const s = sc[di];
      if (s <= floor && top.length >= k) continue;
      if (s <= 0 || !this.alive[di]) continue;
      if (accept && !accept(this.ids[di])) continue;
      top.push([di, s]);
      if (top.length > k * 4) { top.sort((a, b) => b[1] - a[1]); top.length = k; floor = top[k - 1][1]; }
    }
    top.sort((a, b) => b[1] - a[1]);
    return top.slice(0, k).map(([di, s]) => ({ id: this.ids[di], score: s, norm: Math.min(1, s / maxPossible), hits: hits[di], needed: Math.min(2, known) }));
  }
}
