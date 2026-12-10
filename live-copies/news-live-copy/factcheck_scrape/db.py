"""Shared DB helpers for factchecker_db (Postgres on 10.10.180.241). Credentials come from .env.fc (chmod 600) or the environment."""
import json
import os
from datetime import timezone
from pathlib import Path

import psycopg2
from psycopg2.extras import Json, execute_values

HERE = Path(__file__).resolve().parent
_envf = HERE / ".env.fc"
if _envf.exists():
    for _l in _envf.read_text().splitlines():
        if "=" in _l and not _l.startswith("#"):
            k, v = _l.split("=", 1)
            os.environ.setdefault(k.strip(), v.strip())

VERDICTS = ("FAKE", "MISLEADING", "LEGIT", "UNVERIFIED", "NO_VERDICT")
LLM_TAG = "llm:gemma-4-26b-a4b-it"

# organisation metadata per site slug: fills rows that arrive without it
SITE_META = {
    "pibfactcheck": ("PIB Fact Check", "IN", "government"), "altnews": ("Alt News", "IN", "ifcn"), "boomlive": ("BOOM", "IN", "ifcn"),
    "bellingcat": ("Bellingcat", "NL", "osint"), "factly": ("Factly", "IN", "ifcn"), "newschecker": ("Newschecker", "IN", "ifcn"),
    "indiatoday": ("India Today Fact Check", "IN", "ifcn"), "euvsdisinfo": ("EUvsDisinfo", "EU", "government"),
    "newsmeter": ("NewsMeter", "IN", "ifcn"), "quint_webqoof": ("The Quint WebQoof", "IN", "ifcn"),
    "vishvasnews": ("Vishvas News", "IN", "ifcn"), "snopes": ("Snopes", "US", "ifcn"), "fullfact": ("Full Fact", "GB", "ifcn"),
    "dfrac": ("DFRAC", "IN", "independent"), "factcheck_org": ("FactCheck.org", "US", "ifcn"), "politifact.com": ("PolitiFact", "US", "ifcn"),
}
_LANG_NAMES = {"telugu": "te", "marathi": "mr", "bengali": "bn", "punjabi": "pa", "kannada": "kn", "hindi": "hi", "urdu": "ur", "tamil": "ta",
               "malayalam": "ml", "gujarati": "gu", "odia": "or", "assamese": "as"}


def connect():
    return psycopg2.connect(host=os.environ["FC_DB_HOST"], port=int(os.environ.get("FC_DB_PORT", 5432)), dbname=os.environ["FC_DB_NAME"],
                            user=os.environ["FC_DB_USER"], password=os.environ["FC_DB_PASSWORD"], connect_timeout=15, options="-c TimeZone=UTC")


TEXT = ["site", "platform", "org", "country", "source_tier", "url", "lang", "title", "claim", "claim_basis", "verdict_raw", "verdict_basis",
        "claim_date", "claim_date_basis", "claimant", "author", "description", "body", "lead_image", "title_en", "claim_en"]
TS = ["published", "scraped_at"]
JS_LIST = ["claim_urls", "categories", "tags", "images", "videos", "social_embeds", "links"]
JS_OBJ = ["engagement"]
COLS = ["id"] + TEXT + ["verdict_std", "is_fact_check"] + TS + JS_LIST + JS_OBJ


# publisher rating labels in other languages (the keyword rules only know English); exact match on the lower-cased label
_TR_VERDICT = {"yanlış": "FAKE", "doğru": "LEGIT", "karma": "MISLEADING", "yanıltıcı": "MISLEADING",
               "sonuçlandırılamadı": "UNVERIFIED"}  # Teyit; "Komplo Teorisi" stays UNVERIFIED (no clear true/false call)


def std_verdict(norm, basis=None):
    """Map any scraper/LLM verdict label onto FAKE | MISLEADING | LEGIT | UNVERIFIED | NO_VERDICT."""
    n = (norm or "").strip().upper().replace(" ", "_")
    if n in ("FAKE", "MISLEADING", "LEGIT", "UNVERIFIED", "NO_VERDICT"):
        return n
    if n == "TRUE":
        return "LEGIT"
    if n == "INCONCLUSIVE":  # a publisher rating the keyword rules could not classify (Unfounded, Research in progress, ...)
        return "UNVERIFIED" if basis == "claimreview" else "NO_VERDICT"
    return "NO_VERDICT"


