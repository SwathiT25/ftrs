"""English translations of the non-English text the UI shows (event headline and summary, member-item headlines, article titles).

Why this way
  * Gemma, the shared server the pipeline already uses (at most 4 concurrent requests, paused while the server reports pressure). Article text is not sent to any
    outside translation service.
  * Stored in `translations`, keyed by md5(source text): the API joins on md5(text), so an event whose headline changes just gets a new row, and the original text
    is never touched. The UI shows the original and the English line under it, labelled as a machine translation.
  * Only text that is not English is translated: script-based detection for non-Latin scripts (Bengali, Gurmukhi, Devanagari, Arabic, Han, ...), a stop-word test
    for Latin-script languages (Spanish, French, German, Portuguese, Indonesian, Turkish, ...). English text is never sent.
  * Whole article bodies (translate_articles): the popup shows the full article read from the source table, with its English translation under it for a non-English
    article. A body is cut into chunks of at most CHUNK_CHARS (paragraph / sentence boundaries), translated, joined, and stored under md5(body) like the rest.
Never fails a tick: callers wrap it; a batch that cannot be translated is skipped and retried by the next run.
"""
from __future__ import annotations

import asyncio
import hashlib
import json
import re
import sys
import time
from collections import Counter
from pathlib import Path

from evg_paths import TME  # noqa: E402  (EVG_TME_DIR)
CONC = 4                      # rule: at most 4 concurrent Gemma requests
BATCH_ITEMS, BATCH_CHARS = 8, 2600
MODEL = "gemma"

_BLOCKS = [(0x0980, 0x09FF, "bn"), (0x0A00, 0x0A7F, "pa"), (0x0900, 0x097F, "hi"), (0x0A80, 0x0AFF, "gu"), (0x0B80, 0x0BFF, "ta"), (0x0C00, 0x0C7F, "te"),
           (0x0D00, 0x0D7F, "ml"), (0x0C80, 0x0CFF, "kn"), (0x0B00, 0x0B7F, "or"), (0x0D80, 0x0DFF, "si"), (0x0600, 0x06FF, "ar"), (0x0750, 0x077F, "ar"),
           (0x0400, 0x04FF, "ru"), (0x4E00, 0x9FFF, "zh"), (0x3400, 0x4DBF, "zh"), (0x3040, 0x30FF, "ja"), (0xAC00, 0xD7AF, "ko"), (0x0E00, 0x0E7F, "th"),
           (0x1000, 0x109F, "my"), (0x0E80, 0x0EFF, "lo"), (0x0590, 0x05FF, "he"), (0x0370, 0x03FF, "el"), (0x1780, 0x17FF, "km")]
_STOP = {
    "en": "the of and to in a is that for on with as by at from it this are was be have has an or not but will their its they he she said says after over into about more new than also who which".split(),
    "es": "el la los las de del y en que un una por con para es se su sus al lo como más pero sobre entre tras desde".split(),
    "fr": "le la les des du de et en que un une pour avec est sur dans par au aux ce cette son ses plus mais après entre".split(),
    "de": "der die das und den dem des ein eine zu mit von für ist auf im nicht sich auch nach bei über aus wie wird sind".split(),
    "pt": "o a os as de do da dos das e em que um uma para com por no na é se seu mais mas sobre entre após".split(),
    "id": "yang dan di ke dari untuk dengan ini itu pada adalah akan tidak juga oleh dalam para atau sebagai telah dapat".split(),
    "tr": "ve bir bu için ile de da çok daha olarak olan gibi en ama kadar sonra göre var değil ise".split(),
    "it": "il lo la gli le di del della e in che un una per con è su non si più ma dopo tra dal sul".split(),
}


def detect(text: str | None) -> str:
    """'en' for English or unknown, otherwise a language / script code."""
    s = (text or "").strip()
    if len(s) < 3:
        return "en"
    letters = [ch for ch in s if ch.isalpha()]
    if not letters:
        return "en"
    blocks = Counter()
    for ch in letters:
        o = ord(ch)
        if o > 0x24F:
            for lo, hi, code in _BLOCKS:
                if lo <= o <= hi:
                    blocks[code] += 1
                    break
            else:
                blocks["other"] += 1
    if blocks and sum(blocks.values()) / len(letters) > 0.3:
        return blocks.most_common(1)[0][0]
    words = [w.lower() for w in re.findall(r"[^\W\d_]+", s)]
    if len(words) < 6:
        return "en"
    ratio = {lang: sum(1 for w in words if w in set(sw)) / len(words) for lang, sw in _STOP.items()}
    best = max((k for k in ratio if k != "en"), key=lambda k: ratio[k])
    return best if ratio[best] >= 0.18 and ratio[best] > 1.5 * ratio["en"] else "en"


