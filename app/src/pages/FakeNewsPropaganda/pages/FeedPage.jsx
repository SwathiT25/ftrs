import { useCallback, useEffect, useState } from 'react';
import { api } from '../api.js';
import { compact, langName, platformName, timeAgo, num } from '../format.js';
import { CheckResults, useCheck } from '../components/Results.jsx';
import ReviewPanel from '../components/ReviewPanel.jsx';
import { Drawer, Empty, ModelHint, Notice, ReviewedBadge, SkeletonCards, useDebounced, useScrollTo } from '../components/ui.jsx';
import NewsFeed from './NewsFeed.jsx';

const WINDOWS = [[6, 'Last 6 hours'], [24, 'Last 24 hours'], [72, 'Last 3 days'], [168, 'Last 7 days'], [720, 'Last 30 days']];
const ALL_PLATFORMS = ['telegram', 'twitter', 'x', 'instagram', 'facebook', 'reddit', 'tiktok', 'mastodon', 'truthsocial', 'linkedin', 'snapchat', 'pinterest', 'discord', 'whatsapp', 'baidu_tieba', 'youtube', 'weibo', 'baidu_video', 'chirpwire', 'kashmirfight', 'rocketchat'];
const today = () => new Date().toISOString().slice(0, 10);

function PostCard({ p, onOpen }) {
  return (
    <button className="post" data-p={p.platform} onClick={() => onOpen(p)}>
      <div className="post-top">
        <span className="avatar" data-p={p.platform} aria-hidden="true">{(p.author || platformName(p.platform)).replace(/^[@#]/, '').charAt(0).toUpperCase()}</span>
        <span className="plat" data-p={p.platform}>{platformName(p.platform)}</span>
        {p.author && <span className="author">{p.author}</span>}
        <span>{timeAgo(p.postedAt)}</span>
        {p.lang && <span>{langName(p.lang)}</span>}
        {p.hasEn && <span className="trchip">English translation available</span>}
      </div>
      <p className="body">{p.text}</p>
      <div className="post-foot">
        {p.engagement != null && <span>{compact(p.engagement)} interactions</span>}
        <ReviewedBadge reviews={p.reviews} />
        <ModelHint hint={p.hint} />
        <span className="go">Open →</span>
      </div>
    </button>
  );
}

function PostDrawer({ post, onClose }) {
  const [full, setFull] = useState(null);
  const [err, setErr] = useState(null);
  const [review, setReview] = useState(false);
  const rv = useScrollTo(review);
  const [en, setEn] = useState(false);          // show the stored English translation instead of the original
  const chk = useCheck();
  useEffect(() => { api.post(post.id).then(setFull).catch((e) => setErr(e.message)); }, [post.id]);
  const p = full || post;
  return (
    <Drawer title={`${platformName(post.platform)} post`} onClose={onClose}>
      <div className="row small muted" style={{ marginBottom: 10 }}>
        <span className="plat">{platformName(p.platform)}</span>
        {p.author && <b style={{ color: 'var(--ink)' }}>{p.author}</b>}
        <span>{timeAgo(p.postedAt)}</span>
        {p.lang && <span>{langName(p.lang)}</span>}
        {p.engagement != null && <span>{num(p.engagement)} interactions</span>}
        {p.url && <a href={p.url} target="_blank" rel="noreferrer noopener">View original ↗</a>}
      </div>
      {full && full.lang && !['en', 'und'].includes(full.lang) && (
        <div className="row" style={{ marginBottom: 8 }}>
          <button className="btn" disabled={!full.textEn} onClick={() => setEn((v) => !v)}>{en ? 'Show original' : 'Show English translation'}</button>
          <span className="small muted">{full.textEn ? (en ? 'Machine translation stored with the post.' : '') : 'Not available yet: the source adds translations some hours after a post is collected.'}</span>
        </div>
      )}
      {err ? <Notice kind="error">{err}</Notice> : <div className="card pad postfull">{en && full?.textEn ? full.textEn : p.text}</div>}
      <div className="row" style={{ margin: '16px 0' }}>
        <button className="btn primary" disabled={!full || chk.loading} onClick={() => chk.run(full.text, full.postedAt)}>{chk.loading ? 'Checking…' : 'Fact-check this post'}</button>
        <button className="btn" disabled={!full} onClick={() => setReview((v) => !v)}>{review ? 'Hide review' : 'Review this post'}</button>
      </div>
      <CheckResults data={chk.data} loading={chk.loading} error={chk.error} onRetry={() => chk.run(full.text, full.postedAt)} text={full?.text || ''} selfId={full?.id || null} />
      {review && full && <div ref={rv.ref} className="card pad" style={{ marginTop: 20, scrollMarginTop: 12 }}><ReviewPanel itemRef={full.ref} onSaved={() => {}} onLoaded={rv.again} /></div>}
    </Drawer>
  );
}

function SocialFeed() {
  const [hours, setHours] = useState(24);
  const [custom, setCustom] = useState(false);
  const [from, setFrom] = useState('');
  const [to, setTo] = useState('');
  const [hasMore, setHasMore] = useState(false);
  const [partial, setPartial] = useState(false);
  const [platform, setPlatform] = useState('');
  const [lang, setLang] = useState('');
  const [sort, setSort] = useState('recent');
  const [q, setQ] = useState('');
  const dq = useDebounced(q);
  const [summary, setSummary] = useState(null);
  const [items, setItems] = useState([]);
  const [total, setTotal] = useState(0);
  const [page, setPage] = useState(1);
  const [loading, setLoading] = useState(true);
  const [err, setErr] = useState(null);
  const [open, setOpen] = useState(null);

  useEffect(() => { if (!custom) api.feedSummary(hours, platform).then(setSummary).catch(() => setSummary(null)); }, [hours, custom, platform]);
  // a language the picked platform has no posts in must not stay selected: it would show nothing
  useEffect(() => {
    if (!summary || !lang) return;
    const has = lang === 'none' ? summary.unknown > 0 : (summary.languages || []).some((l) => l.code === lang);
    if (!has) setLang('');
  }, [summary, lang]);

  const load = useCallback((pg, replace) => {
    const c = new AbortController();
    setLoading(true); setErr(null);
    const range = custom ? { from, to: to || from } : { hours };
    if (custom && !from) { setItems([]); setTotal(0); setHasMore(false); setLoading(false); return () => c.abort(); }
    api.feed({ ...range, platform, lang, q: dq, sort, page: pg, size: 20 }, c.signal)
      .then((r) => { setTotal(r.total); setHasMore(!!r.hasMore); setPartial(!!r.partial); setItems((cur) => (replace ? r.items : [...cur, ...r.items])); setPage(pg); setLoading(false); })
      .catch((e) => { if (e.name !== 'AbortError') { setErr(e.message); setLoading(false); } });
    return () => c.abort();
  }, [hours, custom, from, to, platform, lang, dq, sort]);
  useEffect(() => load(1, true), [load]);

  const platforms = custom ? ALL_PLATFORMS.map((p) => ({ platform: p, n: null })) : summary?.platforms || [];
  const all = platforms.reduce((a, p) => a + (p.n || 0), 0);

  return (
    <div className="page">
      <div className="page-head">
        <h1>Live feed<span className="live"><i aria-hidden="true" />Live</span></h1>
        <p>Public posts from social platforms: the last 30 days are always at hand, and you can pick any earlier dates. Open a post to fact-check it or review it.</p>
      </div>

      <div className="pills" role="group" aria-label="Platform">
        <button className={`pill${!platform ? ' on' : ''}`} onClick={() => { setPlatform(''); setLang(''); }}>All{!custom && <small>{compact(all)}</small>}</button>
        {platforms.map((p) => (
          <button key={p.platform} className={`pill${platform === p.platform ? ' on' : ''}`} onClick={() => { setPlatform(platform === p.platform ? '' : p.platform); setLang(''); }}>
            {platformName(p.platform)}{p.n != null && <small>{compact(p.n)}</small>}
          </button>
        ))}
      </div>
      <div className="filters">
        <input className="field search" type="search" placeholder="Search posts" value={q} onChange={(e) => setQ(e.target.value)} aria-label="Search posts" />
        <select className="field" value={custom ? 'custom' : hours} aria-label="Time range"
          onChange={(e) => { if (e.target.value === 'custom') { setCustom(true); if (!from) { setFrom(today()); } } else { setCustom(false); setHours(Number(e.target.value)); } }}>
          {WINDOWS.map(([h, l]) => <option key={h} value={h}>{l}</option>)}
          <option value="custom">Pick dates (any time)</option>
        </select>
        {custom && (
          <>
            <input className="field" type="date" value={from} max={today()} onChange={(e) => { setFrom(e.target.value); if (to && to < e.target.value) setTo(''); }} aria-label="From date" />
            <input className="field" type="date" value={to} min={from || undefined} max={today()} onChange={(e) => setTo(e.target.value)} aria-label="To date (optional)" />
          </>
        )}
        <select className="field" value={lang} onChange={(e) => setLang(e.target.value)} aria-label="Language">
          <option value="">All languages</option>
          {(summary?.languages || []).map((l) => <option key={l.code} value={l.code}>{langName(l.code)} ({compact(l.n)})</option>)}
          {summary?.unknown > 0 && <option value="none">Language not detected ({compact(summary.unknown)})</option>}
        </select>
        <select className="field" value={sort} onChange={(e) => setSort(e.target.value)} aria-label="Sort">
          <option value="recent">Newest first</option>
          <option value="popular">Most interactions</option>
        </select>
      </div>

      {custom && !err && <p className="muted small" style={{ margin: '0 0 12px' }}>Older posts are read directly from the source for the dates you pick (up to 31 days at a time).{partial ? ' Some platforms did not answer in time; try a shorter range.' : ''}</p>}
      {err && <Notice kind="error">{err}</Notice>}
      {loading && !items.length ? <SkeletonCards n={5} h={96} /> : null}
      {!loading && !items.length && !err ? <Empty title="No posts match">Try a wider time range or remove a filter.</Empty> : null}
      <div>{items.map((p) => <PostCard key={p.id} p={p} onOpen={setOpen} />)}</div>
      {hasMore && (
        <div className="more"><button className="btn" disabled={loading} onClick={() => load(page + 1, false)}>{loading ? 'Loading…' : total != null ? `Load more (${num(total - items.length)} left)` : 'Load more'}</button></div>
      )}
      {open && <PostDrawer post={open} onClose={() => setOpen(null)} />}
    </div>
  );
}

export default function FeedPage() {
  const [src, setSrc] = useState(() => (new URLSearchParams(window.location.search).get('src') === 'news' ? 'news' : 'social'));
  return (
    <>
      <div className="page" style={{ paddingBottom: 0 }}>
        <div className="pills" role="group" aria-label="What to show">
          <button className={`pill${src === 'social' ? ' on' : ''}`} onClick={() => setSrc('social')}>Social posts</button>
          <button className={`pill${src === 'news' ? ' on' : ''}`} onClick={() => setSrc('news')}>News</button>
        </div>
      </div>
      {src === 'news' ? <NewsFeed /> : <SocialFeed />}
    </>
  );
}
