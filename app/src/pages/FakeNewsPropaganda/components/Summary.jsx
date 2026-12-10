import { useState } from 'react';
import { RATING, dayOffsetText, formatDate } from '../format.js';

// ---- the answer: what fact-checkers concluded about close matches, shown before any detail ---------------------------------

const STRENGTH_WEIGHT = { 3: 2, 2: 1 };

/** Weighted tally of the ratings on close matches (a very close match counts double). */
export function tally(matches) {
  const t = { FAKE: 0, MISLEADING: 0, LEGIT: 0, UNRATED: 0 };
  const orgs = new Set();
  for (const m of matches) {
    t[m.rating in t ? m.rating : 'UNRATED'] += STRENGTH_WEIGHT[m.strength] || 1;
    if (m.org) orgs.add(m.org);
  }
  const rated = t.FAKE + t.MISLEADING + t.LEGIT;
  return { ...t, rated, total: rated + t.UNRATED, orgs: orgs.size };
}

/**
 * Plain-language headline. Mixed or thin evidence says so instead of picking a side. A verdict-style headline needs at
 * least two separate close matches, and not all of them months older than the text: a match can be about a different
 * event or image that merely looks alike (the fact-check of one photo of two leaders greeting says nothing about another).
 */
export const OLD_DAYS = 60;
export function headline(t, n = 2, older = false) {
  if (!t.rated) return { tone: 'unrated', icon: '?', title: 'Fact-checkers covered this, but gave no clear rating', hint: 'Read the articles below to see their conclusion.' };
  const f = t.FAKE / t.rated, bad = (t.FAKE + t.MISLEADING) / t.rated, ok = t.LEGIT / t.rated;
  if (n < 2 || older) {
    const word = t.FAKE ? 'False' : t.MISLEADING ? 'Misleading' : 'True';
    return n < 2
      ? { tone: 'single', icon: 'i', title: `One similar claim was fact-checked: rated ${word}`, hint: 'Only one fact-check matched, so this is not a verdict on your text. Check below that it is about the same claim, not just the same people or topic.' }
      : { tone: 'single', icon: 'i', title: `Older fact-checks rated similar claims ${word}`, hint: 'They were published months before this text, so they may be about a different event or image. This is not a verdict on your text. Check below that they are about the same claim.' };
  }
  if (f >= 0.7) return { tone: 'false', icon: '✕', title: 'Fact-checkers rated similar claims False', hint: 'The close matches were judged false. This is not a ruling on your text.' };
  if (bad >= 0.7) return { tone: 'mislead', icon: '!', title: 'Fact-checkers rated similar claims False or Misleading', hint: 'The close matches were judged false or missing important context.' };
  if (ok >= 0.7) return { tone: 'true', icon: '✓', title: 'Fact-checkers rated similar claims True', hint: 'The close matches were judged accurate.' };
  return { tone: 'mixed', icon: '≈', title: 'Fact-checkers disagree on this one', hint: 'The close matches carry different ratings. Check the details of each before drawing a conclusion.' };
}

export function SplitBar({ t }) {
  if (!t.total) return null;
  const parts = [['FAKE', 'False'], ['MISLEADING', 'Misleading'], ['LEGIT', 'True'], ['UNRATED', 'Unrated']].filter(([k]) => t[k] > 0);
  return (
    <div className="split" role="img" aria-label={parts.map(([k, l]) => `${l}: ${Math.round((t[k] / t.total) * 100)}%`).join(', ')}>
      <div className="split-bar">
        {parts.map(([k]) => <i key={k} className={`s-${k}`} style={{ flexGrow: t[k] }} />)}
      </div>
      <div className="split-key">
        {parts.map(([k, l]) => <span key={k}><i className={`s-${k}`} />{l} {Math.round((t[k] / t.total) * 100)}%</span>)}
      </div>
    </div>
  );
}

export function AnswerCard({ close, all, onCopy }) {
  if (!close.length) return null;
  const t = tally(close);
  const older = close.every((m) => m.daysFromPost != null && m.daysFromPost <= -OLD_DAYS);
  const h = headline(t, close.length, older);
  const top = Math.max(...close.map((m) => m.strength || 0));
  const first = close[0];
  const quote = (first.claim || first.title || '').replace(/\s+/g, ' ').slice(0, 220);
  return (
    <section className={`card answer a-${h.tone}`} aria-label="Summary">
      <div className="answer-mark" aria-hidden="true">{h.icon}</div>
      <div className="answer-main">
        <div className="eyebrow">Fact-check summary</div>
        <h2>{h.title}</h2>
        <p className="muted">{h.hint}</p>
        {h.tone !== 'single' && close.length > 1 && <SplitBar t={t} />}
        {quote && <p className="answer-match"><span className="faint small">Closest match</span><br />“{quote}{quote.length >= 220 ? '…' : ''}” <span className="faint">({first.org}{first.published ? `, ${formatDate(first.published)}` : ''})</span></p>}
        <div className="answer-meta">
          <span><b>{close.length}</b> close match{close.length > 1 ? 'es' : ''}</span>
          <span><b>{t.orgs}</b> organisation{t.orgs > 1 ? 's' : ''}</span>
          {h.tone !== 'single' && <span>Best match: <b>{top >= 3 ? 'very close' : 'close'}</b></span>}
          {all > close.length && <span>{all - close.length} loosely related</span>}
          {onCopy && <button type="button" className="btn small" onClick={onCopy}>Copy summary</button>}
        </div>
        <p className="faint small answer-note">This shows what fact-checkers concluded about similar claims. It is not a ruling on the text you checked.</p>
      </div>
    </section>
  );
}

