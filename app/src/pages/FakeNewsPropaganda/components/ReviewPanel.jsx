import { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import { api } from '../api.js';
import { cpLen, cpSlice, platformName, timeAgo, langName } from '../format.js';
import { Notice, Spinner } from './ui.jsx';
import { NameForm, useReviewer } from '../reviewer.jsx';

let taxonomyPromise;
const loadTaxonomy = () => (taxonomyPromise ||= api.taxonomy().catch((e) => { taxonomyPromise = null; throw e; }));

/** Splits text into pieces at every span boundary so overlapping spans can be shown. Offsets are code points. */
function segments(text, claims, props) {
  const chars = Array.from(text);
  const cuts = new Set([0, chars.length]);
  for (const s of [...claims, ...props]) { cuts.add(s.start); cuts.add(s.end); }
  const pts = [...cuts].filter((n) => n >= 0 && n <= chars.length).sort((a, b) => a - b);
  const out = [];
  for (let i = 0; i + 1 < pts.length; i++) {
    const a = pts[i], b = pts[i + 1];
    out.push({ a, b, text: chars.slice(a, b).join(''), c: claims.some((s) => s.start <= a && s.end >= b), p: props.some((s) => s.start <= a && s.end >= b) });
  }
  return out;
}

function trimRange(text, start, end) {
  const chars = Array.from(text);
  while (start < end && /\s/.test(chars[start])) start++;
  while (end > start && /\s/.test(chars[end - 1])) end--;
  return [start, end];
}

export default function ReviewPanel({ itemRef, text, onSaved, onSkipped, onLoaded, saveLabel = 'Save label' }) {
  const { name } = useReviewer();
  const [tax, setTax] = useState(null);
  const [item, setItem] = useState(null);
  const [loadErr, setLoadErr] = useState(null);
  const [verdict, setVerdict] = useState('');
  const [confidence, setConfidence] = useState('sure');
  const [nothing, setNothing] = useState(false);
  const [note, setNote] = useState('');
  const [claims, setClaims] = useState([]);
  const [props, setProps] = useState([]);
  const [pending, setPending] = useState(null);         // { start, end, text }
  const [mode, setMode] = useState(null);               // 'claim' | 'prop'
  const [claimForm, setClaimForm] = useState('');
  const [claimCw, setClaimCw] = useState('yes');
  const [techs, setTechs] = useState([]);
  const [busy, setBusy] = useState(false);
  const [msg, setMsg] = useState(null);
  const [judged, setJudged] = useState({});               // 'kind:id' -> { kind, id, label, relevance, strength, text }
  const [matches, setMatches] = useState(null);           // matches to judge, loaded on request
  const [mBusy, setMBusy] = useState(false);
  const [mErr, setMErr] = useState(null);
  const [showEn, setShowEn] = useState(false);          // read-only English translation beside the original
  const [sug, setSug] = useState(null);                 // model suggestions for this item (null until loaded; { blind: true } on blind items)
  const [sugDec, setSugDec] = useState({});               // suggestion key -> 'accepted' | 'rejected'
  const box = useRef(null);

  useEffect(() => { loadTaxonomy().then(setTax).catch((e) => setLoadErr(e.message)); }, []);
  useEffect(() => {
    if (!tax) return undefined;
    const onKey = (e) => {
      if (e.metaKey || e.ctrlKey || e.altKey) return;
      const t = e.target;
      if (t && (t.tagName === 'INPUT' || t.tagName === 'TEXTAREA' || t.tagName === 'SELECT' || t.isContentEditable)) return;
      const v = tax.verdicts[Number(e.key) - 1];
      if (v) setVerdict(v.code);
    };
    document.addEventListener('keydown', onKey);
    return () => document.removeEventListener('keydown', onKey);
  }, [tax]);

  useEffect(() => {
    if (!name) return;
    let live = true;
    setItem(null); setLoadErr(null); setMsg(null); setPending(null); setMode(null); setMatches(null); setMErr(null); setJudged({}); setSug(null); setSugDec({}); setShowEn(false);
    api.reviewOpen(itemRef, text).then((r) => {
      if (!live) return;
      setItem(r.item); setSug(r.suggestions || null);
      const m = r.mine;
      setVerdict(m?.verdict || ''); setConfidence(m?.confidence || 'sure'); setNothing(!!m?.nothingToCheck); setNote(m?.note || '');
      setClaims(m?.claimSpans || []); setProps(m?.propagandaSpans || []);
      setJudged(Object.fromEntries((m?.matchJudgments || []).map((j) => [`${j.kind}:${j.id}`, j])));
      if (m) setMsg({ kind: 'ok', text: 'You have already labelled this. Changes are saved as a new version.' });
    }).catch((e) => live && setLoadErr(e.message));
    return () => { live = false; };
  }, [itemRef, text, name]);

  const segs = useMemo(() => (item ? segments(item.text, claims, props) : []), [item, claims, props]);

  const toCp = useCallback((node, off) => {
    const root = box.current;
    if (!root) return null;
    if (node.nodeType === 3) {
      const seg = node.parentElement?.closest('[data-s]');
      return seg && root.contains(seg) ? Number(seg.dataset.s) + cpLen(seg.textContent.slice(0, off)) : null;
    }
    if (node === root || root.contains(node)) {
      const child = node.childNodes[off];
      if (child && child.nodeType === 1 && child.dataset?.s !== undefined) return Number(child.dataset.s);
      if (!child) { const last = root.querySelector('[data-s]:last-child'); return last ? Number(last.dataset.s) + cpLen(last.textContent) : null; }
    }
    return null;
  }, []);

  const onSelect = useCallback(() => {
    const sel = window.getSelection();
    if (!sel || sel.isCollapsed || !sel.rangeCount || !item) { return; }
    const r = sel.getRangeAt(0);
    let a = toCp(r.startContainer, r.startOffset), b = toCp(r.endContainer, r.endOffset);
    if (a == null || b == null) return;
    [a, b] = [Math.min(a, b), Math.max(a, b)];
    [a, b] = trimRange(item.text, a, b);
    if (b <= a) return;
    setPending({ start: a, end: b, text: cpSlice(item.text, a, b) });
    setMode(null); setTechs([]);
  }, [item, toCp]);

  // suggestions still being prepared: look again every few seconds for a minute or so
  useEffect(() => {
    if (!sug?.working || sug.blind) return undefined;
    let n = 0, live = true;
    const t = setInterval(async () => {
      if (++n > 20) { clearInterval(t); return; }
      try { const r = await api.reviewSuggestions(itemRef, text); if (live) { setSug(r); if (!r.working) clearInterval(t); } } catch { /* try again on the next tick */ }
    }, 3000);
    return () => { live = false; clearInterval(t); };
  }, [sug?.working, sug?.blind, itemRef, text]);

  const sugList = useMemo(() => {
    if (!sug?.enabled || sug.blind || !item) return [];
    const len = cpLen(item.text);
    const out = [];
    for (const x of [...(sug.propaganda?.spans || [])].filter((y) => y.strong).sort((a, b) => b.confidence - a.confidence).slice(0, 8)) out.push({ key: `p:${x.start}:${x.end}:${x.technique}`, layer: 'propaganda', start: x.start, end: x.end, label: x.technique, confidence: x.confidence });
    for (const c of sug.claims?.claims || []) out.push({ key: `c:${c.start}:${c.end}`, layer: 'claims', start: c.start, end: c.end, label: c.form, confidence: c.checkWorthy, normalised: c.normalised });
    return out.filter((x) => x.start >= 0 && x.end <= len && x.start < x.end);
  }, [sug, item]);

  const acceptSug = (x) => {
    const t = cpSlice(item.text, x.start, x.end);
    if (x.layer === 'propaganda') setProps((p) => (p.some((y) => y.start === x.start && y.end === x.end) ? p : [...p, { start: x.start, end: x.end, text: t, techniques: [x.label] }].sort((a, b) => a.start - b.start)));
    else { setClaims((c) => (c.some((y) => y.start === x.start && y.end === x.end) ? c : [...c, { start: x.start, end: x.end, text: t, form: x.label, check_worthy: 'yes', normalised: x.normalised || null }].sort((a, b) => a.start - b.start))); setNothing(false); }
    setSugDec((d) => ({ ...d, [x.key]: 'accepted' }));
  };

  const addClaim = () => {
    setClaims((c) => [...c, { start: pending.start, end: pending.end, text: pending.text, form: claimForm || null, check_worthy: claimCw }].sort((x, y) => x.start - y.start));
    setPending(null); setMode(null); setNothing(false); window.getSelection()?.removeAllRanges();
  };
  const addProp = () => {
    setProps((p) => [...p, { start: pending.start, end: pending.end, text: pending.text, techniques: techs }].sort((x, y) => x.start - y.start));
    setPending(null); setMode(null); setTechs([]); window.getSelection()?.removeAllRanges();
  };

  const save = async (skip = false) => {
    setBusy(true); setMsg(null);
    try {
      const payload = skip
        ? { ref: itemRef, text, skip: true, skipReason: 'skipped' }
        : { ref: itemRef, text, verdict, confidence, nothingToCheck: nothing, note,
          claimSpans: nothing ? [] : claims.map(({ start, end, form, check_worthy }) => ({ start, end, form, check_worthy })),
          propagandaSpans: props.map(({ start, end, techniques }) => ({ start, end, techniques })),
          matchJudgments: Object.values(judged),
          suggestionsShown: sugList.length > 0,
          suggestionVersions: sug?.claims ? 'prop_span_v1;gemma' : 'prop_span_v1',
          suggestionOutcomes: sugList.map((x) => ({ layer: x.layer, start: x.start, end: x.end, label: x.label, confidence: x.confidence, decision: sugDec[x.key] || 'ignored' })) };
      const r = await api.reviewSave(payload);
      if (skip) onSkipped?.(); else { setMsg({ kind: 'ok', text: 'Saved. Thank you.' }); onSaved?.(r); }
    } catch (e) { setMsg({ kind: 'error', text: e.message }); } finally { setBusy(false); }
  };

  useEffect(() => { if (item) onLoaded?.(); /* eslint-disable-next-line */ }, [item]);   // lets a page that opened this panel scroll to it once it has its content

  if (!name) return <NameForm />;
  if (loadErr) return <Notice kind="error">{loadErr}</Notice>;
  if (!item || !tax) return <Spinner label="Loading…" />;

  // The matches the app shows for this text. The model's own scores are kept out of sight so they do not sway the reviewer.
  const loadMatches = async () => {
    setMBusy(true); setMErr(null);
    try {
      const d = await api.check(item.text, item.postedAt || undefined);
      const sp = await api.insights(item.text, item.postedAt || undefined, item.ref?.startsWith('feed:') ? item.ref.slice(5) : undefined).catch(() => null);   // similar posts, when the server has that on
      const list = [
        ...d.factchecks.matches.map((m) => ({ kind: 'factcheck', id: String(m.id), who: m.org, date: m.published, title: m.title, text: m.claim, relevance: m.relevance ?? null, strength: m.strength ?? null })),
        ...d.news.articles.map((a) => ({ kind: 'news', id: String(a.id), who: a.outlet, date: a.date, title: a.title, text: a.excerpt, relevance: a.relevance ?? null, strength: a.strength ?? null })),
        ...(sp?.examples || []).map((x) => ({ kind: 'post', id: String(x.id), who: `${x.platform}${x.author ? ' · ' + x.author : ''}`, date: x.at, title: x.snippet, text: '', relevance: x.relevance ?? null, strength: null })),
      ];
      setMatches(list);
    } catch (e) { setMErr(e.message); } finally { setMBusy(false); }
  };
  const judge = (m, label) => setJudged((j) => {
    const key = `${m.kind}:${m.id}`;
    if (j[key]?.label === label) { const { [key]: _drop, ...rest } = j; return rest; }
    return { ...j, [key]: { kind: m.kind, id: m.id, label, relevance: m.relevance, strength: m.strength, text: (m.text || m.title || '').slice(0, 300) } };
  });
  const judgedCount = Object.keys(judged).length;
  const techName = (code) => tax.techniques.find((t) => t.code === code)?.label || code;
  const formName = (code) => tax.claimForms.find((t) => t.code === code)?.label || '';

  return (
    <div>
      <div className="row small muted" style={{ marginBottom: 8 }}>
        {item.platform && <span className="plat">{platformName(item.platform)}</span>}
        {item.author && <span>{item.author}</span>}
        {item.postedAt && <span>{timeAgo(item.postedAt)}</span>}
        {item.lang && <span>{langName(item.lang)}</span>}
        {item.url && <a href={item.url} target="_blank" rel="noreferrer noopener">Open original ↗</a>}
      </div>

      {item.lang && !['en', 'und'].includes(item.lang) && (
        <div className="row" style={{ marginBottom: 8 }}>
          <button type="button" className="btn" disabled={!item.textEn} onClick={() => setShowEn((v) => !v)}>{showEn ? 'Hide English translation' : 'Show English translation'}</button>
          <span className="small muted">{item.textEn ? 'Read-only. Your marks apply to the original text below.' : 'Not available yet: the source adds translations some hours after collecting.'}</span>
        </div>
      )}
      {showEn && item.textEn && <div className="card pad postfull" style={{ marginBottom: 10, whiteSpace: 'pre-wrap' }}><div className="small muted" style={{ marginBottom: 4 }}>English translation</div>{item.textEn}</div>}
      <div className="label-title" style={{ marginTop: 0 }}>1. Mark the wording <small>Select words in the text, then choose what they are. Optional.</small></div>
      <div className="rtext" ref={box} onMouseUp={onSelect} onKeyUp={onSelect} onTouchEnd={() => setTimeout(onSelect, 50)}>
        {segs.map((s) => <span key={s.a} data-s={s.a} className={`seg${s.c ? ' c' : ''}${s.p ? ' p' : ''}`}>{s.text}</span>)}
      </div>
      <div className="legend">
        <span><i style={{ background: 'var(--claim)', boxShadow: 'inset 0 -2px 0 var(--claim-line)' }} />Claim worth checking</span>
        <span><i style={{ background: 'var(--prop)', boxShadow: 'inset 0 -2px 0 var(--prop-line)' }} />Propaganda wording</span>
      </div>

      {sug?.enabled && !sug.blind && (sugList.length > 0 || sug.working) && (
        <>
          <div className="label-title">Suggested by the models <small>They can be wrong. Accept only what you agree with; nothing is added unless you accept it.</small></div>
          {sug.working && sugList.length === 0 && <p className="small muted" style={{ margin: '4px 0' }}>Looking for suggestions…</p>}
          <div className="sugs">
            {sugList.map((x) => {
              const d = sugDec[x.key];
              const name = x.layer === 'propaganda' ? (tax.techniques.find((t) => t.code === x.label)?.label || x.label) : (tax.claimForms.find((f) => f.code === x.label)?.label || x.label);
              return (
                <div className={`sug${d ? ' done' : ''}`} key={x.key}>
                  <div>
                    <div className="small muted"><b>{x.layer === 'propaganda' ? 'Propaganda wording' : 'Claim worth checking'}</b> · {name}{x.confidence != null ? ` · ${Math.round(x.confidence * 100)}%` : ''}</div>
                    <q>{cpSlice(item.text, x.start, x.end).slice(0, 200)}</q>
                    {x.normalised && <div className="small muted">{x.normalised}</div>}
                  </div>
                  {d ? <span className="small muted">{d === 'accepted' ? 'Accepted' : 'Dismissed'}</span> : (
                    <div className="row" style={{ gap: 6 }}>
                      <button type="button" className="btn" onClick={() => acceptSug(x)}>Accept</button>
                      <button type="button" className="btn" onClick={() => setSugDec((m) => ({ ...m, [x.key]: 'rejected' }))}>Dismiss</button>
                    </div>
                  )}
                </div>
              );
            })}
          </div>
        </>
      )}

      {sug?.enabled && !sug.blind && !sug.working && sugList.length === 0 && <p className="small muted" style={{ margin: '8px 0 0' }}>The models scanned this text and found nothing strong to suggest.</p>}

      {pending && (
        <div className="selbar">
          <div className="small muted">Selected</div>
          <q>{pending.text.length > 160 ? pending.text.slice(0, 160) + '…' : pending.text}</q>
          {!mode && (
            <div className="row" style={{ marginTop: 10 }}>
              <button className="btn small" onClick={() => setMode('claim')}>Mark as a claim to check</button>
              <button className="btn small" onClick={() => setMode('prop')}>Mark as propaganda…</button>
              <button className="btn small ghost" onClick={() => { setPending(null); window.getSelection()?.removeAllRanges(); }}>Cancel</button>
            </div>
          )}
          {mode === 'claim' && (
            <div className="stack" style={{ marginTop: 10 }}>
              <div className="row">
                <label className="small muted">What kind of claim?
                  <select className="field" value={claimForm} onChange={(e) => setClaimForm(e.target.value)} style={{ marginLeft: 8 }}>
                    <option value="">Not specified</option>
                    {tax.claimForms.map((f) => <option key={f.code} value={f.code}>{f.label}</option>)}
                  </select>
                </label>
                <label className="small muted">Worth fact-checking?
                  <select className="field" value={claimCw} onChange={(e) => setClaimCw(e.target.value)} style={{ marginLeft: 8 }}>
                    {tax.checkWorthy.map((f) => <option key={f.code} value={f.code}>{f.label}</option>)}
                  </select>
                </label>
              </div>
              <div className="row"><button className="btn primary small" onClick={addClaim}>Add claim</button><button className="btn small ghost" onClick={() => setMode(null)}>Back</button></div>
            </div>
          )}
          {mode === 'prop' && (
            <div style={{ marginTop: 10 }}>
              <div className="small muted">Which technique? Pick one or more (up to 4).</div>
              <div className="tech-grid">
                {tax.techniques.map((t) => (
                  <button key={t.code} type="button" className={`tech${techs.includes(t.code) ? ' on' : ''}`} aria-pressed={techs.includes(t.code)}
                    onClick={() => setTechs((c) => (c.includes(t.code) ? c.filter((x) => x !== t.code) : c.length < 4 ? [...c, t.code] : c))}>
                    <b>{t.label}</b><span>{t.hint}</span>
                  </button>
                ))}
              </div>
              <div className="row"><button className="btn primary small" disabled={!techs.length} onClick={addProp}>Add propaganda mark</button><button className="btn small ghost" onClick={() => setMode(null)}>Back</button></div>
            </div>
          )}
        </div>
      )}

      {(claims.length > 0 || props.length > 0) && (
        <div className="spans">
          {claims.map((s, i) => (
            <div className="span-row" key={`c${i}`}>
              <span className="kind c">Claim</span><q>{s.text}</q>
              <select className="field" aria-label="Kind of claim" value={s.form || ''} onChange={(e) => setClaims((c) => c.map((x, j) => (j === i ? { ...x, form: e.target.value || null } : x)))}>
                <option value="">Kind: not specified</option>
                {tax.claimForms.map((f) => <option key={f.code} value={f.code}>{f.label}</option>)}
              </select>
              <select className="field" aria-label="Worth checking" value={s.check_worthy} onChange={(e) => setClaims((c) => c.map((x, j) => (j === i ? { ...x, check_worthy: e.target.value } : x)))}>
                {tax.checkWorthy.map((f) => <option key={f.code} value={f.code}>{f.label}</option>)}
              </select>
              <button className="x" onClick={() => setClaims((c) => c.filter((_, j) => j !== i))} aria-label="Remove this claim">×</button>
            </div>
          ))}
          {props.map((s, i) => (
            <div className="span-row" key={`p${i}`}>
              <span className="kind p">Propaganda</span><q>{s.text}</q>
              <span className="small muted">{s.techniques.map(techName).join(', ')}</span>
              <button className="x" onClick={() => setProps((c) => c.filter((_, j) => j !== i))} aria-label="Remove this mark">×</button>
            </div>
          ))}
        </div>
      )}
      <label className="opt" style={{ marginTop: 10 }}>
        <input type="checkbox" checked={nothing} onChange={(e) => { setNothing(e.target.checked); if (e.target.checked) setClaims([]); }} />
        There is nothing in this text worth fact-checking
      </label>

      <div className="label-title">2. Your verdict <small>Judge the main claim in the text.</small></div>
      <div className="verdicts" role="radiogroup" aria-label="Verdict">
        {tax.verdicts.map((v, i) => (
          <button key={v.code} type="button" role="radio" aria-checked={verdict === v.code} className={`vopt${verdict === v.code ? ' on ' + v.code : ''}`} onClick={() => setVerdict(v.code)}>
            <b><span className="kbd" aria-hidden="true">{i + 1}</span>{v.label}</b><span>{v.hint}</span>
          </button>
        ))}
      </div>
      <p className="hint">Tip: press <span className="kbd">1</span>–<span className="kbd">{tax.verdicts.length}</span> to choose a verdict.</p>
      <div className="row" style={{ marginTop: 12 }}>
        <span className="small muted">How sure are you?</span>
        {tax.confidence.map((c) => <button key={c.code} type="button" className={`chip btnlike${confidence === c.code ? ' on' : ''}`} onClick={() => setConfidence(c.code)}>{c.label}</button>)}
      </div>
      <div className="label-title">3. Note <small>Optional. What made you decide?</small></div>
      <textarea className="field" style={{ minHeight: 70 }} value={note} maxLength={500} onChange={(e) => setNote(e.target.value)} placeholder="For example: the photo is from a 2019 event" />

      <div className="label-title">4. Check the matches <small>Optional. Is each result about the same claim? This teaches the app how closely to match.</small></div>
      {!matches && (
        <div className="row">
          <button type="button" className="btn" disabled={mBusy} onClick={loadMatches}>{mBusy ? 'Finding matches…' : judgedCount ? `Show the matches (${judgedCount} judged)` : 'Show the matches to judge'}</button>
          {mErr && <span className="small" style={{ color: 'var(--false-ink)' }}>{mErr}</span>}
        </div>
      )}
      {matches && matches.length === 0 && <p className="small muted">The app found nothing to compare with this text.</p>}
      {matches && matches.length > 0 && (
        <div className="mjlist">
          {matches.map((m) => {
            const cur = judged[`${m.kind}:${m.id}`]?.label;
            return (
              <div className="mj" key={`${m.kind}:${m.id}`}>
                <div className="small muted"><b>{m.kind === 'factcheck' ? 'Fact-check' : m.kind === 'post' ? 'Similar post' : 'News'}</b> · {m.who || 'unknown'}{m.date ? ` · ${String(m.date).slice(0, 10)}` : ''}</div>
                <div className="mj-title">{m.title}</div>
                {m.text && m.text !== m.title && <div className="small muted mj-text">{m.text.slice(0, 260)}</div>}
                <div className="row" role="radiogroup" aria-label="Is this the same claim?">
                  {tax.matchLabels.map((l) => (
                    <button key={l.code} type="button" role="radio" aria-checked={cur === l.code} title={l.hint} className={`chip btnlike${cur === l.code ? ' on' : ''}`} onClick={() => judge(m, l.code)}>{l.label}</button>
                  ))}
                </div>
              </div>
            );
          })}
        </div>
      )}
      {msg && <div style={{ marginTop: 12 }}><Notice kind={msg.kind === 'error' ? 'error' : ''}>{msg.text}</Notice></div>}
      <div className="row" style={{ marginTop: 16 }}>
        <button className="btn primary" disabled={!verdict || busy} onClick={() => save(false)}>{busy ? 'Saving…' : saveLabel}</button>
        {onSkipped && <button className="btn" disabled={busy} onClick={() => save(true)}>Skip this one</button>}
      </div>
    </div>
  );
}
