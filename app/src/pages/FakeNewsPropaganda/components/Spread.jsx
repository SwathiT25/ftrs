import { useEffect, useState } from 'react';
import { api } from '../api.js';
import { formatDate } from '../format.js';

const ENT = { political_leader: 'Political leader', government_body: 'Government body', commercial_company: 'Company', military_hardware: 'Military hardware', military_branch_coalition: 'Military group', military_personnel: 'Military personnel', journalist_analyst: 'Journalist', legal_actor: 'Legal actor' };

const titled = (n) => String(n || '').replace(/(^|[\s-])(\p{L})/gu, (m, p, c) => p + c.toUpperCase());   // the tracker stores names in lower case
const labelOf = (l) => ENT[l] || (l ? l.replace(/_/g, ' ').replace(/^./, (c) => c.toUpperCase()) : '');

function Bars({ perDay, small = false }) {
  if (!perDay?.length) return null;
  const max = Math.max(...perDay.map((d) => d.n));
  return (
    <div className="spbars" style={small ? { height: 40, marginTop: 4 } : undefined} role="img" aria-label={`Items per day: ${perDay.map((d) => `${d.day} ${d.n}`).join(', ')}`}>
      {perDay.map((d) => <div key={d.day} className="spbar" title={`${d.day}: ${d.n}`}><i style={{ height: `${Math.max(8, (d.n / max) * 100)}%` }} /><span>{d.day.slice(5)}</span></div>)}
    </div>
  );
}