def norm_lang(v):
    v = (v or "").strip().lower().replace("_", "-").split("-")[0]
    v = _LANG_NAMES.get(v, v)
    return v if 2 <= len(v) <= 3 else None


_SCRIPTS = (("hi", r"[ऀ-ॿ]"), ("ur", r"[؀-ۿ]"), ("te", r"[ఀ-౿]"), ("ta", r"[஀-௿]"), ("bn", r"[ঀ-৿]"),
            ("ml", r"[ഀ-ൿ]"), ("kn", r"[ಀ-೿]"), ("gu", r"[઀-૿]"), ("pa", r"[਀-੿]"), ("or", r"[଀-୿]"),
            ("my", r"[က-႟]"), ("si", r"[඀-෿]"), ("th", r"[฀-๿]"), ("ps", r"[؀-ۿ]"), ("zh", r"[一-鿿]"))


_FAMILY = {"hi": "deva", "mr": "deva", "ne": "deva", "ur": "arab", "ps": "arab", "ar": "arab"}  # languages sharing a script cannot be told apart by script
_NON_LATIN = {code for code, _ in _SCRIPTS if code not in ("zh",)}


def detect_lang(text):
    """Language from the dominant non-Latin script of `text` (title + claim); 'en' when the text is Latin, None when there is no text."""
    import re
    t = text or ""
    letters = re.findall(r"[^\W\d_]", t)
    if len(letters) < 8:
        return None
    best = max(((len(re.findall(rx, t)), code) for code, rx in _SCRIPTS), default=(0, None))
    return best[1] if best[0] > 0.3 * len(letters) else "en"


def _s(v):
    if v is None:
        return None
    v = str(v).replace("\x00", "")
    return v if v.strip() else None


def _ts(v):
    if not v:
        return None
    try:
        from dateutil import parser
        d = parser.parse(v) if isinstance(v, str) else v
        if d.tzinfo is None:
            d = d.replace(tzinfo=timezone.utc)
        d = d.astimezone(timezone.utc)
        return d if 1990 <= d.year <= 2100 else None
    except Exception:
        return None


def _j(v, default):
    if v in (None, ""):
        v = default
    return Json(json.loads(json.dumps(v, ensure_ascii=False).replace("\\u0000", "")))


def clean(r):
    """Normalise one scraper record to the table shape (also fills org/country/tier, standard verdict, is_fact_check)."""
    r = dict(r)
    r.setdefault("platform", "web")
    for k, v in zip(("org", "country", "source_tier"), SITE_META.get(r.get("site"), (None, None, None))):
        if not r.get(k):
            r[k] = v
    r["lang"] = norm_lang(r.get("lang"))
    guess = detect_lang(f"{r.get('title') or ''} {r.get('claim') or ''}")
    if guess and (r["lang"] in (None, "en") and (r["lang"] is None or guess != "en")  # tag missing / 'en' on non-Latin text
                  or (r["lang"] in _NON_LATIN and _FAMILY.get(guess, guess) != _FAMILY.get(r["lang"], r["lang"]))):  # tagged 'hi' but text is Latin / another script
        r["lang"] = guess
    r["verdict_std"] = std_verdict(r.get("verdict_std") or r.get("verdict_norm"), r.get("verdict_basis"))
    raw = (r.get("verdict_raw") or "").strip()
    if r.get("verdict_basis") == "claimreview" and r["verdict_std"] != "NO_VERDICT":
        if len(raw) > 35:                                 # prose rating, not a label: keywords misread it ("This isn't true" -> LEGIT); Gemma decides
            r["verdict_std"] = "NO_VERDICT"
        elif raw.lower().strip(" .") in ("unproven", "unproven (retired)"):
            r["verdict_std"] = "UNVERIFIED"
        elif raw.lower().strip(" .") in _TR_VERDICT:
            r["verdict_std"] = _TR_VERDICT[raw.lower().strip(" .")]
    if r.get("is_fact_check") is None:
        if "claimreview" in (r.get("claim_basis"), r.get("verdict_basis")):
            r["is_fact_check"] = True   # the page carried schema.org ClaimReview markup
        elif r["platform"] != "web" and not (r.get("body") or "").strip():
            r["is_fact_check"] = False  # media-only social post
    if r["platform"] != "web" and r.get("description") and (r.get("body") or "")[:250] == r["description"][:250]:
        r["description"] = None         # social: the body already is the text
    return r


