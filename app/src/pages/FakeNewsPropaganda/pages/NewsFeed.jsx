import { useCallback, useEffect, useState } from 'react';
import { api } from '../api.js';
import { compact, langName, timeAgo, num, formatDate } from '../format.js';
import { CheckResults, useCheck } from '../components/Results.jsx';
import { Drawer, Empty, ModelHint, Notice, ReviewedBadge, SkeletonCards, useDebounced, useScrollTo } from '../components/ui.jsx';
import ReviewPanel from '../components/ReviewPanel.jsx';

const WINDOWS = [[6, 'Last 6 hours'], [24, 'Last 24 hours'], [72, 'Last 3 days'], [168, 'Last 7 days'], [720, 'Last 30 days']];
const checkText = (a) => `${a.title || ''}${a.excerpt ? '. ' + a.excerpt : ''}`.slice(0, 1500);

function NewsRow({ a, onOpen }) {
  return (
    <button className="post" data-p="news" onClick={() => onOpen(a)}>
      <div className="post-top">
        <span className="avatar" data-p="news" aria-hidden="true">{(a.outlet || 'N').replace(/^www\./, '').charAt(0).toUpperCase()}</span>
        <span className="plat" data-p="news">{(a.outlet || 'News').replace(/^www\./, '')}</span>
        <span>{timeAgo(a.publishedAt)}</span>
        {a.lang && <span>{langName(a.lang)}</span>}
        {a.country && <span>{a.country}</span>}
      </div>
      <p className="body"><b>{a.title}</b>{a.excerpt ? <><br />{a.excerpt}</> : null}</p>
      <div className="post-foot"><ReviewedBadge reviews={a.reviews} /><ModelHint hint={a.hint} /><span className="go">Open →</span></div>
    </button>
  );
}

function NewsDrawer({ item, onClose }) {
  const [full, setFull] = useState(null);
  const [review, setReview] = useState(false);
  const rv = useScrollTo(review);
  const chk = useCheck();
  useEffect(() => { api.newsItem(item.id).then(setFull).catch(() => setFull(item)); }, [item]);
  const a = full || item;
  return (
    <Drawer title="News article" onClose={onClose}>
      <div className="row small muted" style={{ marginBottom: 10 }}>
        <span className="plat">{(a.outlet || '').replace(/^www\./, '')}</span>
        <span>{formatDate(a.publishedAt)}{a.dateBasis === 'collected' ? ' (date collected)' : ''}</span>
        {a.lang && <span>{langName(a.lang)}</span>}
        {a.url && <a href={a.url} target="_blank" rel="noreferrer noopener">Open article ↗</a>}
      </div>
      <div className="card pad postfull"><b>{a.title}</b>{a.excerpt ? <><br /><br />{a.excerpt}</> : null}</div>
      <div className="row" style={{ margin: '16px 0' }}>
        <button className="btn primary" disabled={!full || chk.loading} onClick={() => chk.run(checkText(full), full.publishedAt)}>{chk.loading ? 'Checking…' : 'Fact-check this article'}</button>
        <button className="btn" disabled={!full} onClick={() => setReview((v) => !v)}>{review ? 'Hide review' : 'Review this article'}</button>
      </div>
      <CheckResults data={chk.data} loading={chk.loading} error={chk.error} onRetry={() => chk.run(checkText(full), full.publishedAt)} text={full ? checkText(full) : ''} />
      {review && full && <div ref={rv.ref} className="card pad" style={{ marginTop: 20, scrollMarginTop: 12 }}><ReviewPanel itemRef={`news:${full.id}`} onSaved={() => {}} onLoaded={rv.again} /></div>}
    </Drawer>
  );
}

export default function NewsFeed() {
  const [hours, setHours] = useState(24);
  const [outlet, setOutlet] = useState('');
  const [q, setQ] = useState('');
  const dq = useDebounced(q);
  const [outlets, setOutlets] = useState([]);
  const [items, setItems] = useState([]);
  const [total, setTotal] = useState(0);
  const [page, setPage] = useState(1);
  const [hasMore, setHasMore] = useState(false);
  const [loading, setLoading] = useState(true);
  const [err, setErr] = useState(null);
  const [open, setOpen] = useState(null);

  useEffect(() => { api.newsOutlets(hours).then((r) => setOutlets(r.outlets || [])).catch(() => setOutlets([])); }, [hours]);
  const load = useCallback((pg, replace) => {
    const c = new AbortController();
    setLoading(true); setErr(null);
    api.news({ hours, outlet, q: dq, page: pg, size: 20 }, c.signal)
      .then((r) => { setTotal(r.total); setHasMore(!!r.hasMore); setItems((cur) => (replace ? r.items : [...cur, ...r.items])); setPage(pg); setLoading(false); })
      .catch((e) => { if (e.name !== 'AbortError') { setErr(e.message); setLoading(false); } });
    return () => c.abort();
  }, [hours, outlet, dq]);
  useEffect(() => load(1, true), [load]);

  const all = outlets.reduce((s, o) => s + o.n, 0);
  return (
    <div className="page">
      <div className="page-head">
        <h1>Live news<span className="live"><i aria-hidden="true" />Live</span></h1>
        <p>Articles from the trusted news outlets we collect, newest first. Open one to fact-check it.</p>
      </div>
      <div className="pills" role="group" aria-label="Outlet">
        <button className={`pill${!outlet ? ' on' : ''}`} onClick={() => setOutlet('')}>All<small>{compact(all)}</small></button>
        {outlets.slice(0, 10).map((o) => <button key={o.outlet} className={`pill${outlet === o.outlet ? ' on' : ''}`} onClick={() => setOutlet(outlet === o.outlet ? '' : o.outlet)}>{o.outlet.replace(/^www\./, '')}<small>{compact(o.n)}</small></button>)}
      </div>
      <div className="filters">
        <select className="field" value={outlet} onChange={(e) => setOutlet(e.target.value)} aria-label="Outlet">
          <option value="">All {outlets.length} outlets in this period</option>
          {[...outlets].sort((a, b) => a.outlet.localeCompare(b.outlet)).map((o) => <option key={o.outlet} value={o.outlet}>{o.outlet.replace(/^www\./, '')} ({compact(o.n)})</option>)}
        </select>
      </div>
      <div className="filters">
        <input className="field search" type="search" placeholder="Search articles" value={q} onChange={(e) => setQ(e.target.value)} aria-label="Search articles" />
        <select className="field" value={hours} aria-label="Time range" onChange={(e) => setHours(Number(e.target.value))}>{WINDOWS.map(([h, l]) => <option key={h} value={h}>{l}</option>)}</select>
      </div>
      {err && <Notice kind="error">{err}</Notice>}
      {loading && !items.length ? <SkeletonCards n={5} h={96} /> : null}
      {!loading && !items.length && !err ? <Empty title="No articles match">Try a wider time range or remove a filter.</Empty> : null}
      <div>{items.map((a) => <NewsRow key={a.id} a={a} onOpen={setOpen} />)}</div>
      {hasMore && <div className="more"><button className="btn" disabled={loading} onClick={() => load(page + 1, false)}>{loading ? 'Loading…' : `Load more (${num(total - items.length)} left)`}</button></div>}
      {open && <NewsDrawer item={open} onClose={() => setOpen(null)} />}
    </div>
  );
}