// ---- timeline: when each fact-check and article appeared relative to the text -----------------------------------------------

const todayText = (d) => { const n = Math.abs(d); return n < 1 ? 'today' : `${n} day${n > 1 ? 's' : ''} ${d < 0 ? 'ago' : 'from now'}`; };
const lg = (d) => Math.sign(d) * Math.log1p(Math.abs(d));
const TICKS = [-365, -90, -30, -7, -1, 0, 1, 7, 30, 90, 365];
const tickText = (d, anchored) => (d === 0 ? (anchored ? 'This text' : 'Today') : `${d < 0 ? '−' : '+'}${Math.abs(d) >= 365 ? '1 yr' : Math.abs(d) >= 90 ? '3 mo' : Math.abs(d) >= 30 ? '1 mo' : Math.abs(d) >= 7 ? '1 wk' : '1 day'}`);

export function Timeline({ fcs, news, anchored }) {
  const [tip, setTip] = useState(null);
  const now = Date.now();
  const off = (given, iso) => (given != null ? given : iso && !Number.isNaN(Date.parse(iso)) ? Math.round((Date.parse(iso) - now) / 86400000) : null);
  const pts = [
    ...fcs.map((m) => ({ ...m, _d: off(m.daysFromPost, m.published) })).filter((m) => m._d != null).map((m) => ({ kind: 'fc', d: m._d, key: 'f' + m.id, url: m.url, who: m.org, title: m.title, cls: `d-${m.rating}`, rating: RATING[m.rating]?.label })),
    ...news.map((a) => ({ ...a, _d: off(a.daysFromPost, a.date) })).filter((a) => a._d != null).map((a) => ({ kind: 'news', d: a._d, key: 'n' + a.id, url: a.url, who: a.outlet, title: a.title, cls: 'd-news', rating: 'News' })),
  ];
  if (pts.length < 2) return null;
  const vals = pts.map((p) => lg(p.d));
  const lo = Math.min(lg(-3), ...vals) * 1.06, hi = Math.max(lg(3), ...vals) * 1.06;     // fit the scale to the dates we actually have
  const x = (d) => 4 + ((lg(d) - lo) / (hi - lo)) * 92;                                    // percent from the left
  const ticks = TICKS.filter((d) => lg(d) >= lo && lg(d) <= hi);
  // stack dots that land close together so none hides another
  const lanes = { fc: [], news: [] };
  const placed = pts.slice().sort((a, b) => a.d - b.d).map((p) => {
    const left = x(p.d), L = lanes[p.kind];
    let row = 0;
    while (L.some((q) => q.row === row && Math.abs(q.left - left) < 2.2)) row++;
    L.push({ left, row });
    return { ...p, left, row: Math.min(row, 3) };
  });
  return (
    <section className="card tl" aria-label="Timeline">
      <div className="tl-head">
        <h3>When things were published</h3>
        <span className="faint small">{anchored ? 'Compared with the date you gave' : 'Measured from today'}. Long gaps are compressed.</span>
      </div>
      <div className="tl-plot">
        <div className="tl-lane tl-top"><span className="tl-name">Fact-checks</span></div>
        <div className="tl-axis">
          {ticks.map((d) => <span key={d} className={`tick${d === 0 ? ' zero' : ''}`} style={{ left: `${x(d)}%` }}><em>{tickText(d, anchored)}</em></span>)}
        </div>
        <div className="tl-lane tl-bottom"><span className="tl-name">News</span></div>
        {placed.map((p) => (
          <a key={p.key} className={`dot ${p.cls} ${p.kind}`} href={p.url || undefined} target="_blank" rel="noreferrer noopener"
            style={{ left: `${p.left}%`, [p.kind === 'fc' ? 'bottom' : 'top']: `calc(50% + ${10 + p.row * 14}px)` }}
            onMouseEnter={() => setTip(p)} onFocus={() => setTip(p)} onMouseLeave={() => setTip(null)} onBlur={() => setTip(null)}
            aria-label={`${p.rating}: ${p.title}, ${dayOffsetText(p.d)}`} />
        ))}
      </div>
      <div className="tl-tip" aria-live="polite">
        {tip ? <><b>{tip.who}</b> · {tip.rating} · {anchored ? dayOffsetText(tip.d).replace('this post', 'this text') : todayText(tip.d)}<br /><span className="muted">{tip.title}</span></> : <span className="faint">Hover or tab to a dot to see what it is.</span>}
      </div>
    </section>
  );
}

export function summaryText(text, close, news, anchorDate) {
  const older = close.every((m) => m.daysFromPost != null && m.daysFromPost <= -OLD_DAYS);
  const t = tally(close), h = headline(t, close.length, older);
  const lines = [`Evidence Desk summary${anchorDate ? ` (text dated ${formatDate(anchorDate)})` : ''}`, `Text: ${text.length > 240 ? text.slice(0, 240) + '…' : text}`, '', `${h.title}. ${close.length} close fact-check${close.length > 1 ? 's' : ''} from ${t.orgs} organisation${t.orgs > 1 ? 's' : ''}.`];
  for (const m of close.slice(0, 5)) lines.push(`- ${RATING[m.rating]?.label || 'Unrated'} · ${m.org}: ${m.title}${m.url ? ' ' + m.url : ''}`);
  if (news?.length) { lines.push('', 'Related trusted-news coverage:'); for (const a of news.slice(0, 3)) lines.push(`- ${a.outlet || 'Unknown'}: ${a.title}${a.url ? ' ' + a.url : ''}`); }
  lines.push('', 'This summarises what others published about similar claims; it is not a ruling on the text.');
  return lines.join('\n');
}
