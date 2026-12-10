"""
backend/pdf_ocr.py

OCR fallback for PDF/scanned-document sources -- mod.gov.np, pri.gov.np, and
nepjol.info (Nepali government and academic sites whose real content is
scanned PDFs, not HTML article text; see CLAUDE.md's OCR-feasibility
session). These sites' actual document links aren't even present in the
plain server HTML on mod.gov.np/pri.gov.np -- confirmed live, the real
`.pdf` URL (a different CDN subdomain entirely, e.g. giwmscdnone.gov.np) is
injected client-side by JS, so it only shows up once fetched through
cloakbrowser_service's real browser.

Kept as a standalone module (no crawler.py/queue_manager.py imports at
module load time) so it can be lazily imported only when a domain actually
needs it -- easyocr pulls in torch, a heavy, slow-to-import dependency that
every other domain's crawl should never pay for.

Confirmed live on a real mod.gov.np scan: the PDF's native/embedded text
layer (from old scanner software, "IJ Scan Utility") decodes as ASCII-range
mojibake, not real Devanagari -- for a genuinely scanned page with no usable
digital text layer, OCR was the only path to real content. Native text
extraction is tried first per page and preferred when it looks like real
content, since plenty of PDFs genuinely do have a usable text layer.

2026-08-28: the easyocr OCR fallback is DISABLED (see _get_reader() and the
call site in extract_pdf_text() below, both commented out) -- see CLAUDE.md's
2026-08-28 checkpoint. easyocr pulls in torch and runs CPU-only inference
that takes 60-250s/page and is heavy enough on RAM that it triggered an
OpenBLAS out-of-memory failure that froze the entire backend process on this
machine (no GPU here; easyocr is a CPU/GPU-both library but is genuinely
slow and memory-hungry without one). PyMuPDF's native text.get_text() is now
the ONLY extraction path -- genuinely scanned pages with no digital text
layer (mod.gov.np, some nepjol.info PDFs) will legitimately come back empty
rather than OCR'd. Re-enable only on a machine with a real GPU, or after
adding real process isolation + a hard timeout around the OCR call so a
hang there can never take down the shared backend process again.
"""
import html
import re
import threading
from datetime import datetime, timezone
from typing import Optional, Tuple
from urllib.parse import urlparse

PDF_OCR_LANGUAGES = ["ne", "en"]


def is_likely_pdf_ocr_candidate(url: str, domain: str) -> bool:
    """Cheap pre-filter before paying for a CloakBrowser round-trip: skip
    pages that obviously aren't a content page (galleries, carousels,
    team/staff pages, bare category listings) so the one shared
    cloakbrowser_service session isn't tied up on pages that will never
    have a PDF to find, crowding out the page that actually does. Live-
    caught on mod.gov.np: without this, dozens of thin /gallery/,
    /carousel-detail/, /our-team-detail/ pages each queued a CloakBrowser
    fetch, and the one real /content/ page with an actual PDF link lost
    the race (CloakBrowser was busy on a junk page) and never got OCR'd."""
    path = urlparse(url).path.lower()
    if domain in ("mod.gov.np", "pri.gov.np"):
        # "/content/<id>/..." is the per-notice detail page (mod.gov.np's
        # pattern). "/category/..." was an initial guess (pri.gov.np's
        # publication-listing pages) that turned out to be wrong once
        # checked directly -- pri.gov.np's real PDF links actually live on
        # the bare homepage itself (a "latest publications" widget),
        # confirmed live via CloakBrowser on 2026-08-21: /category/publication
        # has zero PDF-like links, https://pri.gov.np/ has the real,
        # current ones. Keeping /category/ too since it's cheap and some
        # other category page may yet have one; the root path ("" or "/")
        # is the actual fix.
        return path in ("", "/") or "/content/" in path or "/category/" in path
    if domain == "nepjol.info":
        return "/article/" in path or "/issue/" in path
    return True

# DISABLED 2026-08-28 -- see the module docstring. Left in place, commented
# out, rather than deleted: this is the whole re-enable path on a GPU
# machine, once paired with real timeout/isolation around the call.
# _reader = None
# _reader_lock = threading.Lock()
#
#
# def _get_reader():
#     """Lazily launches the easyocr Reader once per process (model-weight
#     load takes a few seconds) and reuses it for every subsequent page."""
#     global _reader
#     with _reader_lock:
#         if _reader is None:
#             import easyocr
#             _reader = easyocr.Reader(PDF_OCR_LANGUAGES, gpu=False)
#         return _reader


def is_pdf_response(content_type: Optional[str], url: str, first_bytes: bytes) -> bool:
    """Content-based PDF detection, not just a URL '.pdf' guess -- OJS
    platforms (nepjol.info) serve real PDFs from controller routes like
    '/article/download/123/456' with no '.pdf' in the URL at all."""
    if content_type and "application/pdf" in content_type.lower():
        return True
    if (url or "").lower().split("?")[0].endswith(".pdf"):
        return True
    return (first_bytes or b"")[:5] == b"%PDF-"


