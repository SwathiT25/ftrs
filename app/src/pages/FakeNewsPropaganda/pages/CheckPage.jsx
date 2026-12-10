import { useEffect, useState } from 'react';
import { useLocation, useSearchParams } from 'react-router-dom';
import { CheckResults, useCheck } from '../components/Results.jsx';
import ReviewPanel from '../components/ReviewPanel.jsx';
import { useScrollTo } from '../components/ui.jsx';

const MAX = 5000;
const EXAMPLES = ['Free laptops for all students under a new government scheme', 'Video shows a mosque being demolished in Delhi', 'Drinking hot lemon water cures cancer', 'Modi announces free 5G recharge for every citizen'];

export default function CheckPage() {
  const loc = useLocation();
  const [params, setParams] = useSearchParams();
  const seed = loc.state?.text || params.get('q') || '';
  const [text, setText] = useState(seed);
  const [asked, setAsked] = useState('');
  const [day, setDay] = useState(loc.state?.postedAt ? String(loc.state.postedAt).slice(0, 10) : params.get('d') || '');
  const [review, setReview] = useState(!!loc.state?.review);   // "Send to review" from the chat opens the review panel with the check
  const rv = useScrollTo(review);
  const chk = useCheck();
  const ready = text.trim().length >= 8;

  const submit = (e) => {
    e?.preventDefault();
    if (!ready || chk.loading) return;
    setAsked(text.trim()); setReview(false);
    if (text.trim().length <= 400) setParams(day ? { q: text.trim(), d: day } : { q: text.trim() }, { replace: true });   // a short claim becomes a shareable link
    chk.run(text.trim(), loc.state?.postedAt, day || undefined);
  };
  useEffect(() => { if (seed) { setAsked(seed.trim()); chk.run(seed.trim(), loc.state?.postedAt, day || undefined); } /* eslint-disable-next-line */ }, []);

  return (
    <>
      <section className="banner">
        <div className="banner-in">
          <h1>Is it true? See what fact-checkers and the news say.</h1>
          <p>Paste a post, message or headline. We find fact-checks that cover the same claim and similar reporting from trusted outlets.</p>
          <div className="pillrow"><span>Fact-checks from 55+ organisations</span><span>Trusted news coverage</span></div>
        </div>
      </section>
    <div className="page pull">
      <form className="card fcd-hero" onSubmit={submit}>
        <label htmlFor="claim" className="sr">Text to check</label>
        <textarea id="claim" className="field" value={text} maxLength={MAX} onChange={(e) => setText(e.target.value)}
          onKeyDown={(e) => { if ((e.metaKey || e.ctrlKey) && e.key === 'Enter') submit(e); }}
          placeholder="Paste or type the claim you want to check." />
        <div className="hero-actions">
          <button className="btn primary" type="submit" disabled={!ready || chk.loading}>{chk.loading ? 'Checking…' : 'Check this claim'}</button>
          {!text && navigator.clipboard?.readText && <button className="btn" type="button" onClick={async () => { try { const t = await navigator.clipboard.readText(); if (t) setText(t.slice(0, MAX)); } catch { /* clipboard blocked */ } }}>Paste from clipboard</button>}
          {text && <button className="btn" type="button" onClick={() => { setText(''); chk.reset(); setAsked(''); setReview(false); setParams({}, { replace: true }); }}>Clear</button>}
          <label className="datefield" title="Matching news is judged around this date. Leave empty for today.">
            <span>When did this appear?</span>
            <input type="date" className="field" value={day} max={new Date().toISOString().slice(0, 10)} onChange={(e) => setDay(e.target.value)} aria-label="Date the text appeared (optional)" />
          </label>
          <span className="count">{text.length.toLocaleString()} / {MAX.toLocaleString()}</span>
        </div>
        {!text && !chk.data && (
          <div className="examples">
            <span className="lbl">Try an example</span>
            {EXAMPLES.map((e) => <button key={e} type="button" className="example" onClick={() => { setText(e); setAsked(e); setParams({ q: e }, { replace: true }); chk.run(e, undefined, day || undefined); }}>{e}</button>)}
          </div>
        )}
      </form>

      <CheckResults data={chk.data} loading={chk.loading} error={chk.error} onRetry={submit} text={asked} />

      {chk.data && (
        <div className="card pad" style={{ marginTop: 22 }}>
          <div className="row">
            <div className="grow">
              <h3>Help improve the data</h3>
              <p className="muted small" style={{ margin: '4px 0 0' }}>Give your own verdict and mark the claims and propaganda wording in this text. Reviewed texts become training data.</p>
            </div>
            <button className="btn" onClick={() => setReview((v) => !v)}>{review ? 'Hide' : 'Review this text'}</button>
          </div>
          {review && <div ref={rv.ref} style={{ marginTop: 18, scrollMarginTop: 84 }}><ReviewPanel key={chk.data.reviewRef} itemRef={chk.data.reviewRef} text={asked} onLoaded={rv.again} /></div>}
        </div>
      )}
    </div>
    </>
  );
}
