import * as React from "react";
import guideData from "./content/guide.json";
import "./help-center.css";
import type { Block, GuideContent } from "./types";
import { buildIndex, search, tokenize } from "./search";
import { Highlight, Rich } from "./richText";
import type { RichCtx } from "./richText";
import { Lightbox } from "./Lightbox";
import { IconClose, IconDoc, IconDownload, IconExpand, IconMenu, IconSearch } from "./icons";

export type HelpDoc = {
  id: string;
  title: string;
  description?: string;
  original_name?: string;
  size_bytes?: number;
  content_type?: string;
  created_at?: string;
  updated_at?: string;
};

export interface HelpCenterProps {
  /** Guide content. Defaults to the bundled guide.json. */
  content?: GuideContent;
  /** URL folder that serves the figure images and the DOCX. Default "/help-assets". */
  assetBase?: string;
  /** Override the DOCX download URL. Default `${assetBase}/${meta.docxFile}`. */
  docxUrl?: string;
  /** Label on the download button, e.g. "39.7 MB". Default meta.docxSize. */
  docxSize?: string;
  /** Header title. Default meta.title. */
  title?: string;
  /** "dark" (default) or "light". You can also override the --hc-* CSS variables. */
  theme?: "dark" | "light";
  /** Section or subsection id to open first, e.g. "s5" or "s5-2". */
  initialSection?: string;
  /** Keep the URL hash (#s5-2) in sync. Turn off if your router uses hashes. Default false. */
  syncHash?: boolean;
  /** Shows a close button in the header when provided. */
  onClose?: () => void;
  className?: string;
  style?: React.CSSProperties;
}

