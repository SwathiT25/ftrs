import { useEffect, useState } from 'react';
import { api } from '../api.js';
import { formatDate, platformName, timeAgo } from '../format.js';
import { Empty, Notice, SkeletonCards } from '../components/ui.jsx';

const DAYS = [[1, 'Last 24 hours'], [3, 'Last 3 days'], [7, 'Last 7 days'], [14, 'Last 14 days'], [30, 'Last 30 days']];

function Group({ g }) {
  const [open, setOpen] = useState(false);
  const kind = g.kind === 'hashtag_block' ? 'Same hashtag block' : 'Same wording';
  return (
    <div className="card pad pgroup">
      <div className="row" style={{ gap: 8, flexWrap: 'wrap', alignItems: 'baseline' }}>
        <b>{g.accounts} accounts · {g.posts} posts</b>
        <span className="chip">{kind}</span>
        {g.hints.synchronised && <span className="chip hot" title={`${g.densestHour} different accounts posted it within a single hour`}>Posted close together</span>}
        {g.hints.copied && g.kind === 'hashtag_block' && <span className="chip hot" title={`${Math.round(g.sameWording * 100)}% of the posts use the same wording`}>Same wording too</span>}
        {g.hints.widelyUsedTags && <span className="chip calm" title="The median hashtag here is used by 25 or more accounts, so this is probably people covering the same event">Common hashtags: likely a shared event</span>}
      </div>
      <p className="small muted" style={{ margin: '4px 0 6px' }}>
        {g.platforms.map((p) => `${platformName(p.name)} ${p.n}`).join(' · ')} · first {formatDate(g.firstSeen)} · {g.spanHours < 1 ? 'all within an hour' : `spread over ${g.spanHours} h`}
        {g.tagBreadth != null && ` · typical hashtag used by ${g.tagBreadth} accounts`}
      </p>
      {g.tags && <div className="row" style={{ gap: 6, flexWrap: 'wrap' }}>{g.tags.map((t) => <span key={t} className="chip">#{t}</span>)}</div>}
      {g.wording && <q className="small" style={{ display: 'block', marginTop: 4 }}>{g.wording}</q>}
      <button type="button" className="btn" style={{ marginTop: 8 }} onClick={() => setOpen((v) => !v)}>{open ? 'Hide posts' : `Show posts (${g.examples.length}${g.posts > g.examples.length ? ` of ${g.posts}` : ''})`}</button>
      {open && (
        <div className="small" style={{ display: 'grid', gap: 6, marginTop: 8 }}>
          {g.examples.map((x) => (
            <div key={x.id} className="simpost" style={{ cursor: 'default' }}>
              <b>{platformName(x.platform)}</b>{x.author ? ` · ${x.author}` : ''} · {timeAgo(x.at)} ({formatDate(x.at)}){x.url ? <> · <a href={x.url} target="_blank" rel="noreferrer noopener">Open original ↗</a></> : null}
              <div className="muted">{x.snippet}</div>
            </div>
          ))}
        </div>
      )}
    </div>
  );
}

/** Groups of posts by several accounts that share a hashtag block or identical wording. Candidates for a person to judge, never findings. */
export default function PatternsPage() {
  const [days, setDays] = useState(7);
  const [minAccounts, setMinAccounts] = useState(3);
  const [data, setData] = useState(null);
  const [err, setErr] = useState(null);
  const [kind, setKind] = useState('');
  useEffect(() => {
    let live = true;
    setData(null); setErr(null);
    api.patterns({ days, minAccounts }).then((r) => live && setData(r)).catch((e) => live && setErr(e.message));
    return () => { live = false; };
  }, [days, minAccounts]);
  const groups = (data?.groups || []).filter((g) => !kind || g.kind === kind);
  return (
    <div className="page">
      <div className="page-head">
        <h1>Posting patterns</h1>
        <p>Groups of posts from several accounts that carry the same set of hashtags or the same wording. Use them to decide what to look at, not as proof of anything.</p>
      </div>
      <Notice>
        Many accounts posting alike is normal when an event happens, when outlets cross-post, and when the posts were found by the same search. A group is a candidate for a person to judge. It does not show that anyone coordinated.
        Groups whose hashtags are used by many other accounts are marked as likely shared events and ranked lower.
      </Notice>
      <div className="filters" style={{ marginTop: 12 }}>
        <select className="field" value={days} onChange={(e) => setDays(Number(e.target.value))} aria-label="Time range">{DAYS.map(([d, l]) => <option key={d} value={d}>{l}</option>)}</select>
        <select className="field" value={minAccounts} onChange={(e) => setMinAccounts(Number(e.target.value))} aria-label="Minimum accounts">{[3, 5, 8, 12].map((n) => <option key={n} value={n}>At least {n} accounts</option>)}</select>
        <select className="field" value={kind} onChange={(e) => setKind(e.target.value)} aria-label="Kind of pattern">
          <option value="">Both kinds</option><option value="hashtag_block">Same hashtag block</option><option value="same_text">Same wording</option>
        </select>
      </div>
      {err && <Notice kind="error">{err}</Notice>}
      {!data && !err && <SkeletonCards n={4} h={110} />}
      {data && !groups.length && <Empty title="Nothing to show">No group of {minAccounts} or more accounts matches in this period. Try a longer period or fewer accounts.</Empty>}
      {data && groups.length > 0 && <p className="small muted" style={{ margin: '12px 0 8px' }}>{data.total} group{data.total === 1 ? '' : 's'} found; the {Math.min(40, data.total)} most notable are shown, with the likely shared events lower down.</p>}
      <div>{groups.map((g) => <Group key={g.id} g={g} />)}</div>
    </div>
  );
}
