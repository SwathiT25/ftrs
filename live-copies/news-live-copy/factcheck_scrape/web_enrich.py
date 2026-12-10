"""LLM enrichment of fact-check *article* rows (Gemma, internal endpoint) -> fact_checks.

Only rows whose claim / verdict is a guess are processed; rows with a publisher ClaimReview verdict are left alone:
  mode 'full'    verdict from a keyword heuristic (Alt News, Factly, DFRAC, FactCheck.org, PolitiFact ...): claim, verdict, is_fact_check, claimant
  mode 'claim'   ClaimReview verdict but the 'claim' is only the headline: claim only
  mode 'verdict' ClaimReview rating the keyword rules could not classify (Full Fact prose ratings): verdict only
Done rows are marked claim_basis / verdict_basis = 'llm:<model>' and never selected again.

usage: web_enrich.py [--limit N] [--workers 6] [--sample N]    (--sample: print N results, write nothing)"""
import argparse
import concurrent.futures as cf
import json
import os
import re
import sys
import time
import urllib.request
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import db

URL = os.environ.get("FC_LLM_URL", "http://10.10.180.241:30004/v1/chat/completions")   # app-side service: http://links:30004/...
MODEL = "gemma-4-26b-a4b-it"
BATCH = 120

SYSTEM = """You read one article published by a fact-checking organisation and extract structured data. Reply with ONE JSON object and nothing else.

Fields:
- "is_fact_check": true if the article checks a specific claim, rumour, image, video, message or statement and reaches a conclusion about it. false for explainers, opinion pieces, newsletters, how-tos, general news, roundups and announcements.
- "claim": the specific claim being checked, as one clear self-contained sentence in the article's own language, taken from the text. It must NOT be a headline label. "" if there is no specific claim.
- "verdict_raw": the shortest exact phrase copied from the article that states the conclusion (e.g. "This claim is false", "Misleading"); "" if none.
- "verdict": one of
    "FAKE" (false, fabricated, fake, AI-generated or doctored, scam, hoax),
    "MISLEADING" (misleading, out of context, old or unrelated media shown as new, partly false, missing context, exaggerated),
    "LEGIT" (the claim is confirmed true / accurate),
    "UNVERIFIED" (could not be verified, unproven, no evidence either way),
    "NO_VERDICT" (the article reaches no conclusion on a claim).
  Base this only on the article text, never on outside knowledge. If the article states the fact-checker's own rating, follow it.
- "claimant": who made or spread the claim if the article names them (person, page, outlet), else "".
- "title_en" and "claim_en": faithful English translations of the article title and of the claim when the article is NOT written in English; "" when it is already English.

Never invent facts. If a field is not supported by the text, leave it empty."""

SELECT = f"""
SELECT id, title, org, verdict_raw, claim, body, claimant, lang,
       CASE WHEN COALESCE(verdict_basis,'') <> 'claimreview' THEN 'full'
            WHEN claim_basis = 'title' THEN 'claim'
            ELSE 'verdict' END AS mode
FROM fact_checks
WHERE platform = 'web' AND body IS NOT NULL AND length(body) > 80
  AND COALESCE(claim_basis,'') NOT LIKE 'llm:%%' AND COALESCE(verdict_basis,'') NOT LIKE 'llm:%%'
  AND NOT (id = ANY(%s))
  AND ( COALESCE(verdict_basis,'') <> 'claimreview'
        OR claim_basis = 'title'
        OR (verdict_std = 'UNVERIFIED' AND site <> 'snopes' AND verdict_raw IS NOT NULL)
        OR length(verdict_raw) > 35 )  -- a prose rating (Full Fact ...), not a label: the keyword rules cannot be trusted on it
ORDER BY published DESC NULLS LAST
LIMIT %s"""

# second pass: rows that need nothing else but are not in English and have no English title yet (cheap: title + claim only, no body)
SELECT_TR = """
SELECT id, title, org, verdict_raw, claim, NULL AS body, claimant, lang, 'translate' AS mode
FROM fact_checks
WHERE title IS NOT NULL AND lang IS NOT NULL AND lang <> 'en' AND title_en IS NULL
  AND NOT (id = ANY(%s))
ORDER BY published DESC NULLS LAST
LIMIT %s"""

TR_SYSTEM = """Translate the given fact-check headline and claim into clear, faithful English. Reply with ONE JSON object: {"title_en": "...", "claim_en": "..."}.
"claim_en" is "" if no claim is given. Never add information; keep names, numbers and dates exactly."""


def excerpt(body, head=2600, tail=900):
    return body if len(body) <= head + tail + 200 else body[:head] + "\n[...]\n" + body[-tail:]


def call(row, retries=3):
    if row["mode"] == "translate":
        system, max_tokens = TR_SYSTEM, 400
        user = "TITLE: %s\nCLAIM: %s" % (row["title"] or "", row["claim"] or "")
    else:
        system, max_tokens = SYSTEM, 600
        user = "PUBLISHER: %s\nTITLE: %s\n" % (row["org"] or "", row["title"] or "")
        if row["mode"] == "verdict" and row["verdict_raw"]:
            user += "PUBLISHER'S RATING TEXT: %s\n" % row["verdict_raw"]
        user += "TEXT:\n" + excerpt(row["body"])
    body = {"model": MODEL, "temperature": 0, "max_tokens": max_tokens,
            "messages": [{"role": "system", "content": system}, {"role": "user", "content": user}],
            "response_format": {"type": "json_object"}, "chat_template_kwargs": {"enable_thinking": False}}
    err = None
    for a in range(retries):
        try:
            req = urllib.request.Request(URL, json.dumps(body).encode(), {"Content-Type": "application/json"})
            with urllib.request.urlopen(req, timeout=90) as r:
                out = json.load(r)["choices"][0]["message"]["content"]
            d = json.loads(re.search(r"\{.*\}", out, re.S).group(0))
            s = lambda k: str(d.get(k) or "").strip()  # noqa: E731
            return {"is_fact_check": bool(d.get("is_fact_check")), "claim": s("claim"), "verdict_raw": s("verdict_raw"),
                    "verdict": db.std_verdict(d.get("verdict")), "claimant": s("claimant"), "title_en": s("title_en"), "claim_en": s("claim_en")}
        except Exception as e:
            err = e
            time.sleep(2 * (a + 1))
    return {"error": f"{type(err).__name__}: {err}"}


