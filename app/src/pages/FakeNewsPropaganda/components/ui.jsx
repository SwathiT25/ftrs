import { useEffect, useRef, useState } from 'react';
import { RATING } from '../format.js';

export function RatingBadge({ rating }) {
  const r = RATING[rating] || RATING.UNRATED;
  return (
    <span className={`fcd-badge ${r.cls}`}>
      <i aria-hidden="true"><b>{r.icon}</b></i>
      {r.label}
    </span>
  );
}

export function Strength({ level, label }) {
  return (
    <span className="strength" title={`${label} match`}>
      <span className="bars" aria-hidden="true">
        {[1, 2, 3].map((n) => <span key={n} className={n <= level ? 'on' : ''} />)}
      </span>
      {label} match
    </span>
  );
}

export const Spinner = ({ label }) => (
  <span className="row" role="status" style={{ gap: 8 }}>
    <span className="spinner" aria-hidden="true" />
    {label && <span>{label}</span>}
  </span>
);

export function SkeletonCards({ n = 3, h = 120 }) {
  return (
    <div className="stack" aria-hidden="true">
      {Array.from({ length: n }, (_, i) => <div key={i} className="skeleton" style={{ height: h }} />)}
    </div>
  );
}

export const Empty = ({ title, children }) => (
  <div className="card empty"><h3>{title}</h3><div>{children}</div></div>
);

export const Notice = ({ kind, children }) => <div className={`notice ${kind || ''}`} role={kind === 'error' ? 'alert' : undefined}>{children}</div>;

export function Drawer({ title, onClose, children, actions }) {
  const ref = useRef(null);
  useEffect(() => {
    const prev = document.activeElement;
    const onKey = (e) => { if (e.key === 'Escape') onClose(); };
    document.addEventListener('keydown', onKey);
    document.body.style.overflow = 'hidden';
    ref.current?.focus();
    return () => { document.removeEventListener('keydown', onKey); document.body.style.overflow = ''; prev?.focus?.(); };
  }, [onClose]);
  return (
    <>
      <div className="scrim" onClick={onClose} />
      <aside className="drawer" role="dialog" aria-modal="true" aria-label={title} ref={ref} tabIndex={-1}>
        <div className="drawer-head">
          <h2>{title}</h2>
          {actions}
          <button className="btn small" onClick={onClose} aria-label="Close">Close</button>
        </div>
        <div className="drawer-body">{children}</div>
      </aside>
    </>
  );
}

export function Pager({ page, size, total, onPage }) {
  const pages = Math.max(1, Math.ceil(total / size));
  if (pages <= 1) return null;
  return (
    <div className="more">
      <div className="row">
        <button className="btn small" disabled={page <= 1} onClick={() => onPage(page - 1)}>Previous</button>
        <span className="muted small">Page {page} of {pages}</span>
        <button className="btn small" disabled={page >= pages} onClick={() => onPage(page + 1)}>Next</button>
      </div>
    </div>
  );
}

export function useDebounced(value, ms = 350) {
  const [v, setV] = useState(value);
  useEffect(() => { const t = setTimeout(() => setV(value), ms); return () => clearTimeout(t); }, [value, ms]);
  return v;
}

/** What the models found in a post, shown in lists (propaganda wording, checkable claims). Nothing when no result is stored yet. */
/** "Reviewed by 2" on a list row: how many people have labelled it (never what they decided). */
export function ReviewedBadge({ reviews }) {
  if (!reviews || !reviews.n) return null;
  return <span className="reviewed" title="Labelled in the review tool. Open the Review page to add your own label.">✓ Reviewed by {reviews.n}{reviews.me ? ' · including you' : ''}</span>;
}

export function ModelHint({ hint }) {
  if (!hint) return null;
  const bits = [];
  if (hint.strong > 0) bits.push(`Propaganda wording flagged (${hint.strong})`);
  if (hint.claims > 0) bits.push(`Claim worth checking (${hint.claims})`);
  return <span className={`modelhint${bits.length ? ' on' : ''}`} title="Suggested by models; they can be wrong">{bits.length ? bits.join(' · ') : 'Scanned: nothing strong'}</span>;
}

/**
 * Brings an element (a review panel that opens below the fold) into view when `active` turns true: { ref, again }.
 * The panel fills in after it opens, so it also calls `again` itself once it has loaded and the scroll is repeated if it is still off screen.
 */
export function useScrollTo(active) {
  const ref = useRef(null);
  const stop = useRef(() => {});
  // keep nudging the panel to the top of the screen for a few seconds, because things above it (results, a spread card) and the panel itself
  // load in after it opens and push it down again; any scroll or key press by the person ends it at once
  const follow = () => {
    stop.current();
    let n = 0;
    const iv = setInterval(() => {
      const el = ref.current;
      if (!el || ++n > 80) { stop.current(); return; }
      const top = el.getBoundingClientRect().top;
      if (top < 0 || top > 160) el.scrollIntoView({ block: 'start' });
    }, 150);
    const quit = () => stop.current();
    const evs = ['wheel', 'touchstart', 'keydown', 'mousedown'];
    evs.forEach((e) => window.addEventListener(e, quit, { passive: true, once: true }));
    stop.current = () => { clearInterval(iv); evs.forEach((e) => window.removeEventListener(e, quit)); stop.current = () => {}; };
  };
  useEffect(() => {
    if (!active) return undefined;
    follow();
    return () => stop.current();
    // eslint-disable-next-line
  }, [active]);
  return { ref, again: follow };
}