export function HelpCenter(props: HelpCenterProps) {
  const content = (props.content ?? (guideData as unknown as GuideContent));
  const { meta, sections, figures } = content;
  const assetBase = (props.assetBase ?? "/help-assets").replace(/\/+$/, "");
  const docxUrl = props.docxUrl ?? `${assetBase}/${meta.docxFile}`;
  const docxSize = props.docxSize ?? meta.docxSize;
  const title = props.title ?? meta.title;

  const rootRef = React.useRef<HTMLDivElement | null>(null);
  const contentRef = React.useRef<HTMLDivElement | null>(null);
  const tocRef = React.useRef<HTMLDivElement | null>(null);
  const searchBoxRef = React.useRef<HTMLDivElement | null>(null);
  const inputRef = React.useRef<HTMLInputElement | null>(null);

  const [activeId, setActiveId] = React.useState<string>(sections[0]?.id ?? "");
  const [query, setQuery] = React.useState("");
  const [resultsOpen, setResultsOpen] = React.useState(false);
  const [hi, setHi] = React.useState(0);
  const [navOpen, setNavOpen] = React.useState(false);
  const [lightbox, setLightbox] = React.useState<number | null>(null);

  const [docs, setDocs] = React.useState<HelpDoc[]>([]);
  const [isAdmin, setIsAdmin] = React.useState(false);
  const [uploading, setUploading] = React.useState(false);
  const [uploadTitle, setUploadTitle] = React.useState("");
  const [uploadDesc, setUploadDesc] = React.useState("");
  const [docError, setDocError] = React.useState<string | null>(null);
  const uploadRef = React.useRef<HTMLInputElement | null>(null);

  const loadDocs = React.useCallback(async () => {
    try {
      const r = await fetch("/fortress/help/docs", { credentials: "same-origin" });
      if (!r.ok) return;
      const data = await r.json();
      setDocs(Array.isArray(data?.docs) ? data.docs : []);
    } catch { /* ignore */ }
  }, []);

  const probeAdmin = React.useCallback(async () => {
    try {
      const r = await fetch("/fortress/help/can-manage", { credentials: "same-origin" });
      setIsAdmin(r.ok);
    } catch { setIsAdmin(false); }
  }, []);

  React.useEffect(() => { void loadDocs(); void probeAdmin(); }, [loadDocs, probeAdmin]);

  const uploadDoc = async () => {
    const f = uploadRef.current?.files?.[0];
    if (!f) { setDocError("Choose a document to upload."); return; }
    setUploading(true); setDocError(null);
    try {
      const fd = new FormData();
      fd.append("file", f); fd.append("title", uploadTitle); fd.append("description", uploadDesc);
      const r = await fetch("/fortress/help/docs", { method: "POST", body: fd, credentials: "same-origin" });
      if (!r.ok) { let detail = `Upload failed (${r.status})`; try { const j = await r.json(); detail = j?.detail || j?.message || detail; } catch {} throw new Error(detail); }
      setUploadTitle(""); setUploadDesc(""); if (uploadRef.current) uploadRef.current.value = "";
      await loadDocs();
    } catch (e: any) { setDocError(e?.message || "Upload failed"); } finally { setUploading(false); }
  };

  const deleteDoc = async (id: string) => {
    if (!confirm("Delete this help document?")) return;
    setDocError(null);
    try {
      const r = await fetch(`/fortress/help/docs/${encodeURIComponent(id)}`, { method: "DELETE", credentials: "same-origin" });
      if (!r.ok) { let detail = `Delete failed (${r.status})`; try { const j = await r.json(); detail = j?.detail || j?.message || detail; } catch {} throw new Error(detail); }
      await loadDocs();
    } catch (e: any) { setDocError(e?.message || "Delete failed"); }
  };

  const docDownloadUrl = (d: HelpDoc) => `/fortress/help/docs/${encodeURIComponent(d.id)}/download`;
  const isDocFile = (name?: string, ct?: string) => {
    const n = (name || "").toLowerCase(); const c = (ct || "").toLowerCase();
    return n.endsWith(".docx") || n.endsWith(".doc") || c.includes("wordprocessingml") || c.includes("msword");
  };
  const fmtBytes = (n?: number) => { if (!n || n < 0) return ""; if (n < 1024) return `${n} B`; if (n < 1024 * 1024) return `${(n/1024).toFixed(1)} KB`; return `${(n/(1024*1024)).toFixed(1)} MB`; };
  const fmtDate = (s?: string) => { if (!s) return ""; const d = new Date(s); return Number.isNaN(d.getTime()) ? s : d.toLocaleString(); };

  const index = React.useMemo(() => buildIndex(content), [content]);
  const tokens = React.useMemo(() => (query.trim().length >= 2 ? tokenize(query) : []), [query]);
  const results = React.useMemo(() => search(index, tokens.join(" ")), [index, tokens]);

  const idToSection = React.useMemo(() => {
    const m: Record<string, string> = {};
    sections.forEach((s) => { m[s.id] = s.id; s.subsections.forEach((u) => { m[u.id] = s.id; }); });
    return m;
  }, [sections]);
  const activeSection = idToSection[activeId] ?? sections[0]?.id;

  // ---------- navigation ----------
  const scrollToAnchor = React.useCallback((anchor: string, flash = true) => {
    const root = rootRef.current, c = contentRef.current;
    const el = root?.querySelector<HTMLElement>(`[data-anchor="${anchor}"]`);
    if (!c || !el) return;
    const top = el.getBoundingClientRect().top - c.getBoundingClientRect().top + c.scrollTop - 24;
    const reduce = window.matchMedia?.("(prefers-reduced-motion: reduce)").matches;
    c.scrollTo({ top: Math.max(0, top), behavior: reduce ? "auto" : "smooth" });
    if (flash) {
      el.classList.remove("hc-flash");
      void el.offsetWidth;
      el.classList.add("hc-flash");
      window.setTimeout(() => el.classList.remove("hc-flash"), 1900);
    }
  }, []);

  const goTo = React.useCallback((id: string) => {
    setActiveId(id);
    setNavOpen(false);
    scrollToAnchor(id, false);
    if (props.syncHash) { try { history.replaceState(null, "", `#${id}`); } catch { /* ignore */ } }
  }, [scrollToAnchor, props.syncHash]);

  // initial section / hash
  React.useEffect(() => {
    const fromHash = props.syncHash ? window.location.hash.replace(/^#/, "") : "";
    const target = fromHash || props.initialSection;
    if (target) window.setTimeout(() => goTo(target), 60);
    if (!props.syncHash) return;
    const onHash = () => { const h = window.location.hash.replace(/^#/, ""); if (h) goTo(h); };
    window.addEventListener("hashchange", onHash);
    return () => window.removeEventListener("hashchange", onHash);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);

  // ---------- scroll spy ----------
  React.useEffect(() => {
    const c = contentRef.current;
    if (!c) return;
    let raf = 0;
    const update = () => {
      raf = 0;
      const heads = Array.from(c.querySelectorAll<HTMLElement>("[data-heading]"));
      if (!heads.length) return;
      const limit = c.getBoundingClientRect().top + 110;
      let cur = heads[0].dataset.heading as string;
      for (const h of heads) { if (h.getBoundingClientRect().top <= limit) cur = h.dataset.heading as string; else break; }
      if (c.scrollTop + c.clientHeight >= c.scrollHeight - 4) cur = heads[heads.length - 1].dataset.heading as string;
      setActiveId((p) => (p === cur ? p : cur));
    };
    const onScroll = () => { if (!raf) raf = requestAnimationFrame(update); };
    c.addEventListener("scroll", onScroll, { passive: true });
    update();
    return () => { c.removeEventListener("scroll", onScroll); if (raf) cancelAnimationFrame(raf); };
  }, [content]);

  // keep the active TOC row visible
  React.useEffect(() => {
    const toc = tocRef.current;
    const el = toc?.querySelector<HTMLElement>(`[data-toc="${activeId}"]`);
    if (!toc || !el) return;
    const t = toc.getBoundingClientRect(), r = el.getBoundingClientRect();
    if (r.top < t.top + 40) toc.scrollTop += r.top - t.top - 60;
    else if (r.bottom > t.bottom - 20) toc.scrollTop += r.bottom - t.bottom + 60;
  }, [activeId]);

  // ---------- search ----------
  React.useEffect(() => {
    const onDown = (e: MouseEvent) => {
      if (searchBoxRef.current && !searchBoxRef.current.contains(e.target as Node)) setResultsOpen(false);
    };
    const onKey = (e: KeyboardEvent) => {
      const typing = /^(INPUT|TEXTAREA|SELECT)$/.test((e.target as HTMLElement)?.tagName) || (e.target as HTMLElement)?.isContentEditable;
      if ((e.key === "k" && (e.ctrlKey || e.metaKey)) || (e.key === "/" && !typing && lightbox === null)) {
        if (!rootRef.current?.isConnected) return;
        e.preventDefault();
        inputRef.current?.focus();
        inputRef.current?.select();
      }
    };
    document.addEventListener("mousedown", onDown);
    window.addEventListener("keydown", onKey);
    return () => { document.removeEventListener("mousedown", onDown); window.removeEventListener("keydown", onKey); };
  }, [lightbox]);

  const pick = (i: number) => {
    const r = results[i];
    if (!r) return;
    setResultsOpen(false);
    setNavOpen(false);
    scrollToAnchor(r.anchor, true);
  };
  const onSearchKey = (e: React.KeyboardEvent<HTMLInputElement>) => {
    if (e.key === "ArrowDown") { e.preventDefault(); setResultsOpen(true); setHi((h) => Math.min(h + 1, results.length - 1)); }
    else if (e.key === "ArrowUp") { e.preventDefault(); setHi((h) => Math.max(h - 1, 0)); }
    else if (e.key === "Enter") { e.preventDefault(); pick(hi); }
    else if (e.key === "Escape") { if (resultsOpen) setResultsOpen(false); else setQuery(""); }
  };
  React.useEffect(() => {
    const el = searchBoxRef.current?.querySelector<HTMLElement>(`[data-result="${hi}"]`);
    el?.scrollIntoView({ block: "nearest" });
  }, [hi, resultsOpen]);

  // ---------- rendering ----------
  const ctx: RichCtx = React.useMemo(() => ({
    tokens,
    hasSection: (id: string) => id in idToSection,
    openFigure: (n: number) => { const i = figures.findIndex((f) => f.n === n); if (i >= 0) setLightbox(i); },
    goTo,
  }), [tokens, idToSection, figures, goTo]);

  const R = (text: string) => <Rich text={text} ctx={ctx} />;

  const renderBlock = (b: Block, si: number, bi: number, secId: string) => {
    const anchor = `b-${si}-${bi}`;
    switch (b.t) {
      case "h2":
        return (
          <h3 key={bi} className="hc-h2" data-anchor={b.id} data-heading={b.id}>
            <span className="hc-badge">{b.num}</span>
            <span className="hc-h2-text">{R(b.title)}</span>
          </h3>
        );
      case "h3": return <h4 key={bi} className="hc-h3" data-anchor={anchor}>{R(b.text)}</h4>;
      case "p": return <p key={bi} className="hc-p" data-anchor={anchor}>{R(b.text)}</p>;
      case "ul":
        return <ul key={bi} className="hc-ul" data-anchor={anchor}>{b.items.map((t, i) => <li key={i}>{R(t)}</li>)}</ul>;
      case "ol":
        return <ol key={bi} className="hc-ol" data-anchor={anchor}>{b.items.map((t, i) => <li key={i}>{R(t)}</li>)}</ol>;
      case "table":
        return (
          <div key={bi} className="hc-table-wrap" data-anchor={anchor}>
            <table className="hc-table">
              <thead><tr>{b.headers.map((h, i) => <th key={i}>{R(h)}</th>)}</tr></thead>
              <tbody>{b.rows.map((r, ri) => <tr key={ri}>{r.map((c, ci) => <td key={ci}>{R(c)}</td>)}</tr>)}</tbody>
            </table>
          </div>
        );
      case "callout":
        return (
          <aside key={bi} className="hc-callout" data-anchor={anchor}>
            <div className="hc-callout-title">{R(b.title)}</div>
            {b.lines.map((l, i) => <p key={i}>{R(l)}</p>)}
          </aside>
        );
      case "fig": {
        const fi = figures.findIndex((f) => f.n === b.n);
        return (
          <figure key={bi} className="hc-fig" data-anchor={anchor}>
            <button type="button" className="hc-fig-btn" onClick={() => setLightbox(fi)} aria-label={`Expand Figure ${b.n}: ${b.caption}`}>
              <img src={`${assetBase}/${b.file}`} width={b.w} height={b.h} loading="lazy" decoding="async" alt={b.caption} />
              <span className="hc-fig-hint"><IconExpand size={14} /> Click to expand</span>
            </button>
            <figcaption><span className="hc-fig-tri">▲</span> <strong>Figure {b.n}</strong> — <Highlight text={b.caption} tokens={tokens} /></figcaption>
          </figure>
        );
      }
    }
    return null;
  };

  const showDropdown = resultsOpen && query.trim().length >= 2;

  return (
    <div ref={rootRef} className={`hc-root${props.className ? " " + props.className : ""}`} data-theme={props.theme} style={props.style}>
      {/* ---------------- header ---------------- */}
      <header className="hc-header">
        <button type="button" className="hc-menu-btn" onClick={() => setNavOpen((o) => !o)} aria-label="Toggle contents" aria-expanded={navOpen}>
          <IconMenu />
        </button>
        <div className="hc-brand">
          <span className="hc-brand-icon"><IconDoc /></span>
          <span className="hc-brand-title">{title}</span>
        </div>

        <div className="hc-search" ref={searchBoxRef}>
          <IconSearch className="hc-search-icon" />
          <input
            ref={inputRef}
            type="search"
            className="hc-search-input"
            placeholder="Search the guide…"
            aria-label="Search the guide"
            role="combobox"
            aria-expanded={showDropdown}
            aria-controls="hc-results"
            value={query}
            onChange={(e) => { setQuery(e.target.value); setResultsOpen(true); setHi(0); }}
            onFocus={() => setResultsOpen(true)}
            onKeyDown={onSearchKey}
          />
          {query && (
            <button type="button" className="hc-search-clear" onClick={() => { setQuery(""); inputRef.current?.focus(); }} aria-label="Clear search"><IconClose size={16} /></button>
          )}
          {!query && <kbd className="hc-kbd" aria-hidden="true">/</kbd>}

          {showDropdown && (
            <div className="hc-results" id="hc-results" role="listbox">
              {results.length === 0 ? (
                <div className="hc-results-empty">No results for “{query.trim()}”.</div>
              ) : (
                <>
                  <div className="hc-results-count">{results.length}{results.length === 40 ? "+" : ""} result{results.length === 1 ? "" : "s"}</div>
                  {results.map((r, i) => (
                    <button
                      key={i}
                      type="button"
                      role="option"
                      aria-selected={i === hi}
                      data-result={i}
                      className={`hc-result${i === hi ? " is-active" : ""}`}
                      onMouseEnter={() => setHi(i)}
                      onClick={() => pick(i)}
                    >
                      <span className="hc-result-path">{r.sectionLabel}{r.subLabel && r.kind !== "section" ? ` › ${r.subLabel}` : ""}</span>
                      <span className="hc-result-snippet"><Highlight text={r.snippet} tokens={tokens} /></span>
                    </button>
                  ))}
                </>
              )}
            </div>
          )}
        </div>

        <a className="hc-download" href={docxUrl} download={meta.docxFile}>
          <IconDownload />
          <span className="hc-download-label">Export as DOC</span>
          {docxSize && <span className="hc-download-size">{docxSize}</span>}
        </a>
        {props.onClose && (
          <button type="button" className="hc-close" onClick={props.onClose} aria-label="Close help"><IconClose /></button>
        )}
      </header>

      <div className="hc-body">
        {navOpen && <div className="hc-backdrop" onClick={() => setNavOpen(false)} />}

        {/* ---------------- table of contents ---------------- */}
        <nav className="hc-sidebar" data-open={navOpen} aria-label="Table of contents">
          <div className="hc-toc-head">
            <span>TABLE OF CONTENTS</span>
            <span>{sections.length} SECTIONS</span>
          </div>
          <div className="hc-toc" ref={tocRef}>
            {sections.map((s) => (
              <div key={s.id} className="hc-toc-group">
                <button type="button" data-toc={s.id} className={`hc-toc-sec${activeSection === s.id && activeId === s.id ? " is-current" : ""}${activeSection === s.id ? " is-open" : ""}`} onClick={() => goTo(s.id)}>
                  <span className="hc-toc-num">{s.num}.</span>
                  <span className="hc-toc-title">{s.title}</span>
                </button>
                {s.subsections.map((u) => (
                  <button key={u.id} type="button" data-toc={u.id} className={`hc-toc-sub${activeId === u.id ? " is-current" : ""}`} onClick={() => goTo(u.id)}>
                    <span className="hc-toc-subnum">{u.num}</span>
                    <span className="hc-toc-subtitle">{u.title}</span>
                  </button>
                ))}
              </div>
            ))}
            {(docs.length > 0 || isAdmin) && (
              <div className="hc-toc-group">
                <button type="button" data-toc="docs" className={`hc-toc-sec${activeId === "docs" || activeId.startsWith("doc-") ? " is-current is-open" : ""}`} onClick={() => goTo("docs")}>
                  <span className="hc-toc-num">D.</span>
                  <span className="hc-toc-title">Help Documents</span>
                </button>
                {docs.map((d) => (
                  <button key={d.id} type="button" data-toc={`doc-${d.id}`} className={`hc-toc-sub${activeId === `doc-${d.id}` ? " is-current" : ""}`} onClick={() => goTo(`doc-${d.id}`)}>
                    <span className="hc-toc-subnum">•</span>
                    <span className="hc-toc-subtitle">{d.title || d.original_name || "Document"}</span>
                  </button>
                ))}
                {isAdmin && (
                  <button type="button" data-toc="doc-upload" className={`hc-toc-sub${activeId === "doc-upload" ? " is-current" : ""}`} onClick={() => goTo("doc-upload")}>
                    <span className="hc-toc-subnum">+</span>
                    <span className="hc-toc-subtitle">Upload document (Admin)</span>
                  </button>
                )}
              </div>
            )}
          </div>
        </nav>

        {/* ---------------- content ---------------- */}
        <main className="hc-content" ref={contentRef} tabIndex={-1}>
          <div className="hc-content-inner">
            {sections.map((s, si) => (
              <section key={s.id} className="hc-card" data-section={s.id}>
                <h2 className="hc-h1" data-anchor={s.id} data-heading={s.id}>
                  <span className="hc-badge hc-badge-lg">{s.num}</span>
                  <span>{R(s.title)}</span>
                </h2>
                {s.blocks.map((b, bi) => renderBlock(b, si, bi, s.id))}
              </section>
            ))}

            {(docs.length > 0 || isAdmin) && (
              <section className="hc-card" data-section="docs">
                <h2 className="hc-h1" data-anchor="docs" data-heading="docs">
                  <span className="hc-badge hc-badge-lg">D</span>
                  <span>Help Documents</span>
                </h2>
                <p className="hc-p">Documents uploaded by administrators. Users can view and export available documents.</p>
                {docError ? <aside className="hc-callout"><div className="hc-callout-title">Notice</div><p>{docError}</p></aside> : null}

                {docs.length === 0 ? (
                  <p className="hc-p">No uploaded documents yet.</p>
                ) : docs.map((d) => (
                  <div key={d.id} data-anchor={`doc-${d.id}`} data-heading={`doc-${d.id}`} style={{ marginBottom: 24 }}>
                    <h3 className="hc-h2" style={{ marginTop: 12 }}>
                      <span className="hc-badge"><IconDoc size={14} /></span>
                      <span className="hc-h2-text">{d.title || d.original_name || "Document"}</span>
                    </h3>
                    {d.description ? <p className="hc-p">{d.description}</p> : null}
                    <div className="hc-table-wrap">
                      <table className="hc-table">
                        <thead><tr><th>Field</th><th>Value</th></tr></thead>
                        <tbody>
                          <tr><td><strong>File name</strong></td><td>{d.original_name || "—"}</td></tr>
                          <tr><td><strong>Type</strong></td><td>{d.content_type || "Document"}</td></tr>
                          <tr><td><strong>Size</strong></td><td>{fmtBytes(d.size_bytes) || "—"}</td></tr>
                          <tr><td><strong>Updated</strong></td><td>{fmtDate(d.updated_at || d.created_at) || "—"}</td></tr>
                        </tbody>
                      </table>
                    </div>
                    <div style={{ display: "flex", gap: 12, flexWrap: "wrap", margin: "0 0 8px" }}>
                      <a className="hc-download" href={docDownloadUrl(d)} download={d.original_name || d.title || "document"}>
                        <IconDownload />
                        <span className="hc-download-label">{isDocFile(d.original_name, d.content_type) ? "Export as DOC" : "Download"}</span>
                        {d.size_bytes ? <span className="hc-download-size">{fmtBytes(d.size_bytes)}</span> : null}
                      </a>
                      {isAdmin ? (
                        <button type="button" className="hc-close" style={{ width: "auto", padding: "0 14px", height: 44, borderRadius: 12, borderColor: "rgba(239,68,68,.35)", color: "#fca5a5" }} onClick={() => void deleteDoc(d.id)}>Delete</button>
                      ) : null}
                    </div>
                  </div>
                ))}

                {isAdmin ? (
                  <div data-anchor="doc-upload" data-heading="doc-upload" style={{ marginTop: 28 }}>
                    <h3 className="hc-h2"><span className="hc-badge">+</span><span className="hc-h2-text">Upload Document (Admin)</span></h3>
                    <p className="hc-p">Upload a help document for users. Supported formats: PDF, DOC, DOCX, PPTX, XLSX, images, MD, TXT, CSV.</p>
                    <div className="hc-table-wrap" style={{ padding: 16 }}>
                      <div style={{ display: "grid", gap: 12 }}>
                        <label style={{ display: "grid", gap: 6 }}>
                          <span style={{ fontSize: 12, color: "var(--hc-text-dim)", fontFamily: "var(--hc-font-mono)" }}>TITLE</span>
                          <input value={uploadTitle} onChange={(e) => setUploadTitle(e.target.value)} placeholder="Document title" style={{ height: 42, borderRadius: 10, border: "1px solid var(--hc-border)", background: "hsl(var(--muted) / 0.35)", color: "var(--hc-text-strong)", padding: "0 12px" }} />
                        </label>
                        <label style={{ display: "grid", gap: 6 }}>
                          <span style={{ fontSize: 12, color: "var(--hc-text-dim)", fontFamily: "var(--hc-font-mono)" }}>DESCRIPTION</span>
                          <input value={uploadDesc} onChange={(e) => setUploadDesc(e.target.value)} placeholder="Short description" style={{ height: 42, borderRadius: 10, border: "1px solid var(--hc-border)", background: "hsl(var(--muted) / 0.35)", color: "var(--hc-text-strong)", padding: "0 12px" }} />
                        </label>
                        <label style={{ display: "grid", gap: 6 }}>
                          <span style={{ fontSize: 12, color: "var(--hc-text-dim)", fontFamily: "var(--hc-font-mono)" }}>DOCUMENT FILE</span>
                          <input ref={uploadRef} type="file" accept=".pdf,.doc,.docx,.pptx,.xlsx,.png,.jpg,.jpeg,.webp,.gif,.md,.txt,.csv" style={{ color: "var(--hc-text)" }} />
                        </label>
                        <div style={{ display: "flex", justifyContent: "flex-end" }}>
                          <button type="button" className="hc-download" onClick={() => void uploadDoc()} disabled={uploading} style={{ border: 0, cursor: uploading ? "wait" : "pointer", opacity: uploading ? 0.7 : 1 }}>
                            <IconDownload />
                            <span className="hc-download-label">{uploading ? "Uploading…" : "Upload Document"}</span>
                          </button>
                        </div>
                      </div>
                    </div>
                  </div>
                ) : null}
              </section>
            )}

            <footer className="hc-footer">{meta.title}{meta.version ? ` · Version ${meta.version}` : ""}</footer>
          </div>
        </main>
      </div>

      {lightbox !== null && (
        <Lightbox figures={figures} index={lightbox} assetBase={assetBase} onClose={() => setLightbox(null)} onIndex={setLightbox} />
      )}
    </div>
  );
}

export default HelpCenter;
