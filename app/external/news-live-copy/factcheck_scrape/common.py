"""Shared helpers: source list (from Fact checkers.xlsx), record mapping, JSONL output.

Everything in this folder is self-contained. Nothing here imports from, writes to,
or shares a database with social_media/.
"""
from __future__ import annotations

import json
import re
from datetime import datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parent
import os
RAW = Path(os.environ["FC_RAW_DIR"]) if os.environ.get("FC_RAW_DIR") else ROOT / "raw"   # incremental runs use their own dir
OUT_FILE = ROOT.parent / "factcheckers.jsonl"

# 3 years back from "now" (UTC, naive for the vendored telegram code)
YEARS = 3
def start_date_utc() -> datetime:
    if os.environ.get("FC_SINCE"):   # incremental run: ISO date/time (UTC)
        return datetime.fromisoformat(os.environ["FC_SINCE"]).replace(tzinfo=None)
    return (datetime.now(timezone.utc) - timedelta(days=365 * YEARS + 1)).replace(tzinfo=None)

# --- sources: green (non-red) rows of backend/Fact checkers.xlsx --------------------
# source_tier: ifcn = IFCN signatory fact-checker; government = government unit;
# osint = independent investigative outfit (not an IFCN fact-check signatory).
ORGS = {
    "pibfactcheck": dict(org="PIB Fact Check", country="IN", source_tier="government"),
    "altnews": dict(org="Alt News", country="IN", source_tier="ifcn"),
    "boomlive": dict(org="BOOM Live", country="IN", source_tier="ifcn"),
    "bellingcat": dict(org="Bellingcat", country="NL", source_tier="osint"),
    "factly": dict(org="Factly", country="IN", source_tier="ifcn"),
    "newschecker": dict(org="Newschecker", country="IN", source_tier="ifcn"),
    "indiatoday": dict(org="India Today Fact Check", country="IN", source_tier="ifcn"),
    "euvsdisinfo": dict(org="EUvsDisinfo", country="EU", source_tier="government"),
}

SOURCES = [
    # platform, site, handle/name used by the scraper
    ("telegram", "pibfactcheck", "PIB_FactCheck"),
    ("instagram", "pibfactcheck", "PIBFactCheck"),
    ("instagram", "altnews", "altnews.in"),
    ("instagram", "boomlive", "boomlive_in"),
    ("instagram", "bellingcat", "Bellingcatofficial"),
    ("instagram", "factly", "Factlyindia"),
    ("instagram", "euvsdisinfo", "EUvsDisinfo"),
    ("whatsapp", "pibfactcheck", "PIB Fact Check"),
    ("whatsapp", "factly", "Factly"),
    ("whatsapp", "newschecker", "Newschecker"),
    ("whatsapp", "indiatoday", "India Today Fact Check"),
]

URL_RE = re.compile(r"https?://[^\s<>\"')\]]+")
TAG_RE = re.compile(r"(?<!\w)#(\w+)", re.UNICODE)

# --- claim / verdict heuristics (text-only; marked as such in *_basis) ---------------
_MARKER = re.compile(r"#\s*(?:PIB)?Fact\s*Check\b[:：]?|(?<!\w)Fact\s*:|(?<!\w)सच्चाई\s*[:：]", re.I)
_LINE_RULES = [
    ("MISLEADING", re.compile(r"misleading|out of context|misattributed|partly (?:false|true)|old video|old image|old photo|"
                              r"पुराना (?:वीडियो|फोटो)|भ्रामक|गुमराह", re.I)),
    ("FAKE", re.compile(r"\bfake\b|\bfalse\b|fabricated|\bhoax\b|morphed|doctored|deepfake|ai[- ]generated|"
                        r"\bfraud|\bscam|not true|baseless|❌|फर्जी|फेक|झूठ|फ़र्ज़ी|भ्रम", re.I)),
    ("TRUE", re.compile(r"\bis (?:true|correct|genuine|authentic)\b|\bgenuine\b|\bauthentic\b|सही है|सच है", re.I)),
]


def clean_text(text: str) -> str:
    """Telegram markdown (**bold**, __italic__) -> plain text."""
    t = re.sub(r"\[([^\]]+)\]\((?:https?://)[^)]*\)", r"\1", text or "")   # [text](url) -> text
    t = t.replace("**", "").replace("__", "")
    return re.sub(r"[ \t]+\n", "\n", t).strip()


def split_claim(text: str) -> tuple[str, str, str]:
    """Return (claim, fact_part, basis). Falls back to first line."""
    m = _MARKER.search(text)
    if m and m.start() > 10:
        claim = re.sub(r"\s+", " ", text[: m.start()]).strip()
        claim = re.sub(r"^(?:claim\s*[:：]\s*)", "", claim, flags=re.I)
        return claim[:600], text[m.end():], "text_before_factcheck_marker"
    return first_line(text), text, "post_first_line"


def guess_verdict(fact_part: str, title: str = "") -> tuple[str, str, str]:
    """Look only at the first 3 non-empty lines of the fact part (then the title), so
    boilerplate footers ('refrain from sharing misleading content') cannot match."""
    lines = [l.strip() for l in fact_part.splitlines() if l.strip()][:3]
    for l in lines + ([title] if title else []):
        for name, rx in _LINE_RULES:
            if rx.search(l):
                return l[:300], name, "text keyword heuristic"
    return "", "", ""


def first_line(text: str, limit: int = 200) -> str:
    for ln in (text or "").splitlines():
        ln = ln.strip()
        if ln:
            return ln if len(ln) <= limit else ln[: limit - 1].rstrip() + "…"
    return ""