/** How far the text has spread (similar posts and news by day), how concentrated that is, and which known entities it names. Hidden when the server has it switched off. */
export default function Spread({ text, postedAt, selfId = null }) {
  const [d, setD] = useState(null);
  useEffect(() => {
    let live = true;
    setD(null);
    if (!text) { setD(false); return undefined; }
    api.insights(text, postedAt || undefined, selfId || undefined).then((r) => live && setD(r)).catch(() => live && setD(false));
    return () => { live = false; };
  }, [text, postedAt, selfId]);
  if (d === null) return <div className="card pad small muted" style={{ marginTop: 14 }} role="status">Looking at how this is spreading…</div>;
  if (!d) return null;
  const nP = d.posts?.n || 0, nN = d.news?.n || 0, a = d.amplification;
  if (!d.available && !nN && !d.entities?.length && !d.hashtags?.length) return null;
  const merged = new Map();
  for (const x of d.posts?.perDay || []) merged.set(x.day, (merged.get(x.day) || 0) + x.n);
  for (const x of d.news?.perDay || []) merged.set(x.day, (merged.get(x.day) || 0) + x.n);
  const perDay = [...merged.entries()].sort().map(([day, n]) => ({ day, n }));
  const first = [d.posts?.firstSeen, d.news?.firstSeen].filter(Boolean).sort()[0];
  return (
    <div className="card pad spread" style={{ marginTop: 14 }}>
      <h3 style={{ margin: '0 0 6px' }}>How this is spreading</h3>
      {!d.available && <p className="small muted" style={{ margin: 0 }}>Similar posts could not be searched right now (meaning search is offline).</p>}
      {(nP > 0 || nN > 0) ? (
        <>
          <p style={{ margin: '0 0 8px' }}>
            {nP} similar post{nP === 1 ? '' : 's'} in the last {d.windowDays} days{nN ? ` and ${nN} close news article${nN === 1 ? '' : 's'}` : ''}.
            {first && <> First seen {formatDate(first)}.</>}
            {(d.posts.last24h || d.posts.prev24h) ? <> Posts in the last 24 hours: {d.posts.last24h} (the 24 hours before: {d.posts.prev24h}).</> : null}
          </p>
          <Bars perDay={perDay} />
          {d.tooShort && <p className="small muted" style={{ margin: '4px 0 0' }}>This text has too few words (links, #hashtags and @mentions do not count) to look for similar posts.</p>}
      {d.posts.sources?.length > 0 && <p className="small muted" style={{ margin: '8px 0 0' }}>Posts by platform: {d.posts.sources.map((s) => `${s.name} ${s.n}`).join(' · ')}</p>}
          {d.news.sources?.length > 0 && <p className="small muted" style={{ margin: '4px 0 0' }}>News by outlet: {d.news.sources.map((s) => `${s.name} ${s.n}`).join(' · ')}</p>}
        </>
      ) : d.available ? <p className="small muted" style={{ margin: 0 }}>No similar posts found in the last {d.windowDays} days.</p> : null}
      {d.examples?.some((x) => x.counted) && (
        <details style={{ marginTop: 8 }}>
          <summary className="small">Posts counted as similar</summary>
          <div className="small" style={{ margin: '6px 0 0', display: 'grid', gap: 6 }}>
            {d.examples.filter((x) => x.counted).map((x) => (
              <details key={x.id} className="simpost">
                <summary><b>{x.platform}</b>{x.author ? ` · ${x.author}` : ''} · {formatDate(x.at)}{x.url ? <> · <a href={x.url} target="_blank" rel="noreferrer noopener" onClick={(e) => e.stopPropagation()}>Open original ↗</a></> : null}<span className="muted"> — {x.snippet.slice(0, 90)}…</span></summary>
                <div style={{ padding: '6px 0 2px' }}>
                  <div className="muted">{[x.lang ? `Language: ${x.lang}` : null, x.engagement != null ? `${x.engagement.toLocaleString()} interactions` : null, x.relevance != null ? `Match score ${x.relevance.toFixed(2)}` : null].filter(Boolean).join(' · ')}</div>
                  <div className="postfull" style={{ marginTop: 6, whiteSpace: 'pre-wrap' }}>{x.text}</div>
                  {x.textEn && <div className="postfull" style={{ marginTop: 6, whiteSpace: 'pre-wrap' }}><span className="muted">English translation: </span>{x.textEn}</div>}
                </div>
              </details>
            ))}
          </div>
        </details>
      )}
      {a && nP > 0 && (a.enough ? (
        <p className={`small ${a.flag ? 'amp-flag' : 'muted'}`} style={{ margin: '10px 0 0' }}>
          {a.flag === 'concentrated' && <b>Concentrated: </b>}{a.flag === 'copied' && <b>Mostly copies: </b>}
          One account is behind {Math.round(a.topSourceShare * 100)}% of these posts, about {a.effectiveSources} distinct accounts in effect, and {Math.round(a.copyShare * 100)}% repeat earlier wording word for word.
          This shows how concentrated the posting is. It does not show that anyone coordinated it.
        </p>
      ) : <p className="small muted" style={{ margin: '10px 0 0' }}>Too few similar posts ({a.n}, at least {a.minItems} needed) to say how concentrated they are.</p>)}
      {d.hashtags?.length > 0 && (
        <div style={{ marginTop: 12 }}>
          <div className="small muted">Hashtags in this text, among the posts we hold (last 30 days)</div>
          <div style={{ display: 'grid', gap: 8, marginTop: 4 }}>
            {d.hashtags.map((h) => (
              <div key={h.tag} className="small">
                <b>#{h.tag}</b>{' '}
                {h.posts === 0 ? <span className="muted">not seen in our posts</span> : (
                  <span>
                    {h.posts} post{h.posts === 1 ? '' : 's'} from <b>{h.accounts}</b> account{h.accounts === 1 ? '' : 's'} ({h.breadth}) on {h.platforms.map((p) => `${p.name} ${p.n}`).join(', ')}.
                    {h.accounts > 1 && h.topShare >= 0.5 && <> One account ({h.topAccounts[0].name}) wrote {Math.round(h.topShare * 100)}% of them.</>}
                    {' '}First seen {formatDate(h.firstSeen)}.
                    {(h.accountsLast24h || h.accountsPrev24h) ? <> Accounts using it in the last 24 hours: {h.accountsLast24h} (the 24 hours before: {h.accountsPrev24h}).</> : null}
                    <Bars perDay={h.perDay} small />
                  </span>
                )}
              </div>
            ))}
          </div>
          <p className="small faint" style={{ margin: '6px 0 0' }}>Counts distinct accounts, because one account posting often is not a trend. Our posts were found by keyword searches, so they are a sample, not everything on the platform. See the Patterns page for groups of accounts using the same hashtags.</p>
        </div>
      )}
      {d.entities?.length > 0 && (
        <div style={{ marginTop: 10 }}>
          <div className="small muted">Known names in the text</div>
          <div className="row" style={{ gap: 6, flexWrap: 'wrap', marginTop: 4 }}>{d.entities.map((e) => <span key={e.name} className="chip" title={labelOf(e.label)}>{titled(e.name)}<small style={{ opacity: 0.7 }}> {labelOf(e.label)}</small></span>)}</div>
        </div>
      )}
      <p className="small faint" style={{ margin: '10px 0 0' }}>Similar posts are matched by meaning (same event or topic, not always the same claim). The cut-off is a rough estimate that reviewers are still calibrating, so treat the counts as approximate.</p>
    </div>
  );
}
