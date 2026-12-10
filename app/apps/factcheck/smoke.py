"""Signed-in check of the Fake News & Propaganda engine through our Fortress, the way the page calls it (run on the V.2 host;
prints no token). A short test session for one account is made inside the backend container and logged out at the end.
usage: python3 smoke.py <fortress username> [base, default http://localhost:8301]
"""
import json
import subprocess
import sys
import time
import urllib.error
import urllib.request

USER = sys.argv[1]
BASE = (sys.argv[2] if len(sys.argv) > 2 else "http://localhost:8301") + "/api/factcheck"
MINT = r"""
import sys, datetime
from auth.user_store import user_store
from auth.security import create_access_token, decode_access_token
from auth import session_store
u = [x for x in user_store.list_users() if x["username"].lower() == sys.argv[1].lower()][0]
tok, ttl = create_access_token(user_id=u["id"], username=u["username"], role=u["role"])
session_store.record_login(user_id=u["id"], jti=decode_access_token(tok)["jti"], ip_address="127.0.0.1", user_agent="v2-factcheck-smoke",
                           expires_at=datetime.datetime.now(datetime.timezone.utc) + datetime.timedelta(minutes=10))
print(tok)
"""
LOGOUT = "import sys; from auth.security import decode_access_token; from auth import session_store; session_store.record_logout(decode_access_token(sys.stdin.read().strip())['jti'])"


def backend(code, *args, stdin=None):
    return subprocess.run(["docker", "exec", "-i", "-w", "/app", "fc-shadow-backend-1", "python", "-c", code, *args],
                          input=stdin, capture_output=True, text=True, check=True).stdout.strip()


def call(tok, path, body=None, timeout=120):
    req = urllib.request.Request(BASE + path, data=None if body is None else json.dumps(body).encode(),
                                 method="GET" if body is None else "POST",
                                 headers={"Authorization": f"Bearer {tok}", "Content-Type": "application/json"})
    t = time.time()
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return r.status, json.loads(r.read() or b"null"), time.time() - t
    except urllib.error.HTTPError as e:
        return e.code, e.read()[:200].decode(errors="replace"), time.time() - t


def shape(d):
    if isinstance(d, list):
        return f"list[{len(d)}]"
    if isinstance(d, dict):
        return {k: (f"list[{len(v)}]" if isinstance(v, list) else v if isinstance(v, (int, float, bool)) or v is None else
                    (v[:40] if isinstance(v, str) else type(v).__name__)) for k, v in list(d.items())[:7]}
    return d


tok = backend(MINT, USER)
fails = 0
try:
    for path, body in [("/auth/me", None), ("/overview", None), ("/factchecks?limit=3", None), ("/factchecks/facets", None),
                       ("/feed?hours=168&limit=3", None), ("/news?hours=168&limit=3", None), ("/features", None), ("/review/stats", None),
                       ("/check", {"text": "Pakistan army claims India shot down its own fighter jet near the border"})]:
        st, d, dt = call(tok, path, body)
        fails += st != 200
        print(f"{'OK ' if st == 200 else 'BAD'} {st} {path:28s} {dt:5.1f}s {shape(d)}")
finally:
    backend(LOGOUT, stdin=tok)
    print("test session logged out")
sys.exit(1 if fails else 0)
