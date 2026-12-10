import { useCallback, useEffect, useState } from 'react';
import { NavLink } from 'react-router-dom';
import { api } from '../api.js';
import { BASE } from '../base.js';
import { langName, num, platformName, timeAgo } from '../format.js';
import ReviewPanel from '../components/ReviewPanel.jsx';
import { Empty, ModelHint, Notice, SkeletonCards } from '../components/ui.jsx';
import { NameForm, useReviewer } from '../reviewer.jsx';
import { useAuth } from '../auth.jsx';

export default function ReviewPage() {
  const { name, clear, signedIn } = useReviewer();
  const auth = useAuth();
  const [stats, setStats] = useState(null);
  const [queue, setQueue] = useState(null);
  const [err, setErr] = useState(null);
  const [platform, setPlatform] = useState('');
  const [lang, setLang] = useState('');
  const [current, setCurrent] = useState(null);

  const loadStats = useCallback(() => api.reviewStats().then(setStats).catch(() => {}), []);
  const loadQueue = useCallback(() => {
    setQueue(null); setErr(null);
    return api.reviewQueue({ platform, lang, limit: 10 }).then((r) => { setQueue(r.items); setCurrent((c) => (c && r.items.some((i) => i.ref === c) ? c : r.items[0]?.ref || null)); }).catch((e) => setErr(e.message));
  }, [platform, lang]);

  useEffect(() => { if (name) { loadStats(); loadQueue(); } }, [name, loadStats, loadQueue]);

  const next = () => {
    loadStats();
    setQueue((q) => {
      const rest = (q || []).filter((i) => i.ref !== current);
      setCurrent(rest[0]?.ref || null);
      if (rest.length < 3) setTimeout(loadQueue, 0);
      return rest;
    });
  };

  if (!name) return <div className="page"><div className="page-head"><h1>Review</h1><p>Help build a trusted set of labelled examples.</p></div><div style={{ maxWidth: 440 }}><NameForm /></div></div>;

  return (
    <div className="page">
      <div className="page-head row" style={{ alignItems: 'flex-end' }}>
        <div className="grow">
          <h1>Review</h1>
          <p>Read a post, mark the claims and any propaganda wording, and give your verdict. Your labels become training data for future models.</p>
        </div>
        <div className="row">
          {signedIn && auth.user?.role === 'admin' && <NavLink className="btn small" to={`${BASE}/admin`}>Team</NavLink>}
        </div>
      </div>

      {stats && (
        <div className="statgrid">
          <div className="card stat"><b>{num(stats.mine.labels)}</b><span>labelled by you</span></div>
          <div className="card stat"><b>{num(stats.itemsLabelled)}</b><span>texts labelled by everyone</span></div>
          <div className="card stat"><b>{num(stats.doubleLabelled)}</b><span>labelled by two or more people</span></div>
          <div className="card stat"><b>{num(stats.claimSpans + stats.propagandaSpans)}</b><span>claims and propaganda marks</span></div>
        </div>
      )}

      <div className="filters">
        <select className="field" value={platform} onChange={(e) => setPlatform(e.target.value)} aria-label="Platform">
          <option value="">All platforms</option>
          {['telegram', 'twitter', 'x', 'instagram', 'facebook', 'reddit', 'tiktok', 'mastodon', 'truthsocial', 'linkedin', 'snapchat', 'whatsapp'].map((p) => <option key={p} value={p}>{platformName(p)}</option>)}
        </select>
        <select className="field" value={lang} onChange={(e) => setLang(e.target.value)} aria-label="Language">
          <option value="">All languages</option>
          {['en', 'hi', 'bn', 'ur', 'ta', 'te', 'ml', 'mr', 'gu', 'pa'].map((l) => <option key={l} value={l}>{langName(l)}</option>)}
        </select>
        <span className="muted small" style={{ marginLeft: 'auto' }}>Reviewing as <b>{name}</b>{clear && <> · <button className="btn small ghost" onClick={clear}>Change</button></>}</span>
      </div>

      {err && <Notice kind="error">{err}</Notice>}
      <div className="rv-layout">
        <div>
          {!queue ? <SkeletonCards n={4} h={80} /> : !queue.length ? <Empty title="Nothing waiting">No posts match these filters right now. Try another platform or language.</Empty> : queue.map((i) => (
            <button key={i.ref} className={`qitem${current === i.ref ? ' on' : ''}`} onClick={() => setCurrent(i.ref)}>
              <div className="row small muted"><span className="plat">{platformName(i.platform)}</span><span>{timeAgo(i.postedAt)}</span>{i.lang && <span>{langName(i.lang)}</span>}{i.reviews > 0 && <span>{i.reviews} review{i.reviews > 1 ? 's' : ''}</span>}<ModelHint hint={i.hint} /></div>
              <p>{i.snippet}</p>
            </button>
          ))}
        </div>
        <div className="card pad">
          {current ? <ReviewPanel key={current} itemRef={current} onSaved={() => setTimeout(next, 700)} onSkipped={next} saveLabel="Save and next" /> : <Empty title="Pick a post">Choose one from the list to start.</Empty>}
        </div>
      </div>
    </div>
  );
}
