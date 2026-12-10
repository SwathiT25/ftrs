import { useCallback, useRef, useState } from 'react';
import { AnswerCard, Timeline, summaryText } from './Summary.jsx';
import Spread from './Spread.jsx';
import { api } from '../api.js';
import { RatingBadge, Strength, SkeletonCards, Notice } from './ui.jsx';
import { formatDate, langName, dayOffsetText } from '../format.js';

export function useCheck() {
  const [state, setState] = useState({ data: null, loading: false, error: null });
  const ctl = useRef(null);
  const run = useCallback(async (text, postedAt, claimDate) => {
    ctl.current?.abort();
    const c = new AbortController();
    ctl.current = c;
    setState({ data: null, loading: true, error: null });
    try {
      const data = await api.check(text, postedAt || undefined, claimDate || undefined, c.signal);
      setState({ data, loading: false, error: null });
    } catch (e) {
      if (e.name !== 'AbortError') setState({ data: null, loading: false, error: e.message });
    }
  }, []);
  const reset = useCallback(() => { ctl.current?.abort(); setState({ data: null, loading: false, error: null }); }, []);
  return { ...state, run, reset };
}

function ratingBreakdown(matches) {
  const c = { FAKE: 0, MISLEADING: 0, LEGIT: 0, UNRATED: 0 };
  for (const m of matches) c[m.rating] = (c[m.rating] || 0) + 1;
  const parts = [];
  if (c.FAKE) parts.push(`${c.FAKE} rated False`);
  if (c.MISLEADING) parts.push(`${c.MISLEADING} Misleading`);
  if (c.LEGIT) parts.push(`${c.LEGIT} True`);
  if (c.UNRATED) parts.push(`${c.UNRATED} unrated`);
  return parts.join(' · ');
}

const norm = (t) => String(t || '').toLowerCase().replace(/[^\p{L}\p{N}]+/gu, ' ').trim();
const sameText = (a, b) => { const x = norm(a), y = norm(b); return !x || !y || x === y || y.includes(x) || x.includes(y); };

/** How a fact-check's publication date relates to the date of the text being checked. */
function timingNote(days) {
  if (days == null) return null;
  if (Math.abs(days) <= 1) return 'Published around the same time';
  const n = Math.abs(days);
  const span = n >= 60 ? `${Math.round(n / 30)} months` : n >= 14 ? `${Math.round(n / 7)} weeks` : `${n} days`;
  return days > 0 ? `Published ${span} after this` : `Published ${span} before this: the claim has circulated earlier`;
}

export function FactcheckCard({ m, onOpen }) {
  const note = m.ratingBy === 'fact_checker' && m.ratingNote && m.ratingNote.length < 90 && m.ratingNote.toLowerCase() !== m.ratingLabel.toLowerCase() ? m.ratingNote : null;
  const when = timingNote(m.daysFromPost);
  return (
    <article className={`card match m-${m.rating}`}>
      <div className="match-top">
        <RatingBadge rating={m.rating} />
        {m.strength ? <Strength level={m.strength} label={m.strengthLabel} /> : null}
        <span className="org">{m.org}</span>
        <span className="when">{formatDate(m.published)}</span>
      </div>
      <h3>
        {onOpen ? <a href={`#fc-${m.id}`} onClick={(e) => { e.preventDefault(); onOpen(m.id); }}>{m.title}</a>
          : <a href={m.url} target="_blank" rel="noreferrer noopener">{m.title}</a>}
      </h3>
      {m.claim && !sameText(m.claim, m.title) && <p className="claim"><b>The claim:</b> {m.claim}</p>}
      {m.summary && <p className="sum">{m.summary}</p>}
      <div className="match-foot">
        <span className="by">
          {m.ratingBy === 'fact_checker' ? 'Rating given by the fact-checker' : m.ratingBy === 'auto' ? 'Rating summarised automatically from the article' : 'No rating given'}
          {note && <> — “{note}”</>}
        </span>
        {when && <span className="timing">{when}</span>}
        {m.lang && <span>{langName(m.lang)}</span>}
        {m.url && <a href={m.url} target="_blank" rel="noreferrer noopener">Read the fact-check ↗</a>}
      </div>
      {m.also?.length > 0 && (
        <div className="also">
          Also published by{' '}
          {m.also.map((a, i) => (
            <span key={a.url || i}>{i > 0 && ', '}<a href={a.url} target="_blank" rel="noreferrer noopener">{a.org}{a.channel && a.channel !== 'web' ? ` (${a.channel})` : ''}</a></span>
          ))}
        </div>
      )}
    </article>
  );
}

