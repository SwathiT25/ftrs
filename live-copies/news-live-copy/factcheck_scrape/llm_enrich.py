"""LLM enrichment: extract the real claim / verdict from each post with the in-house Gemma endpoint.

Results are cached in enrich_cache.jsonl (id -> extraction) so re-runs only process new/changed posts.
Only post text (already public) is sent, to the internal endpoint. Mapping is applied in common.merge_all().

usage: llm_enrich.py [--sample N] [--workers 8]
"""
import argparse, concurrent.futures as cf, hashlib, json, os, re, sys, time, urllib.request
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import common

URL = os.environ.get("FC_LLM_URL", "http://10.10.180.241:30004/v1/chat/completions")   # app-side service: http://links:30004/...
MODEL = "gemma-4-26b-a4b-it"
CACHE = HERE / "enrich_cache.jsonl"
PROMPT_VER = "v1"

SYSTEM = """You read one social-media post published by a fact-checking / disinformation-research organisation and extract structured data. Reply with ONE JSON object and nothing else.

Fields:
- "is_fact_check": true if the post reports the checking of a specific claim, rumour, video, image or message (a verdict on something that circulated). false for promotions, tips/how-to, events, announcements, general news, hotline adverts, etc.
- "claim": the specific claim being checked, written as one clear, self-contained sentence in the post's own language, taken from the post text (e.g. "A video shows X doing Y."). It must NOT be a headline label such as "Fake news alert", "Beware", "Stay alert", "Fact check", "Deepfake alert". Use "" if the post states no specific claim.
- "verdict_raw": the shortest exact phrase copied from the post that states the verdict (e.g. "This claim is Misleading", "यह दावा फर्जी है"); "" if the post gives none.
- "verdict_norm": one of "FAKE" (false/fabricated/fake/AI-generated deepfake/scam), "MISLEADING" (misleading, out of context, old video presented as new, partly false), "TRUE" (claim confirmed true/genuine), "UNVERIFIED" (could not be verified), or "" if the post states no verdict. Base this only on the post text, never on outside knowledge.
- "claimant": who made or spread the claim if the post names them (person, account, outlet), else "".

Never invent facts that are not in the post. If a field is not supported by the text, leave it empty."""


def call(text, retries=3):
    body = {"model": MODEL, "temperature": 0, "max_tokens": 600,
            "messages": [{"role": "system", "content": SYSTEM},
                         {"role": "user", "content": "POST:\n" + text[:3500]}],
            "response_format": {"type": "json_object"},
            "chat_template_kwargs": {"enable_thinking": False}}
    last = None
    for a in range(retries):
        try:
            req = urllib.request.Request(URL, json.dumps(body).encode(), {"Content-Type": "application/json"})
            with urllib.request.urlopen(req, timeout=120) as r:
                out = json.load(r)["choices"][0]["message"]["content"]
            m = re.search(r"\{.*\}", out, re.S)
            d = json.loads(m.group(0))
            return {
                "is_fact_check": bool(d.get("is_fact_check")),
                "claim": str(d.get("claim") or "").strip(),
                "verdict_raw": str(d.get("verdict_raw") or "").strip(),
                "verdict_norm": str(d.get("verdict_norm") or "").strip().upper().replace(" ", "_"),
                "claimant": str(d.get("claimant") or "").strip(),
            }
        except Exception as e:
            last = e; time.sleep(2 * (a + 1))
    return {"error": f"{type(e).__name__}: {last}" if (e := last) else "unknown"}


def sig(r):
    return hashlib.md5((PROMPT_VER + (r.get("body") or "")).encode()).hexdigest()


def load_cache():
    c = {}
    if CACHE.exists():
        for ln in CACHE.open(encoding="utf-8"):
            if ln.strip():
                d = json.loads(ln); c[d["id"]] = d
    return c


def main():
    ap = argparse.ArgumentParser(); ap.add_argument("--sample", type=int); ap.add_argument("--workers", type=int, default=8)
    a = ap.parse_args()
    recs = []
    for p in sorted(common.RAW.glob("*.jsonl")):
        recs += [json.loads(l) for l in p.open(encoding="utf-8") if l.strip()]
    cache = load_cache()
    todo = [r for r in recs if not (r["id"] in cache and cache[r["id"]].get("sig") == sig(r) and "error" not in cache[r["id"]])]
    if a.sample:
        import random; random.seed(1); todo = random.sample(todo, min(a.sample, len(todo)))
    print(f"{len(recs)} records, {len(todo)} to enrich", flush=True)
    done = 0
    with cache_file(a) as f, cf.ThreadPoolExecutor(a.workers) as ex:
        futs = {ex.submit(call, r["body"]): r for r in todo if (r["body"] or "").strip()}
        for fu in cf.as_completed(futs):
            r = futs[fu]; res = fu.result()
            f.write(json.dumps({"id": r["id"], "sig": sig(r), **res}, ensure_ascii=False) + "\n"); f.flush()
            done += 1
            if done % 100 == 0:
                print(f"  {done}/{len(futs)}", flush=True)
    print("done", done)


def cache_file(a):
    # sample runs go to a scratch file so they don't pollute the real cache
    return open(HERE / ("enrich_sample.jsonl" if a.sample else "enrich_cache.jsonl"), "a", encoding="utf-8")


if __name__ == "__main__":
    main()