ENRICH_CACHE = ROOT / "enrich_cache.jsonl"
_VALID_VERDICTS = {"FAKE", "MISLEADING", "TRUE", "UNVERIFIED", ""}
LLM_TAG = "llm:gemma-4-26b-a4b-it"
_enrich = None


def enrichment() -> dict:
    global _enrich
    if _enrich is None:
        _enrich = {}
        if ENRICH_CACHE.exists():
            for ln in ENRICH_CACHE.open(encoding="utf-8"):
                if ln.strip():
                    d = json.loads(ln)
                    if "error" not in d:
                        _enrich[d["id"]] = d
    return _enrich


def detect_lang(text: str) -> str:
    t = URL_RE.sub("", text or "")
    t = re.sub(r"[#@]\w+", "", t).strip()
    if len(t) < 12:
        return ""
    try:
        from langdetect import DetectorFactory, detect
        DetectorFactory.seed = 0
        return detect(t)
    except Exception:
        return ""


def build_record(*, platform: str, site: str, native_id, url: str, text: str, published: str,
                 lang: str = "", author: str = "", images=None, videos=None, extra=None,
                 scraped_at: str | None = None, external_links=None) -> dict:
    text = clean_text(text)
    lang = lang or detect_lang(text)
    meta = ORGS[site]
    title = first_line(text)
    claim, fact_part, claim_basis = split_claim(text)
    vraw, vnorm, vbasis = guess_verdict(fact_part, title)
    links = [{"url": u, "text": ""} for u in (external_links if external_links is not None
             else [u.rstrip(".,;") for u in URL_RE.findall(text)])]
    images = images or []
    rid = f"{site}:{platform}:{native_id}"
    llm = enrichment().get(rid)
    extra_fields = {}
    if llm:
        vn = llm.get("verdict_norm", "")
        vn = vn if vn in _VALID_VERDICTS else ""
        extra_fields["is_fact_check"] = bool(llm.get("is_fact_check"))
        if llm.get("is_fact_check") and llm.get("claim"):
            claim, claim_basis = llm["claim"], LLM_TAG
        else:
            claim, claim_basis = "", "none"          # not a fact-check post: no claim to report
        vraw, vnorm, vbasis = (llm.get("verdict_raw", ""), vn, LLM_TAG) if vn else ("", "", "")
        claimant = llm.get("claimant", "")
    else:
        claimant = ""
    rec = {
        "id": rid,
        "site": site,
        "org": meta["org"],
        "country": meta["country"],
        "source_tier": meta["source_tier"],
        "url": url,
        "lang": lang or "",
        "title": title,
        "claim": claim if llm else (claim or title),
        "claim_basis": claim_basis,
        "verdict_raw": vraw,
        "verdict_norm": vnorm,
        "verdict_basis": vbasis,
        "rating_value": "",
        "published": published,
        "modified": published,
        "claim_date": "",
        "claim_date_basis": "none",
        "claim_date_candidates": [],
        "claimant": claimant,
        "claim_urls": [],
        "author": author,
        "categories": [],
        "tags": TAG_RE.findall(text),
        "description": text if len(text) <= 300 else text[:299].rstrip() + "…",
        "body": text,
        "images": images,
        "videos": videos or [],
        "social_embeds": [],
        "links": links,
        "lead_image": images[0]["url"] if images else "",
        "scraped_at": scraped_at or datetime.now(timezone.utc).isoformat(timespec="seconds"),
        # extras not in the article-site schema
        "platform": platform,
        "engagement": extra or {},
        **extra_fields,
    }
    return rec


def write_raw(name: str, records: list[dict]) -> Path:
    RAW.mkdir(exist_ok=True)
    p = RAW / f"{name}.jsonl"
    with p.open("w", encoding="utf-8") as f:
        for r in records:
            f.write(json.dumps(r, ensure_ascii=False) + "\n")
    return p


def remap(r: dict) -> dict:
    """Rebuild a record from its stored fields so mapping fixes apply without re-scraping."""
    native = r["id"].split(":", 2)[2]
    return build_record(
        platform=r["platform"], site=r["site"], native_id=native, url=r["url"], text=r["body"],
        published=r["published"], lang=r.get("lang", ""), author=r.get("author", ""),
        images=r.get("images"), videos=r.get("videos"), extra=r.get("engagement"),
        scraped_at=r.get("scraped_at"), external_links=[l["url"] for l in r.get("links", [])])


def merge_all() -> int:
    """Merge raw/*.jsonl into ../factcheckers.jsonl (dedupe by id, newest first)."""
    seen, rows = set(), []
    for p in sorted(RAW.glob("*.jsonl")):
        for ln in p.open(encoding="utf-8"):
            if not ln.strip():
                continue
            r = remap(json.loads(ln))
            if r["id"] in seen:
                continue
            seen.add(r["id"])
            rows.append(r)
    cutoff = start_date_utc().isoformat()
    rows = [r for r in rows if (r.get("published") or "9999") >= cutoff]
    rows.sort(key=lambda r: r.get("published") or "", reverse=True)
    tmp = OUT_FILE.with_suffix(".jsonl.tmp")
    with tmp.open("w", encoding="utf-8") as f:
        for r in rows:
            f.write(json.dumps(r, ensure_ascii=False) + "\n")
    tmp.replace(OUT_FILE)
    return len(rows)


if __name__ == "__main__":
    print(merge_all(), "records ->", OUT_FILE)
