import { Fragment, useEffect, useMemo, useState } from 'react';
import { api } from '../api.js';
import { formatDate, num, platformName, timeAgo } from '../format.js';
import { Empty, Notice, SkeletonCards } from '../components/ui.jsx';

const VERDICT = { LEGIT: 'True', MISLEADING: 'Misleading', FAKE: 'False', INCONCLUSIVE: "Can't tell", PROPAGANDA: 'Propaganda' };
const SORTS = { labels: 'Most labels', active: 'Most active time', recent: 'Most recently seen', rate: 'Labels per active hour' };

/** 125 minutes -> "2 h 05 min" */
const duration = (m) => (!m ? '0 min' : m < 60 ? `${m} min` : `${Math.floor(m / 60)} h ${String(m % 60).padStart(2, '0')} min`);
const last = (p) => p.lastSeen || p.lastLabelAt || '';

function Recent({ id }) {
  const [rows, setRows] = useState(null);
  const [err, setErr] = useState(null);
  useEffect(() => { api.adminLabels({ reviewer: id, limit: 15 }).then((r) => setRows(r.items)).catch((e) => setErr(e.message)); }, [id]);
  if (err) return <Notice kind="error">{err}</Notice>;
  if (!rows) return <SkeletonCards n={2} h={46} />;
  if (!rows.length) return <p className="muted small" style={{ margin: 0 }}>No labels yet.</p>;
  return (
    <div className="stack" style={{ gap: 8 }}>
      {rows.map((r) => (
        <div key={r.id} className="small">
          <b>{VERDICT[r.verdict] || r.verdict}</b>
          <span className="muted"> · {r.kind === 'pasted' ? 'pasted text' : platformName(r.platform)} · {timeAgo(r.at)} ({formatDate(r.at)}) · {r.claimMarks} claim mark{r.claimMarks === 1 ? '' : 's'}, {r.propagandaMarks} propaganda mark{r.propagandaMarks === 1 ? '' : 's'}, {r.matchJudgments} match judgment{r.matchJudgments === 1 ? '' : 's'}</span>
          <div className="muted">{r.snippet}</div>
        </div>
      ))}
    </div>
  );
}

/** For administrators: every reviewer, what they labelled, and for how long they were active. */
export default function AdminPage() {
  const [data, setData] = useState(null);
  const [err, setErr] = useState(null);
  const [sort, setSort] = useState('labels');
  const [open, setOpen] = useState(null);

  const load = () => { setErr(null); api.adminReviewers().then(setData).catch((e) => setErr(e.message)); };
  useEffect(() => { load(); }, []);

  const rows = useMemo(() => {
    const list = [...(data?.reviewers || [])];
    const key = { labels: (p) => p.labels, active: (p) => p.activeMinutes, recent: (p) => last(p), rate: (p) => p.labelsPerActiveHour ?? -1 }[sort];
    return list.sort((a, b) => (key(b) > key(a) ? 1 : key(b) < key(a) ? -1 : 0));
  }, [data, sort]);

  return (
    <div className="page">
      <div className="page-head">
        <h1>Team</h1>
        <p>Who is reviewing, how much they have labelled and for how long they have been active. Only administrators see this page.</p>
      </div>
      {err && <Notice kind="error">{err}</Notice>}
      {!data && !err && <SkeletonCards n={3} h={90} />}
      {data && (
        <>
          <div className="statgrid">
            <div className="card stat"><b>{num(data.totals.reviewers)}</b><span>reviewers</span></div>
            <div className="card stat"><b>{num(data.totals.labels)}</b><span>labels in total</span></div>
            <div className="card stat"><b>{duration(data.totals.activeMinutes)}</b><span>active time, all reviewers</span></div>
          </div>

          <div className="filters">
            <select className="field" value={sort} onChange={(e) => setSort(e.target.value)} aria-label="Sort reviewers by">
              {Object.entries(SORTS).map(([k, l]) => <option key={k} value={k}>{l}</option>)}
            </select>
            <button type="button" className="btn small" onClick={load}>Refresh</button>
          </div>

          {!rows.length ? <Empty title="No reviewers yet">Nobody has signed in or labelled anything yet.</Empty> : (
            <div className="tablewrap card">
              <table className="tbl">
                <thead>
                  <tr>
                    <th>Reviewer</th><th>Labels</th><th>Skipped</th><th>Claim marks</th><th>Propaganda marks</th><th>Match judgments</th>
                    <th title="Model suggestions accepted / rejected">Suggestions ✓ / ✗</th><th>Last 7 days</th><th>Active time</th><th>Labels per active hour</th><th>Last seen</th>
                  </tr>
                </thead>
                <tbody>
                  {rows.map((p) => (
                    <Fragment key={p.id}>
                      <tr className={`clickrow${open === p.id ? ' on' : ''}`} onClick={() => setOpen(open === p.id ? null : p.id)} tabIndex={0} onKeyDown={(e) => { if (e.key === 'Enter') setOpen(open === p.id ? null : p.id); }} aria-expanded={open === p.id}>
                        <td>
                          <b>{p.fullName || p.username}</b>
                          <div className="small muted">@{p.username}{p.role === 'admin' && <> · <span className="chip">Admin</span></>}{!p.signedIn && <> · <span className="chip" title="Labelled under a typed name before sign-in was switched on">older label name</span></>}</div>
                        </td>
                        <td><b>{num(p.labels)}</b>{Object.keys(p.byVerdict).length > 0 && <div className="small muted">{Object.entries(p.byVerdict).map(([v, n]) => `${VERDICT[v] || v} ${n}`).join(' · ')}</div>}</td>
                        <td>{num(p.skipped)}</td><td>{num(p.claimMarks)}</td><td>{num(p.propagandaMarks)}</td><td>{num(p.matchJudgments)}</td>
                        <td>{num(p.suggestionsAccepted)} / {num(p.suggestionsRejected)}</td>
                        <td>{num(p.labels7d)}</td>
                        <td>{duration(p.activeMinutes)}<div className="small muted">{duration(p.activeMinutes7d)} in 7 days</div></td>
                        <td>{p.labelsPerActiveHour ?? <span className="muted" title="Needs at least 10 active minutes">–</span>}</td>
                        <td>{last(p) ? timeAgo(last(p)) : '–'}</td>
                      </tr>
                      {open === p.id && <tr className="detail"><td colSpan={11}><Recent id={p.id} /></td></tr>}
                    </Fragment>
                  ))}
                </tbody>
              </table>
            </div>
          )}
          <p className="small faint" style={{ marginTop: 10 }}>
            Active time counts each minute in which the person had this tab open and visible and used the page (clicks, typing or scrolling), plus any minute in which they opened or saved a review.
            It is not a time sheet: reading away from the screen is not counted. Labels are each reviewer's latest version of a label.
          </p>
        </>
      )}
    </div>
  );
}