export function NewsCard({ a }) {
  return (
    <article className="card news-item">
      <div className="news-meta">
        <span className="outlet">{a.outlet || 'Unknown outlet'}</span>
        <span>{formatDate(a.date)}{a.dateBasis === 'scraped' ? ' (date collected)' : ''}</span>
        {a.daysFromPost != null && <span>{dayOffsetText(a.daysFromPost)}</span>}
        <Strength level={a.strength} label={a.strengthLabel} />
      </div>
      <h3>{a.url ? <a href={a.url} target="_blank" rel="noreferrer noopener">{a.title || a.url}</a> : a.title}</h3>
      {a.excerpt && <p>{a.excerpt}</p>}
    </article>
  );
}

const IconShield = () => <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true"><path d="M12 3l8 3v6c0 4.5-3.2 8-8 9-4.8-1-8-4.5-8-9V6l8-3z" /><path d="M9 12l2 2 4-4" /></svg>;
const IconNews = () => <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true"><path d="M4 5h13v14H6a2 2 0 01-2-2V5z" /><path d="M17 9h3v8a2 2 0 01-2 2" /><path d="M8 9h5M8 13h5" /></svg>;

export function CheckResults({ data, loading, error, onRetry, text = '', selfId = null }) {
  const [showAll, setShowAll] = useState(false);
  const [showLoose, setShowLoose] = useState(false);
  const [copied, setCopied] = useState(false);
  if (loading) return (
    <div style={{ marginTop: 22 }}>
      <div className="card scanning" role="status" aria-live="polite">
        <div className="scan-line" aria-hidden="true" />
        <b>Checking this text</b>
        <div className="scan-chips">
          <span>Fact-checks from 55+ organisations</span><span>Matching by meaning</span><span>Trusted news archive</span>
        </div>
      </div>
      <SkeletonCards n={2} h={96} />
    </div>
  );
  if (error) return <div style={{ marginTop: 22 }}><Notice kind="error">{error} {onRetry && <button className="btn small" onClick={onRetry} style={{ marginLeft: 8 }}>Try again</button>}</Notice></div>;
  if (!data) return null;
  const fcsAll = data.factchecks.matches;
  const close = fcsAll.filter((m) => m.strength >= 2);
  const artsAll = data.news.articles;
  // only close matches are listed; loosely related ones stay behind one button
  const looseCount = (fcsAll.length - close.length) + artsAll.filter((a) => a.strength < 2).length;
  const fcs = showLoose ? fcsAll : close;
  const arts = showLoose ? artsAll : artsAll.filter((a) => a.strength >= 2);
  const aroundAll = artsAll.filter((a) => a.timing === 'around');
  const backgroundAll = artsAll.filter((a) => a.timing !== 'around');
  const around = arts.filter((a) => a.timing === 'around');
  const background = arts.filter((a) => a.timing !== 'around');
  const strongAround = aroundAll.filter((a) => a.strength >= 2);
  const n = data.news;
  const when = data.anchored ? `around ${formatDate(data.anchor)}` : 'in the last few days';
  const since = formatDate(n.coverageStart);
  const copy = async () => {
    try { await navigator.clipboard.writeText(summaryText(text, close, strongAround.length ? aroundAll : artsAll, data.anchored ? data.anchor : null)); setCopied(true); setTimeout(() => setCopied(false), 2000); } catch { /* clipboard blocked */ }
  };
  const FIRST = 4;
  const shownFcs = showAll ? fcs : fcs.slice(0, FIRST);
  return (
    <div style={{ marginTop: 22 }}>
      {close.length > 0 && <AnswerCard close={close} all={fcsAll.length} onCopy={copy} />}
      <Spread text={text} postedAt={data.anchored ? data.anchor : null} selfId={selfId} />
      {copied && <div className="toast" role="status">Summary copied</div>}
      <div className="statgrid" style={{ gridTemplateColumns: close.length ? '1fr' : 'repeat(auto-fit, minmax(280px, 1fr))' }}>
        {!close.length && <div className="card verdict-line none">
          <div className="vicon"><IconShield /></div>
          <div>
            <div className="faint small">Fact-checks</div>
            {close.length ? (
              <>
                <div className="big">Fact-checkers have covered this</div>
                <div className="muted small">{close.length} close match{close.length > 1 ? 'es' : ''}: {ratingBreakdown(close)}</div>
              </>
            ) : fcsAll.length ? (
              <>
                <div className="big">Only loosely related fact-checks</div>
                <div className="muted small">Nothing says the same thing, but {fcsAll.length} {fcsAll.length === 1 ? 'touches' : 'touch'} on the topic.</div>
              </>
            ) : (
              <>
                <div className="big">No fact-check found</div>
                <div className="muted small">That does not mean it is true. It may simply not have been checked yet.</div>
              </>
            )}
          </div>
        </div>}
        <div className={`card verdict-line ${strongAround.length ? 'found' : 'none'}`}>
          <div className="vicon"><IconNews /></div>
          <div>
            <div className="faint small">In the news</div>
            {n.noCoverage ? (
              <>
                <div className="big">No news archive for that date</div>
                <div className="muted small">Our trusted-news archive starts on {since}, so there is nothing to compare with.</div>
              </>
            ) : strongAround.length ? (
              <>
                <div className="big">Reported by {n.outlets} trusted outlet{n.outlets > 1 ? 's' : ''} {when}</div>
                <div className="muted small">Coverage shows it is being reported, not that it is accurate.{n.backgroundOutlets ? ` ${n.backgroundOutlets} more covered it at other times.` : ''}</div>
              </>
            ) : aroundAll.length || backgroundAll.length ? (
              <>
                <div className="big">{n.backgroundOutlets ? `Covered at other times by ${n.backgroundOutlets} outlet${n.backgroundOutlets > 1 ? 's' : ''}` : 'Related articles only'}</div>
                <div className="muted small">No close match {when}. {n.backgroundOutlets ? 'Earlier or later reports are listed below.' : 'The articles below are on the topic.'}</div>
              </>
            ) : (
              <>
                <div className="big">Not found in trusted news</div>
                <div className="muted small">No similar articles {when}. The archive runs from {since}.</div>
              </>
            )}
          </div>
        </div>
      </div>

      {data.meaningSearch !== 'on'
        ? <Notice kind="warn">Matching by meaning is not fully available right now, so results rely on matching words. Paraphrases may be missed, and some matches may only share keywords.</Notice>
        : data.precision !== 'high' && <Notice kind="warn">The accuracy check on matches is not available right now, so some results may be on the same topic without being the same claim.</Notice>}

      <Timeline fcs={fcs} news={arts} anchored={data.anchored} />


      {fcs.length > 0 && (
        <>
          <div className="section-title"><h2>Fact-checked before</h2><span>{fcs.length} result{fcs.length > 1 ? 's' : ''}, closest first</span></div>
          {shownFcs.map((m) => <FactcheckCard key={m.id} m={m} />)}
          {fcs.length > FIRST && <div className="more"><button type="button" className="btn" onClick={() => setShowAll((v) => !v)}>{showAll ? 'Show fewer' : `Show ${fcs.length - FIRST} more`}</button></div>}
        </>
      )}
      {around.length > 0 && (
        <>
          <div className="section-title"><h2>In the news {when}</h2><span>from trusted outlets</span></div>
          {around.map((a) => <NewsCard key={a.id} a={a} />)}
        </>
      )}
      {background.length > 0 && (
        <>
          <div className="section-title"><h2>{around.length ? 'Other coverage' : 'Coverage at other times'}</h2><span>earlier or later than {data.anchored ? 'this date' : 'the last few days'}</span></div>
          {background.map((a) => <NewsCard key={a.id} a={a} />)}
        </>
      )}
      {looseCount > 0 && <div className="more"><button type="button" className="btn" onClick={() => setShowLoose((v) => !v)}>{showLoose ? 'Hide loosely related results' : `Show ${looseCount} loosely related result${looseCount > 1 ? 's' : ''}`}</button></div>}
      <p className="caveat">{data.precision === 'high' ? 'Each match was read by a second model that judges whether it is about the same claim, not just the same topic. ' : ''}Matches show what fact-checkers and news outlets have published about similar claims. They are not a ruling on the text you checked.</p>
    </div>
  );
}