def apply(cur, row, res):
    """UPDATE one row from an LLM result according to its mode. Translations are stored for non-English rows only."""
    foreign = bool(row.get("lang")) and row["lang"] != "en"
    tr = (res["title_en"] or None, res["claim_en"] or None) if foreign else (None, None)
    if row["mode"] == "full":
        claim = res["claim"] if res["is_fact_check"] and res["claim"] else None
        cur.execute("""UPDATE fact_checks SET is_fact_check=%s, claim=%s, claim_basis=%s, verdict_std=%s, verdict_raw=%s, verdict_basis=%s,
                       claimant=COALESCE(NULLIF(%s,''), claimant), title_en=COALESCE(%s, title_en), claim_en=COALESCE(%s, claim_en), updated_at=now() WHERE id=%s""",
                    (res["is_fact_check"], claim, db.LLM_TAG if claim else "none", res["verdict"] if res["is_fact_check"] else "NO_VERDICT",
                     res["verdict_raw"] or None, db.LLM_TAG, res["claimant"], tr[0], tr[1], row["id"]))
    elif row["mode"] == "claim":
        has = bool(res["claim"])
        cur.execute("""UPDATE fact_checks SET claim=COALESCE(NULLIF(%s,''), claim), claim_basis=%s,
                       claimant=COALESCE(NULLIF(%s,''), claimant), title_en=COALESCE(%s, title_en), claim_en=COALESCE(%s, claim_en), updated_at=now() WHERE id=%s""",
                    (res["claim"], db.LLM_TAG if has else "llm:headline", res["claimant"], tr[0], tr[1], row["id"]))
    elif row["mode"] == "verdict":
        cur.execute("UPDATE fact_checks SET verdict_std=%s, verdict_basis=%s, title_en=COALESCE(%s, title_en), claim_en=COALESCE(%s, claim_en), updated_at=now() WHERE id=%s",
                    (res["verdict"], db.LLM_TAG, tr[0], tr[1], row["id"]))
    else:  # translate
        cur.execute("UPDATE fact_checks SET title_en=%s, claim_en=%s, updated_at=now() WHERE id=%s", (res["title_en"] or row["title"], res["claim_en"] or None, row["id"]))


def run(limit=0, workers=6, sample=0):
    done = failed = 0
    bad_ids = ["-"]
    t0 = time.time()
    while not limit or done + failed < limit:
        n = min(BATCH, limit - done - failed) if limit else BATCH
        n = min(n, sample) if sample else n
        conn = db.connect()
        with conn.cursor() as cur:
            cur.execute(SELECT, (bad_ids, n))
            cols = [d[0] for d in cur.description]
            rows = [dict(zip(cols, r)) for r in cur.fetchall()]
            if not rows:  # nothing left to classify: translate titles/claims of non-English rows
                cur.execute(SELECT_TR, (bad_ids, n))
                cols = [d[0] for d in cur.description]
                rows = [dict(zip(cols, r)) for r in cur.fetchall()]
        conn.close()  # the LLM calls below take minutes; the DB drops idle sessions
        if not rows:
            break
        with cf.ThreadPoolExecutor(workers) as ex:
            results = list(ex.map(call, rows))
        if sample:
            for r, res in zip(rows, results):
                print(json.dumps({"id": r["id"], "mode": r["mode"], "title": r["title"], "was_verdict": r["verdict_raw"], "was_claim": (r["claim"] or "")[:100], "llm": res}, ensure_ascii=False))
            return done
        conn = db.connect()
        with conn.cursor() as cur:
            for r, res in zip(rows, results):
                if "error" in res:
                    failed += 1
                    bad_ids.append(r["id"])
                else:
                    apply(cur, r, res)
                    done += 1
        conn.commit()
        conn.close()
        print(f"{time.strftime('%H:%M:%S')} enriched {done} (failed {failed}) {time.time() - t0:.0f}s", flush=True)
        if failed > 50 and failed > done:  # endpoint down: stop instead of hammering it
            print("too many failures, stopping", flush=True)
            break
    return done


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--limit", type=int, default=0)
    ap.add_argument("--workers", type=int, default=6)
    ap.add_argument("--sample", type=int, default=0)
    a = ap.parse_args()
    conn = db.connect()
    # FC_RUN_LOG=0 (app-side service): that account may only update the enrichment columns, so it writes no scrape_runs row
    rid = None if (a.sample or os.environ.get("FC_RUN_LOG", "1") != "1") else db.run_start(conn, "enrich")
    conn.close()
    n = run(a.limit, a.workers, a.sample)
    if rid:
        conn = db.connect()
        db.run_end(conn, rid, "ok", n)
    print("done", n)
