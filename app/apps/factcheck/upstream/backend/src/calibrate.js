// Calibration of the match bands from reviewers' judgments. Pure functions: the CLI (scripts/calibrate-matches.js) feeds them.
// A judgment is { kind: 'factcheck' | 'news', label: 'same' | 'topic' | 'unrelated', relevance: 0..1 }, where `relevance` is
// the re-ranker's score the app had when it showed the match.

export const MIN_PER_KIND = 30;   // below this the recommendation is only a hint

/** Majority label per (item, match) across reviewers; matches the reviewers split on without a majority are counted and left out. */
export function consensus(rows) {
  const by = new Map();
  for (const r of rows) {
    if (r.relevance == null) continue;
    const k = `${r.ref}|${r.kind}|${r.id}`;
    if (!by.has(k)) by.set(k, { kind: r.kind, relevance: r.relevance, votes: {} });
    const e = by.get(k);
    e.votes[r.label] = (e.votes[r.label] || 0) + 1;
  }
  const out = [];
  let split = 0, multi = 0;
  for (const e of by.values()) {
    const v = Object.entries(e.votes).sort((a, b) => b[1] - a[1]);
    const n = v.reduce((s, x) => s + x[1], 0);
    if (n > 1) multi++;
    if (v.length > 1 && v[0][1] === v[1][1]) { split++; continue; }
    out.push({ kind: e.kind, relevance: e.relevance, label: v[0][0] });
  }
  return { rows: out, split, judgedByMany: multi };
}

const pr = (rows, t, pos) => {
  const sel = rows.filter((r) => r.relevance >= t);
  const tp = sel.filter((r) => pos(r)).length;
  const all = rows.filter((r) => pos(r)).length;
  return { precision: sel.length ? tp / sel.length : null, recall: all ? tp / all : null, n: sel.length };
};

/**
 * Bands for one kind of match:
 *  - close: the score that best separates "same claim" from the rest (best F1)
 *  - veryClose: the lowest score above which at least 95% are "same claim" (needs 3 or more matches to stand on)
 *  - related: the score below which fewer than 5% of the "same claim" and "same topic" matches fall
 */
export function recommend(rows) {
  const n = rows.length;
  const same = rows.filter((r) => r.label === 'same');
  const topical = rows.filter((r) => r.label !== 'unrelated');
  const res = {
    n, same: same.length, topic: rows.filter((r) => r.label === 'topic').length, unrelated: rows.filter((r) => r.label === 'unrelated').length,
    enough: n >= MIN_PER_KIND,
  };
  if (!same.length) return { ...res, note: 'no "same claim" labels yet' };
  if (same.length === n) return { ...res, note: 'every match was "same claim": nothing to separate' };
  const cands = [...new Set(rows.map((r) => r.relevance))].sort((a, b) => a - b);
  let best = null;
  for (const t of cands) {
    const { precision, recall } = pr(rows, t, (r) => r.label === 'same');
    if (precision == null || !recall) continue;
    const f1 = (2 * precision * recall) / (precision + recall);
    if (!best || f1 > best.f1) best = { t, f1, precision, recall };
  }
  let veryClose = null;
  for (const t of cands.filter((x) => best && x >= best.t)) {          // never below the "close" score
    const { precision, n: k } = pr(rows, t, (r) => r.label === 'same');
    if (k >= 3 && precision >= 0.95) { veryClose = t; break; }
  }
  const lowTopical = topical.map((r) => r.relevance).sort((a, b) => a - b);
  const related = lowTopical.length ? Math.min(lowTopical[Math.floor(lowTopical.length * 0.05)], best ? best.t : Infinity) : null;
  const round = (x) => (x == null ? null : Math.round(x * 100) / 100);
  return { ...res, close: round(best?.t), closeF1: round(best?.f1), closePrecision: round(best?.precision), closeRecall: round(best?.recall), veryClose: round(veryClose), related: round(related) };
}

export function calibrate(rows) {
  const c = consensus(rows);
  const kinds = {};
  for (const k of ['factcheck', 'news', 'post']) kinds[k] = recommend(c.rows.filter((r) => r.kind === k));
  return { kinds, disagreements: c.split, matchesJudgedByMoreThanOne: c.judgedByMany };
}
