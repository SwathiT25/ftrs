import { useEffect, useState } from 'react';
import { api } from '../api.js';
import { langName, num, formatDate } from '../format.js';
import { FactcheckCard } from '../components/Results.jsx';
import { Drawer, Empty, Notice, Pager, RatingBadge, SkeletonCards, Spinner, useDebounced } from '../components/ui.jsx';

function Detail({ id, onClose, onOpen }) {
  const [d, setD] = useState(null);
  const [err, setErr] = useState(null);
  useEffect(() => { setD(null); setErr(null); api.factcheck(id).then(setD).catch((e) => setErr(e.message)); }, [id]);
  return (
    <Drawer title="Fact-check" onClose={onClose}>
      {err && <Notice kind="error">{err}</Notice>}
      {!d && !err && <Spinner label="Loading…" />}
      {d && (
        <div className="stack">
          <div className="row"><RatingBadge rating={d.rating} /><b>{d.org}</b><span className="muted small">{formatDate(d.published)}</span>{d.lang && <span className="muted small">{langName(d.lang)}</span>}</div>
          <h2 style={{ fontSize: 22 }}>{d.title}</h2>
          {d.claim && <div className="card pad"><div className="faint small">The claim</div><div>{d.claim}</div></div>}
          {d.ratingNote && d.ratingBy === 'fact_checker' && <div className="muted">The fact-checker’s verdict: <b>{d.ratingNote}</b></div>}
          {d.summary && <p style={{ margin: 0 }}>{d.summary}</p>}
          {d.body && d.body !== d.summary && <details><summary className="muted" style={{ cursor: 'pointer' }}>Read the opening of the article</summary><p className="muted" style={{ whiteSpace: 'pre-wrap' }}>{d.body}</p></details>}
          <div className="small faint">
            {d.ratingBy === 'fact_checker' ? 'This rating was given by the fact-checker.' : d.ratingBy === 'auto' ? 'This rating was summarised automatically from the article.' : 'The fact-checker gave no rating.'}
          </div>
          {d.url && <a className="btn primary" href={d.url} target="_blank" rel="noreferrer noopener">Read the full fact-check ↗</a>}
          {d.also?.length > 0 && <div className="small muted">Also published by {d.also.map((a, i) => <span key={a.url || i}>{i > 0 && ', '}<a href={a.url} target="_blank" rel="noreferrer noopener">{a.org}{a.channel !== 'web' ? ` (${a.channel})` : ''}</a></span>)}</div>}
          {d.related?.length > 0 && (
            <>
              <h3 style={{ marginTop: 10 }}>Related fact-checks</h3>
              {d.related.map((m) => <FactcheckCard key={m.id} m={m} onOpen={onOpen} />)}
            </>
          )}
        </div>
      )}
    </Drawer>
  );
}