def needs_translation(text: str | None) -> bool:
    return detect(text) != "en"


# ------------------------------------------------------------------------------------------------ what to translate
SOURCES_SQL = """
    select e.headline from events e where e.status = 'open'
    union select e.summary from events e where e.status = 'open'
    union select i.headline from events e join event_members m using (event_id) join items i using (item_uid) where e.status = 'open'
    union select i.summary from events e join event_members m using (event_id) join items i using (item_uid) where e.status = 'open'
    union select a.title from events e join event_members m using (event_id) join items i using (item_uid) join articles a on a.article_id = i.article_id where e.status = 'open'
    union select s.title from stories s
    union select ia.name from events e join event_members m using (event_id) join item_actors ia on ia.item_uid = m.item_uid where e.status = 'open'
"""


def pending(evg_conn, limit: int = 600) -> list[tuple[str, str]]:
    """[(text, lang)] of non-English strings that have no translation yet (newest events first is not needed: the set is small)."""
    cur = evg_conn.cursor()
    cur.execute(f"select t.s from ({SOURCES_SQL}) t(s) where t.s is not null and length(t.s) >= 3 and not exists (select 1 from translations x where x.h = md5(t.s))")
    out = []
    for (s,) in cur.fetchall():
        lang = detect(s)
        if lang != "en":
            out.append((s, lang))
    out.sort(key=lambda p: len(p[0]))                       # short strings first: headlines before long summaries
    return out[:limit]


# ------------------------------------------------------------------------------------------------ Gemma
SYSTEM = ("You translate news text into English. The user gives a JSON list of strings in any language (possibly mixed, or romanised). "
          'Return JSON {"translations": [...]} with exactly one English translation per input string, in the same order. '
          "Translate faithfully: keep names, numbers, dates, quotes and place names; do not summarise, explain or add anything; "
          "if a string is already English, return it unchanged. Output the JSON only.")


def _batches(items: list[tuple[str, str]]):
    cur, n = [], 0
    for it in items:
        if cur and (len(cur) >= BATCH_ITEMS or n + len(it[0]) > BATCH_CHARS):
            yield cur
            cur, n = [], 0
        cur.append(it)
        n += len(it[0])
    if cur:
        yield cur


async def _translate(pool, G, Model, texts: list[str]) -> list[str] | None:
    """One batch -> translations in order, or None. A batch that comes back with the wrong count is split in half and retried."""
    obj, _err = await G.ask(pool, SYSTEM, json.dumps(texts, ensure_ascii=False), Model, temperature=0.0, tag="evg_tr", max_tokens=min(6000, 400 + 4 * sum(len(t) for t in texts)), retries=2)
    if obj is not None and len(obj.translations) == len(texts) and all(isinstance(x, str) and x.strip() for x in obj.translations):
        return [x.strip() for x in obj.translations]
    if len(texts) == 1:
        return None
    mid = len(texts) // 2
    a, b = await _translate(pool, G, Model, texts[:mid]), await _translate(pool, G, Model, texts[mid:])
    return (a + b) if a is not None and b is not None else None


async def _run(batches: list[list[tuple[str, str]]]) -> list[tuple[str, str, str]]:
    sys.path.insert(0, str(TME / "teacher"))
    import _gemma as G                                       # the shared client the pipeline uses (loads the pipeline config in isolation)
    from pydantic import BaseModel

    class Translations(BaseModel):
        translations: list[str]

    pool = await G.make_pool("evg_translate", CONC)
    sem = asyncio.Semaphore(CONC)
    done: list[tuple[str, str, str]] = []

    async def one(b):
        async with sem:
            res = await _translate(pool, G, Translations, [t for t, _ in b])
        if res:
            done.extend((src, lang, en) for (src, lang), en in zip(b, res))

    await asyncio.gather(*[one(b) for b in batches])
    await pool.close()
    return done


def translate_pending(evg_conn, limit: int = 400, dry_run: bool = False) -> dict:
    """Translate the non-English strings the UI shows that have no translation yet. Returns counts. Skips (and says why) while Gemma is down or under pressure."""
    todo = pending(evg_conn, limit)
    stats = {"pending": len(todo), "by_lang": dict(Counter(l for _, l in todo))}
    if dry_run or not todo:
        return stats
    sys.path.insert(0, str(TME))
    from stages import gemma_ok                              # same guard as the other Gemma steps
    ok, why = gemma_ok()
    if not ok:
        stats["skipped"] = why
        return stats
    t = time.time()
    done = asyncio.run(_run(list(_batches(todo))))
    cur = evg_conn.cursor()
    for src, lang, en in done:
        cur.execute("insert into translations(h, lang, en, model) values (md5(%s), %s, %s, %s) on conflict (h) do nothing", (src, lang, en, MODEL))
    evg_conn.commit()
    stats.update(translated=len(done), failed=len(todo) - len(done), secs=round(time.time() - t, 1))
    return stats


