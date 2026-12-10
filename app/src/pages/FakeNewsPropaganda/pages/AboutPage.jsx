import { useEffect, useState } from 'react';
import { api } from '../api.js';
import { formatDate, num, timeAgo } from '../format.js';
import { Notice, Spinner } from '../components/ui.jsx';

export default function AboutPage() {
  const [o, setO] = useState(null);
  const [err, setErr] = useState(null);
  useEffect(() => { api.overview().then(setO).catch((e) => setErr(e.message)); }, []);
  const pct = (x) => `${Math.round((x || 0) * 100)}%`;
  return (
    <div className="page">
      <div className="page-head">
        <h1>About the data</h1>
        <p>What Evidence Desk searches, how fresh it is, and how to read the results.</p>
      </div>
      {err && <Notice kind="error">{err}</Notice>}
      {!o && !err && <Spinner label="Loading…" />}
      {o && (
        <>
          <div className="facts">
            <div className="card fact"><h3>Fact-checks</h3><b>{num(o.factchecks.n)}</b>
              <div className="muted small">from {num(o.factchecks.orgs)} organisations in {num(o.factchecks.countries)} countries and {num(o.factchecks.langs)} languages. Newest published {timeAgo(o.factchecks.newest)}.</div></div>
            <div className="card fact"><h3>Trusted news</h3><b>{num(o.news.n)}</b>
              <div className="muted small">articles from {num(o.news.outlets)} outlets, collected since {formatDate(o.news.since)}. Newest {timeAgo(o.news.newest)}.</div></div>
            <div className="card fact"><h3>Live feed</h3><b>{num(o.feed.n)}</b>
              <div className="muted small">recent posts from {num(o.feed.platforms)} platforms, the last {o.feed.windowDays} days always at hand. Older dates are read on request. Newest {timeAgo(o.feed.newest)}.</div></div>
          </div>

          <div className="section-title"><h2>Search by meaning</h2></div>
          <div className="card pad">
            {o.meaningSearch.available ? (
              <>
                <div className="row" style={{ gap: 24 }}>
                  <div className="grow"><div className="small muted">Fact-checks ready</div><div className="bar"><i style={{ width: pct(o.meaningSearch.factchecksReady) }} /></div><div className="small faint">{pct(o.meaningSearch.factchecksReady)}</div></div>
                  <div className="grow"><div className="small muted">News articles ready</div><div className="bar"><i style={{ width: pct(o.meaningSearch.newsReady) }} /></div><div className="small faint">{pct(o.meaningSearch.newsReady)}</div></div>
                </div>
                {o.meaningSearch.indexing && <p className="small muted" style={{ margin: '12px 0 0' }}>New items are still being prepared. Until then, results also rely on matching words.</p>}
              </>
            ) : <Notice kind="warn">Meaning search is offline right now. Results use matching words only.</Notice>}
          </div>

          <div className="prose">
            <h2>How to read a result</h2>
            <p><b>Very close, Close, Related</b> describe how much a fact-check or article says the same thing as your text. They are not a score of truth.</p>
            <p><b>Ratings</b> (True, Misleading, False) come from the fact-checking organisation. Where an organisation did not publish a clear rating, we summarise it from the article and say so on the card.</p>
            <p>The same story is often published on a website, Telegram and Instagram. We show it once and list the other places under “Also published by”.</p>
            <h2>What this does not do</h2>
            <p>Finding no match does not mean a claim is true, only that no fact-checker or trusted outlet we search has covered it. News coverage shows something is being reported, not that it is accurate.</p>
            <p><b>Dates matter.</b> News is judged against the date the text appeared: from two days before to five days after counts as “around the time”, and earlier or later reports are shown separately as background. The trusted-news archive begins on the date shown above; for earlier dates there is nothing to compare with, and we say so. Fact-checks of any age are matched and show how they relate in time to the text.</p>
            <h2>Reviews</h2>
            <p>Reviewers label texts with a verdict, the claims worth checking and any propaganda wording. Labels are kept as a history, never overwritten, and are stored in the platform database.</p>
          </div>
        </>
      )}
    </div>
  );
}