def _parse_pdf_date(raw: str) -> Optional[datetime]:
    """PDF date format: D:YYYYMMDDHHmmSS(+/-HH'MM'). A scan's creation date
    (when the document was digitized) is a reasonable publish-date proxy
    for a government notice -- confirmed live: a mod.gov.np PDF's
    creationDate (2026-07-30) matched its filename's embedded scan date
    and the OCR'd text's own stated meeting date."""
    m = re.match(r"D:(\d{4})(\d{2})(\d{2})", raw or "")
    if not m:
        return None
    try:
        return datetime(int(m.group(1)), int(m.group(2)), int(m.group(3)), tzinfo=timezone.utc)
    except ValueError:
        return None


_COMMON_ENGLISH_STOPWORDS = {
    "the", "and", "of", "to", "in", "is", "for", "on", "that", "with",
    "this", "are", "from", "an", "was", "will", "have", "not", "but",
}


def _looks_like_real_text(text: str) -> bool:
    """Heuristic for whether a PDF page's native (non-OCR) text layer is
    real Unicode content vs. legacy-font mojibake. Confirmed live on
    mod.gov.np: its embedded text layer decodes as Latin letters/
    punctuation that ARE individually alphabetic (so a naive "looks like
    words" ratio check scores it ~93% "real") but never form actual words
    -- even though the actual document is Nepali. Real Devanagari text
    (proper Unicode) or real English (which reliably contains common short
    stopwords -- "the", "and", "of", ...) both pass; scrambled legacy-font
    glyph mappings essentially never produce those specific short words by
    chance, so this catches the mojibake case a letters-only check cannot.
    """
    text = (text or "").strip()
    if len(text) < 200:
        return False
    devanagari_count = sum(1 for c in text if 0x0900 <= ord(c) <= 0x097F)
    if devanagari_count >= 20:
        return True
    tokens = re.findall(r"[a-zA-Z']+", text.lower())
    # Distinct stopwords, not raw count -- a scrambled legacy-font mapping
    # can easily produce the same short 1-2 letter "word" several times by
    # pure chance (confirmed live: mojibake matching "a" x3 + "to" + "or"
    # cleared a raw-count threshold of 5). Requiring several DIFFERENT
    # common words is a much stronger signal that real English is present.
    distinct_hits = {t for t in tokens if t in _COMMON_ENGLISH_STOPWORDS}
    return len(distinct_hits) >= 4


def extract_pdf_text(
    pdf_bytes: bytes, max_ocr_pages: int = 2, min_date: Optional[datetime] = None
) -> Tuple[str, Optional[datetime]]:
    """Returns (text, published_date_guess). Prefers each page's native
    text layer when it looks like real content (fast, no OCR); only OCRs
    pages whose native layer is empty/unreadable, capped at
    `max_ocr_pages` -- OCR takes ~60-90s/page on CPU, and a government
    notice's substantive content is almost always on the first page or
    two, with later pages being annexes/tables/signatures. Bounded
    deliberately so a multi-page scan can't blow through the crawl-task
    watchdog budget (see PDF_OCR_DOMAINS' extended budget in
    queue_manager.py).

    If `min_date` is given and the PDF's own metadata creationDate is
    older than it, OCR is skipped entirely and only the date is returned --
    a full_dump crawl's recency cutoff would discard this document anyway
    regardless of its text, so there's no reason to pay 60-250s of OCR for
    it. This matters a lot in practice: a PDF-heavy domain can easily have
    hundreds of historical documents queued for a fresh OCR check (e.g.
    after a DiscoveryCache reset), nearly all outside any real search's
    recency window -- without this, checking all of them serially through
    the one shared CloakBrowser+OCR path would take hours for zero benefit.
    """
    import fitz  # PyMuPDF

    doc = fitz.open(stream=pdf_bytes, filetype="pdf")
    try:
        published_date = _parse_pdf_date((doc.metadata or {}).get("creationDate", ""))
        if min_date and published_date and published_date < min_date:
            return "", published_date

        parts = []
        for i, page in enumerate(doc):
            native = page.get_text() or ""
            if _looks_like_real_text(native):
                parts.append(native)
            # else: no digital text layer (a genuine scan) -- OCR fallback
            # disabled 2026-08-28, see module docstring. Page contributes no
            # text rather than being OCR'd.
        return "\n\n".join(p for p in parts if p.strip()), published_date
    finally:
        doc.close()