# ------------------------------------------------------------------------------------------------ whole article bodies
CHUNK_CHARS = 2000
# where the full text of an article lives: raw table -> (id column, title column, text column)
BODY_TABLES = {"scraped_articles": ("id", "article_title", "article_content"), "scraped_articles_trusted": ("id", "article_title", "article_content"),
               "satp_incidents": ("incident_id", None, "description"), "satp_terrorism_updates": ("update_id", "headline", "summary"),
               "satp_second_sight_articles": ("article_id", "title", "article")}
_SENT_END = re.compile(r"(?<=[.!?\u0964\u06d4\u3002])\s+")


def split_chunks(text: str, cap: int = CHUNK_CHARS) -> list[str]:
    """Cut a body into chunks of at most `cap` characters at paragraph, then sentence, then hard boundaries. Joined with a blank line they read as the same text."""
    out, cur = [], ""

    def flush():
        nonlocal cur
        if cur.strip():
            out.append(cur.strip())
        cur = ""

    for para in re.split(r"\n\s*\n|\n", text or ""):
        para = para.strip()
        if not para:
            continue
        pieces = [para]
        if len(para) > cap:
            pieces, buf = [], ""
            for sent in _SENT_END.split(para):
                while len(sent) > cap:                                  # no sentence end in sight: cut hard
                    if buf:
                        pieces.append(buf); buf = ""
                    pieces.append(sent[:cap]); sent = sent[cap:]
                if buf and len(buf) + len(sent) + 1 > cap:
                    pieces.append(buf); buf = ""
                buf = f"{buf} {sent}".strip()
            if buf:
                pieces.append(buf)
        for piece in pieces:
            if cur and len(cur) + len(piece) + 2 > cap:
                flush()
            cur = f"{cur}\n\n{piece}" if cur else piece
    flush()
    return out


# ------------------------------------------------------------------------------------------------ translations that already exist at the source
SOURCE_TRANSLATED = {"scraped_articles": "gdelt_translated", "scraped_articles_trusted": "trustedsource_translated"}      # raw.<table>.source_id = the scraped article's id


def source_translation_triples(rows: list[tuple], evg_titles: dict) -> list[tuple[str, str, str]]:
    """Pure: rows from the source translation table joined to the original [(id, original_title, original_body, translated_title, translated_content, lang)] and the title the
    pipeline stored for each article {id: title} -> [(source text, lang, English)] ready for the `translations` table (keyed by md5(source text)): the title as stored, the title as
    scraped (they can differ), and the full body. Empty or unchanged translations are left out."""
    out = []
    for rid, o_title, o_body, t_title, t_body, lang in rows:
        for src, en in ((evg_titles.get(rid), t_title), (o_title, t_title), (o_body, t_body)):
            if src and en and en.strip() and src.strip() != en.strip():
                out.append((src, lang or detect(src), en))
    return out


def import_source_translations(evg_conn, src_conn, dry_run: bool = False) -> dict:
    """Use the translations the data team already made (raw.trustedsource_translated, raw.gdelt_translated; status 'translated') for the articles of the current events instead of
    translating them again: article titles and full bodies go into `translations` (model = the source table), so every place that shows an English line finds them. Anything the
    source has not translated yet (status pending / failed / no row) is left for the Gemma step. Read-only on the source."""
    from psycopg2.extras import execute_values
    cur = evg_conn.cursor()
    cur.execute("select distinct a.article_id, a.title from articles a join items i on i.article_id = a.article_id join event_members m on m.item_uid = i.item_uid "
                "join events e on e.event_id = m.event_id where e.status = 'open' and not e.stray")
    by_tab: dict = {}
    for aid, title in cur.fetchall():
        tab, rid = _article_ref(aid)
        if tab in SOURCE_TRANSLATED:
            by_tab.setdefault(tab, {})[rid] = title
    stats = {"articles": sum(len(v) for v in by_tab.values()), "translated_at_source": 0, "new_rows": 0}
    scur = src_conn.cursor()
    for tab, titles in by_tab.items():
        idc, tc, bc = BODY_TABLES[tab]
        ids = sorted(titles)
        for i in range(0, len(ids), 400):
            chunk = ids[i:i + 400]
            scur.execute(f"select s.{idc}, s.{tc}, s.{bc}, t.translated_title, t.translated_content, t.detected_language from raw.{tab} s join raw.{SOURCE_TRANSLATED[tab]} t "
                         f"on t.source_id = s.{idc} where s.{idc} = any(%s) and t.translation_status = 'translated' and t.translation_required", (chunk,))
            rows = scur.fetchall()
            stats["translated_at_source"] += len(rows)
            triples = source_translation_triples(rows, titles)
            if triples and not dry_run:
                cur.execute("select count(*) from translations")
                before = cur.fetchone()[0]
                execute_values(cur, "insert into translations(h, lang, en, model) values %s on conflict (h) do nothing", [(hashlib.md5(s_.encode()).hexdigest(), l, en, f"raw.{SOURCE_TRANSLATED[tab]}") for s_, l, en in triples], page_size=200)
                cur.execute("select count(*) from translations")
                stats["new_rows"] += cur.fetchone()[0] - before
                evg_conn.commit()
    return stats


