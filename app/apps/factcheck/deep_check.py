"""Deep check of the Fake News & Propaganda engine through our Fortress (run on the V.2 host; prints no token, no secret).
Every feature the page uses, including the model-backed ones (embedder, re-ranker, propaganda encoder, LLM). Writes no label.
usage: python3 deep_check.py <fortress username> [base, default http://localhost:8301]
"""
import json
import subprocess
import sys
import time
import urllib.error
import urllib.parse
import urllib.request

USER = sys.argv[1]
BASE = (sys.argv[2] if len(sys.argv) > 2 else "http://localhost:8301") + "/api/factcheck"
MINT = open(__file__.replace("deep_check.py", "smoke.py")).read().split('MINT = r"""')[1].split('"""')[0]
LOGOUT = "import sys; from auth.security import decode_access_token; from auth import session_store; session_store.record_logout(decode_access_token(sys.stdin.read().strip())['jti'])"
results = []


def backend(code, *args, stdin=None):
    return subprocess.run(["docker", "exec", "-i", "-w", "/app", "fc-shadow-backend-1", "python", "-c", code, *args],
                          input=stdin, capture_output=True, text=True, check=True).stdout.strip()


def call(path, body=None, timeout=240):
    req = urllib.request.Request(BASE + path, data=None if body is None else json.dumps(body).encode(),
                                 method="GET" if body is None else "POST",
                                 headers={"Authorization": f"Bearer {TOK}", "Content-Type": "application/json"})
    t = time.time()
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return r.status, json.loads(r.read() or b"null"), time.time() - t
    except urllib.error.HTTPError as e:
        return e.code, e.read()[:300].decode(errors="replace"), time.time() - t
    except Exception as e:  # timeout etc.
        return 0, str(e), time.time() - t


def check(name, path, body=None, test=lambda d: True, note=lambda d: ""):
    st, d, dt = call(path, body)
    ok = st == 200 and bool(test(d))
    try:
        n = note(d) if st == 200 else str(d)[:160]
    except Exception as e:
        n = f"(note failed: {e})"
    results.append(ok)
    print(f"{'OK  ' if ok else 'FAIL'} {name:34s} {st:3d} {dt:6.1f}s  {n}")
    return d if st == 200 else None


def keys(d, n=8):
    return list(d)[:n] if isinstance(d, dict) else type(d).__name__