def build_synthetic_html(ocr_text: str, published_date: Optional[datetime], title: str = "") -> str:
    """Wraps OCR'd text as a minimal HTML document so it flows through the
    EXISTING analyze_page()/keyword-matching/date-extraction pipeline
    completely unchanged -- no changes needed to analyze_page, crawl_url_task's
    storage logic, or dedup. The date is injected as a normal
    article:published_time meta tag, which analyze_page's date extraction
    already knows how to read."""
    date_meta = (
        f'<meta property="article:published_time" content="{published_date.isoformat()}">'
        if published_date else ""
    )
    return (
        "<html><head>"
        f"<title>{html.escape(title or 'Untitled')}</title>"
        f"{date_meta}"
        "</head><body><article>"
        f"{html.escape(ocr_text)}"
        "</article></body></html>"
    )


def find_pdf_links_in_html(html_content: str, base_url: str) -> list:
    """Cheap, no-network scan of already-fetched HTML for links that
    plausibly point at a PDF. Used to avoid a second CloakBrowser round-
    trip when the page's HTML was already obtained through CloakBrowser
    once (crawler.py's own 403 -> Selenium -> CloakBrowser fallback chain
    hits pri.gov.np's category pages routinely) -- CloakBrowser is a
    single shared browser session, so every avoidable extra fetch matters."""
    from urllib.parse import urljoin
    from bs4 import BeautifulSoup

    try:
        soup = BeautifulSoup(html_content or "", "html.parser")
    except Exception:
        return []
    links = []
    for a in soup.find_all("a", href=True):
        href = a["href"]
        if any(marker in href.lower() for marker in (".pdf", "/download/", "/galley/")):
            links.append(urljoin(base_url, href))
    return links


def _download_and_ocr_candidates(candidates: list, max_pdfs: int, max_ocr_pages: int,
                                  min_date: Optional[datetime] = None):
    """Shared by both discovery paths below: downloads each PDF candidate
    (verifying real Content-Type/magic-bytes first, since URL-pattern
    matching alone would accept OJS download-controller routes that
    sometimes 404 or redirect to an HTML error page) and OCRs it."""
    import requests as _requests

    texts = []
    best_date = None
    checked = 0
    for pdf_url in candidates:
        if checked >= max_pdfs:
            break
        try:
            resp = _requests.get(pdf_url, timeout=30)
            resp.raise_for_status()
        except Exception as dl_err:
            print(f"[PDF OCR] Failed to download candidate {pdf_url}: {dl_err}")
            continue
        if not is_pdf_response(resp.headers.get("Content-Type"), pdf_url, resp.content[:5]):
            continue
        checked += 1
        text, date = extract_pdf_text(resp.content, max_ocr_pages=max_ocr_pages, min_date=min_date)
        if text:
            texts.append(text)
        if date and (best_date is None or date > best_date):
            best_date = date
    return texts, best_date


def find_and_ocr_pdf(
    url: str,
    already_fetched_html: Optional[str] = None,
    max_pdfs: int = 1,
    max_ocr_pages: int = 2,
    min_date: Optional[datetime] = None,
) -> Tuple[Optional[str], Optional[datetime], Optional[str]]:
    """Finds PDF link(s) for `url` and OCRs them. Tries `already_fetched_html`
    first (a free, no-network check) -- if the normal fetch already went
    through CloakBrowser (crawler.py's 403->Selenium->CloakBrowser fallback
    chain), any JS-injected PDF link is already sitting in that HTML, so a
    second CloakBrowser round-trip would be pure waste. Only calls
    cloakbrowser_service itself when that turns up nothing. `min_date`
    (the search's own recency cutoff) lets OCR be skipped entirely for a
    PDF whose own metadata date is already too old -- see extract_pdf_text.
    Returns (combined_text_or_None, best_date_or_None, page_title_or_None).
    """
    if already_fetched_html:
        candidates = find_pdf_links_in_html(already_fetched_html, url)
        if candidates:
            texts, best_date = _download_and_ocr_candidates(candidates, max_pdfs, max_ocr_pages, min_date)
            if texts:
                return "\n\n".join(texts), best_date, None

    from backend import cloakbrowser_client

    try:
        # busy_timeout=200: several crawl threads on a PDF-heavy domain
        # legitimately want to check different URLs at once, but only one
        # CloakBrowser session exists -- wait for a turn instead of the
        # client default's 2s fail-fast, which would mean only the first
        # thread to reach this line all run ever gets checked and every
        # other real document permanently loses the race (see the
        # PDF_OCR_DOMAINS note in queue_manager.py's record_success gate).
        result = cloakbrowser_client.fetch(
            url, wait_seconds=4.0, include_html=False, max_links=300, busy_timeout=200.0
        )
    except Exception as fetch_err:
        print(f"[PDF OCR] CloakBrowser fetch failed for {url}: {fetch_err}")
        return None, None, None
    if result.get("error"):
        return None, None, None

    candidates = [
        link for link in (result.get("sample_links") or [])
        if any(marker in link.lower() for marker in (".pdf", "/download/", "/galley/"))
    ]
    texts, best_date = _download_and_ocr_candidates(candidates, max_pdfs, max_ocr_pages, min_date)
    if not texts:
        return None, None, None
    return "\n\n".join(texts), best_date, result.get("title")