def _article_ref(article_id: str):
    tab, _, rid = (article_id or "").partition(":")
    tab = tab.replace("raw.", "")
    return (tab, int(rid)) if tab in BODY_TABLES and rid.isdigit() else (None, None)


def article_body(src_cur, article_id: str) -> str | None:
    """The full text of an article from its source table (read only), or None."""
    tab, rid = _article_ref(article_id)
    if tab is None:
        return None
    idc, _t, textc = BODY_TABLES[tab]
    src_cur.execute(f"select {textc} from raw.{tab} where {idc} = %s", (rid,))
    r = src_cur.fetchone()
    return r[0] if r and r[0] else None


def looks_foreign(body: str) -> bool:
    """A body worth translating: non-English as a whole AND not opening in English. A page that starts in English and turns to scraper garbage (ROT47-encoded HTML
    read as 'Portuguese') is a bad scrape, not a foreign article: translating it fails every time."""
    return detect(body) != "en" and detect(body[:400]) != "en"


def articles_pending(evg_conn, src_conn, limit: int = 40) -> list[tuple[str, str, str]]:
    """[(article_id, body, lang)] of non-English articles of the current events (open, not stray, not past) whose full body has no translation yet."""
    cur = evg_conn.cursor()
    cur.execute("select distinct i.article_id, i.text from items i join event_members m using (item_uid) join events e on e.event_id = m.event_id "
                "where e.status = 'open' and not e.stray and not e.past")
    ids = sorted({a for a, t in cur.fetchall() if detect(t) != "en"})
    scur = src_conn.cursor()
    out = []
    for aid in ids:
        body = article_body(scur, aid)
        if not body or len(body.strip()) < 3 or not looks_foreign(body):
            continue
        cur.execute("select 1 from translations where h = md5(%s)", (body,))
        if cur.fetchone():
            continue
        out.append((aid, body, detect(body)))
        if len(out) >= limit:
            break
    return out


def translate_articles(evg_conn, src_conn, limit: int = 12, dry_run: bool = False) -> dict:
    """Translate the full bodies of non-English articles of the current events, `limit` articles per call. Skips (and says why) while Gemma is down or under pressure."""
    todo = articles_pending(evg_conn, src_conn, limit)
    stats = {"articles_pending": len(todo), "by_lang": dict(Counter(l for _, _, l in todo)), "chars": sum(len(b) for _, b, _ in todo)}
    if dry_run or not todo:
        return stats
    sys.path.insert(0, str(TME))
    from stages import gemma_ok
    ok, why = gemma_ok()
    if not ok:
        stats["skipped"] = why
        return stats
    t = time.time()
    chunks = [(c, lang) for _, body, lang in todo for c in split_chunks(body)]
    uniq = list(dict.fromkeys(chunks))
    done = {src: en for src, _l, en in asyncio.run(_run(list(_batches(uniq))))}
    cur = evg_conn.cursor()
    n_ok = 0
    for aid, body, lang in todo:
        parts = split_chunks(body)
        if all(p in done for p in parts):                              # an article is stored only when every chunk came back
            cur.execute("insert into translations(h, lang, en, model) values (md5(%s), %s, %s, %s) on conflict (h) do nothing", (body, lang, "\n\n".join(done[p] for p in parts), MODEL))
            n_ok += 1
    evg_conn.commit()
    stats.update(translated=n_ok, failed=len(todo) - n_ok, chunks=len(uniq), secs=round(time.time() - t, 1))
    return stats