TOK = backend(MINT, USER)
try:
    ov = check("overview (sync, meaning search)", "/overview", note=lambda d: json.dumps({k: d[k] for k in ("sync", "meaningSearch") if k in d})[:300])
    fc = check("fact-checks: browse", "/factchecks?size=5", test=lambda d: d["total"] > 0, note=lambda d: f"total {d['total']}")
    item = (fc or {}).get("items", [{}])[0]
    title = item.get("claim") or item.get("title") or item.get("text") or ""
    check("fact-checks: one item", "/factchecks/" + urllib.parse.quote(str(item.get("id", ""))), note=lambda d: keys(d))
    check("fact-checks: keyword search", "/factchecks?q=" + urllib.parse.quote("pakistan army"), test=lambda d: d["total"] > 0,
          note=lambda d: f"mode {d.get('mode')} total {d['total']}")
    check("fact-checks: facets", "/factchecks/facets", note=lambda d: {k: len(v) for k, v in d.items()})
    check("social feed: recent", "/feed?hours=24", test=lambda d: d["total"] > 0, note=lambda d: f"total {d['total']} (24 h)")
    feed = check("social feed: search", "/feed?hours=168&q=" + urllib.parse.quote("india"), test=lambda d: "items" in d,
                 note=lambda d: f"mode {d.get('mode')} total {d.get('total')}")
    check("social feed: summary", "/feed/summary?hours=24", note=lambda d: str(d)[:160])
    post = ((feed or {}).get("items") or [{}])[0]
    if post.get("id"):
        check("social feed: one post", "/feed/" + urllib.parse.quote(str(post["id"])), note=lambda d: keys(d))
    check("news: recent", "/news?hours=48", test=lambda d: d["total"] > 0, note=lambda d: f"total {d['total']} (48 h)")
    check("news: outlets", "/news/outlets?hours=48", note=lambda d: f"{len(d) if isinstance(d, list) else keys(d)}")
    # a published fact-check, checked as a claim: must find itself (embedder + BM25 + re-ranker)
    c = check("check: known claim finds its fact-check", "/check", {"text": title[:400] or "x" * 20},
              test=lambda d: (d.get("factchecks") or {}).get("items") or (d.get("factchecks") or {}).get("matches"),
              note=lambda d: f"claim '{title[:50]}...' -> factchecks {keys(d.get('factchecks'))} news {keys(d.get('news'))}")
    check("check: unrelated text", "/check", {"text": "The local football club opened a new training ground for children this weekend."},
          note=lambda d: f"anchored={d.get('anchored')}")
    for k in ("propaganda", "techniques", "prop", "propagandaScore"):
        if c and k in c:
            print(f"     propaganda field '{k}': {str(c[k])[:150]}")
    check("check/brief (LLM)", "/check/brief", {"question": "Did India shoot down a Pakistani jet?",
          "text": "Reports said Pakistan's army claimed an Indian jet was shot down near the border; India denied it."},
          test=lambda d: d.get("summary") or d.get("brief") or d.get("text"),
          note=lambda d: f"by {d.get('by') or d.get('model')} | {str(d.get('summary') or d.get('brief') or '')[:120]}")
    cc = check("chat-check: split claims (LLM)", "/chat-check/claims",
               {"question": "What happened at the border?", "text": "Pakistan claimed it downed an Indian drone. India said no aircraft was lost. "
                "Officials met in Islamabad on Monday. " + str(time.time())},
               test=lambda d: d.get("claims") is not None, note=lambda d: f"{len(d['claims'])} claims by {d.get('by')}")
    if cc and cc.get("claims"):
        for i in range(len(cc["claims"])):
            check(f"chat-check: claim {i}", "/chat-check/claim", {"key": cc["key"], "index": i, "sourceDates": {}},
                  note=lambda d: str({k: d[k] for k in list(d)[:4]})[:150])
        check("chat-check: summary (LLM)", "/chat-check/summary", {"key": cc["key"]}, test=lambda d: d.get("summary") is not None,
              note=lambda d: str(d.get("summary"))[:140])
    if post.get("text") or post.get("id"):
        check("insights (spread, entities)", "/insights", {"text": post.get("text") or "india pakistan border", "postedAt": post.get("postedAt"),
              "selfId": post.get("id")}, note=lambda d: str({k: (v if not isinstance(v, (list, dict)) else f"{type(v).__name__}[{len(v)}]") for k, v in d.items()})[:200])
    check("patterns (7 days)", "/patterns?days=7", note=lambda d: str(keys(d)) + " " + str({k: len(v) for k, v in d.items() if isinstance(v, list)})[:120])
    check("review: taxonomy", "/review/taxonomy", note=lambda d: keys(d))
    check("review: open item (no save)", "/review/open", {"ref": f"pasted:deepcheck", "text": "Pakistan claimed it downed an Indian drone."}, note=lambda d: keys(d))
    check("review: suggestions (model)", "/review/suggestions", {"ref": "pasted:deepcheck", "text": "Pakistan claimed it downed an Indian drone."},
          note=lambda d: str(d)[:160])
    check("review: queue", "/review/queue", note=lambda d: keys(d))
    check("admin: reviewers", "/admin/reviewers", note=lambda d: f"{len(d) if isinstance(d, list) else keys(d)}")
finally:
    backend(LOGOUT, stdin=TOK)
    print(f"\n{sum(results)}/{len(results)} OK; test session logged out")
sys.exit(0 if all(results) else 1)