export default function FactchecksPage() {
  const [facets, setFacets] = useState(null);
  const [q, setQ] = useState('');
  const dq = useDebounced(q);
  const [ratings, setRatings] = useState([]);
  const [org, setOrg] = useState('');
  const [lang, setLang] = useState('');
  const [country, setCountry] = useState('');
  const [from, setFrom] = useState('');
  const [to, setTo] = useState('');
  const [page, setPage] = useState(1);
  const [res, setRes] = useState(null);
  const [loading, setLoading] = useState(true);
  const [err, setErr] = useState(null);
  const [open, setOpen] = useState(null);
  const [showFilters, setShowFilters] = useState(false);

  useEffect(() => { api.facets().then(setFacets).catch(() => {}); }, []);
  useEffect(() => { setPage(1); }, [dq, ratings, org, lang, country, from, to]);
  useEffect(() => {
    const c = new AbortController();
    setLoading(true); setErr(null);
    api.factchecks({ q: dq, rating: ratings, org, lang, country, from, to, page, size: 20 }, c.signal)
      .then((r) => { setRes(r); setLoading(false); window.scrollTo({ top: 0 }); })
      .catch((e) => { if (e.name !== 'AbortError') { setErr(e.message); setLoading(false); } });
    return () => c.abort();
  }, [dq, ratings, org, lang, country, from, to, page]);

  const toggle = (c) => setRatings((r) => (r.includes(c) ? r.filter((x) => x !== c) : [...r, c]));
  const active = ratings.length + (org ? 1 : 0) + (lang ? 1 : 0) + (country ? 1 : 0) + (from ? 1 : 0) + (to ? 1 : 0);
  const clear = () => { setRatings([]); setOrg(''); setLang(''); setCountry(''); setFrom(''); setTo(''); };

  return (
    <div className="page">
      <div className="page-head">
        <h1>Fact-checks</h1>
        <p>{facets ? `${num(facets.ratings.reduce((a, r) => a + r.n, 0))} fact-checks from ${facets.orgs.length}+ organisations.` : 'Search the fact-checks published by newsrooms and verification groups.'} Search by words or by meaning.</p>
      </div>
      <div className="lib-layout">
        <aside className="side">
          <input className="field" type="search" placeholder="Search fact-checks" value={q} onChange={(e) => setQ(e.target.value)} aria-label="Search fact-checks" />
          <button className="btn small only-mobile" style={{ marginTop: 10 }} onClick={() => setShowFilters((v) => !v)}>{showFilters ? 'Hide filters' : `Filters${active ? ` (${active})` : ''}`}</button>
          <div className={`side-cards${showFilters ? ' open' : ''}`} style={{ marginTop: 16 }}>
            <div className="grp"><h4>Rating</h4>
              {(facets?.ratings || []).map((r) => (
                <label key={r.code} className="opt"><input type="checkbox" checked={ratings.includes(r.code)} onChange={() => toggle(r.code)} />{r.label}<small>{num(r.n)}</small></label>
              ))}
            </div>
            <div className="grp"><h4>Fact-checker</h4>
              <select className="field" style={{ width: '100%' }} value={org} onChange={(e) => setOrg(e.target.value)} aria-label="Fact-checker">
                <option value="">All</option>
                {(facets?.orgs || []).map((o) => <option key={o.org} value={o.org}>{o.org} ({num(o.n)})</option>)}
              </select>
            </div>
            <div className="grp"><h4>Language</h4>
              <select className="field" style={{ width: '100%' }} value={lang} onChange={(e) => setLang(e.target.value)} aria-label="Language">
                <option value="">All</option>
                {(facets?.languages || []).map((l) => <option key={l.code} value={l.code}>{langName(l.code)} ({num(l.n)})</option>)}
              </select>
            </div>
            <div className="grp"><h4>Country</h4>
              <select className="field" style={{ width: '100%' }} value={country} onChange={(e) => setCountry(e.target.value)} aria-label="Country">
                <option value="">All</option>
                {(facets?.countries || []).map((l) => <option key={l.code} value={l.code}>{l.code} ({num(l.n)})</option>)}
              </select>
            </div>
            <div className="grp"><h4>Published</h4>
              <div className="stack" style={{ '--gap': '8px' }}>
                <input className="field" type="date" value={from} onChange={(e) => setFrom(e.target.value)} aria-label="From date" />
                <input className="field" type="date" value={to} onChange={(e) => setTo(e.target.value)} aria-label="To date" />
              </div>
            </div>
            {active > 0 && <button className="btn small ghost" onClick={clear} style={{ marginTop: 12 }}>Clear filters</button>}
          </div>
        </aside>
        <section aria-live="polite">
          {err && <Notice kind="error">{err}</Notice>}
          {loading && !res ? <SkeletonCards n={5} h={130} /> : null}
          {res && (
            <>
              <div className="muted small" style={{ marginBottom: 10 }}>
                {res.mode === 'search' ? `${num(res.total)} result${res.total === 1 ? '' : 's'} for “${dq}”, best match first` : `${num(res.total)} fact-checks, newest first`}
                {loading && <> · <Spinner /></>}
              </div>
              {!res.items.length ? <Empty title="No fact-checks found">Try different words, or remove a filter.</Empty> : res.items.map((m) => <FactcheckCard key={m.id} m={m} onOpen={setOpen} />)}
              <Pager page={res.page} size={res.size} total={Math.min(res.total, res.mode === 'search' ? 100 : 10000)} onPage={setPage} />
            </>
          )}
        </section>
      </div>
      {open && <Detail id={open} onClose={() => setOpen(null)} onOpen={setOpen} />}
    </div>
  );
}