def to_tuple(r):
    r = clean(r)
    ifc = r.get("is_fact_check")
    return tuple([_s(r["id"])] + [_s(r.get(c)) for c in TEXT] + [r["verdict_std"], None if ifc is None else bool(ifc)]
                 + [_ts(r.get(c)) for c in TS] + [_j(r.get(c), []) for c in JS_LIST] + [_j(r.get(c), {}) for c in JS_OBJ])


# LLM-enriched fields are never overwritten by a re-scrape that only has heuristic values
_ENRICHED = ("claim", "claim_basis", "verdict_raw", "verdict_std", "verdict_basis", "is_fact_check", "claimant")
_KEEP = ("(fact_checks.claim_basis LIKE 'llm:%%' OR fact_checks.verdict_basis LIKE 'llm:%%') "
         "AND NOT (COALESCE(EXCLUDED.claim_basis,'') LIKE 'llm:%%' OR COALESCE(EXCLUDED.verdict_basis,'') LIKE 'llm:%%')")
_KEEP_OLD = ("title_en", "claim_en")  # translations: a re-scrape (which has none) must not erase them
_SET = ", ".join((f"{c}=CASE WHEN {_KEEP} THEN fact_checks.{c} ELSE EXCLUDED.{c} END" if c in _ENRICHED
                  else f"{c}=COALESCE(EXCLUDED.{c}, fact_checks.{c})" if c in _KEEP_OLD else f"{c}=EXCLUDED.{c}")
                 for c in COLS if c != "id")
SQL = (f"INSERT INTO fact_checks ({', '.join(COLS)}) VALUES %s ON CONFLICT (id) DO UPDATE SET {_SET}, updated_at=now() "
       "WHERE fact_checks.scraped_at IS NULL OR EXCLUDED.scraped_at >= fact_checks.scraped_at")


def upsert(conn, rows, page=500):
    """Insert/refresh rows (deduped inside the batch by id, longest body wins). Returns the number of NEW ids."""
    best = {}
    for r in rows:
        if not r.get("id"):
            continue
        o = best.get(r["id"])
        if o is None or len(r.get("body") or "") >= len(o.get("body") or ""):
            best[r["id"]] = r
    items = list(best.values())
    new = 0
    with conn.cursor() as cur:
        for i in range(0, len(items), page):
            chunk = items[i:i + page]
            ids = [c["id"] for c in chunk]
            cur.execute("SELECT id FROM fact_checks WHERE id = ANY(%s)", (ids,))
            new += len(set(ids) - {x[0] for x in cur.fetchall()})
            execute_values(cur, SQL, [to_tuple(c) for c in chunk], page_size=page)
    conn.commit()
    return new


def set_state(conn, source, kind, ok, rows=0, err=None):
    with conn.cursor() as cur:
        cur.execute("""INSERT INTO scrape_state (source, kind, last_ok_at, last_attempt_at, last_status, last_rows, last_error)
                       VALUES (%s, %s, CASE WHEN %s THEN now() END, now(), %s, %s, %s)
                       ON CONFLICT (source) DO UPDATE SET last_attempt_at=now(), last_status=EXCLUDED.last_status, last_rows=EXCLUDED.last_rows,
                         last_error=EXCLUDED.last_error, last_ok_at=CASE WHEN %s THEN now() ELSE scrape_state.last_ok_at END""",
                    (source, kind, ok, "ok" if ok else "error", rows, ((err or "")[:500] or None), ok))
    conn.commit()


def run_start(conn, job):
    with conn.cursor() as cur:  # a crashed earlier run of the same job must not stay 'running' forever
        cur.execute("UPDATE scrape_runs SET status='aborted', finished_at=now() WHERE job=%s AND status='running' AND started_at < now() - interval '3 hours'", (job,))
        cur.execute("INSERT INTO scrape_runs (job, status) VALUES (%s, 'running') RETURNING id", (job,))
        rid = cur.fetchone()[0]
    conn.commit()
    return rid


def run_end(conn, rid, status, new_rows, detail=""):
    with conn.cursor() as cur:
        cur.execute("UPDATE scrape_runs SET finished_at=now(), status=%s, new_rows=%s, detail=%s WHERE id=%s", (status, new_rows, detail[:2000], rid))
    conn.commit()
