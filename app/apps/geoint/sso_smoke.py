"""End-to-end check of the Satellite sign-in, the way a browser does it (run on the V.2 host; prints no token or code).

  1 GeoInt /fortress/access/sso/start            -> 302 to our Fortress /sso/authorize (state + PKCE challenge)
  2 Fortress POST /api/auth/sso/code (signed in)  -> redirect_to GeoInt callback with a one-time code
  3 GeoInt callback (cookie from step 1)          -> GeoInt redeems the code with Fortress server-to-server, sets its session
  4 GeoInt /fortress/access/session                -> who GeoInt now thinks is signed in
The Fortress sign-in for step 2 is a short-lived test session for one account, made inside the backend container and
logged out at the end. usage: python3 sso_smoke.py <fortress username>
"""
import http.cookiejar
import json
import subprocess
import sys
import urllib.error
import urllib.parse
import urllib.request

GEOINT, FORTRESS, USER = "http://192.168.200.15:8396", "http://192.168.200.15:8301", sys.argv[1]
MINT = r"""
import sys, datetime
from auth.user_store import user_store
from auth.security import create_access_token, decode_access_token
from auth import session_store
u = [x for x in user_store.list_users() if x["username"].lower() == sys.argv[1].lower()][0]
tok, ttl = create_access_token(user_id=u["id"], username=u["username"], role=u["role"])
session_store.record_login(user_id=u["id"], jti=decode_access_token(tok)["jti"], ip_address="127.0.0.1", user_agent="v2-geoint-sso-smoke",
                           expires_at=datetime.datetime.now(datetime.timezone.utc) + datetime.timedelta(minutes=10))
print(tok)
"""
LOGOUT = "import sys; from auth.security import decode_access_token; from auth import session_store; session_store.record_logout(decode_access_token(sys.stdin.read().strip())['jti'])"


def backend(code, *args, stdin=None):
    return subprocess.run(["docker", "exec", "-i", "-w", "/app", "fc-shadow-backend-1", "python", "-c", code, *args],
                          input=stdin, capture_output=True, text=True, check=True).stdout.strip()


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *a, **k):
        return None


jar = http.cookiejar.CookieJar()
op = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(jar), NoRedirect)


def get(url):
    try:
        r = op.open(url, timeout=20)
        return r.status, r.headers, r.read()
    except urllib.error.HTTPError as e:
        return e.code, e.headers, e.read()


tok = backend(MINT, USER)
try:
    st, h, _ = get(f"{GEOINT}/fortress/access/sso/start?snsf={urllib.parse.quote(FORTRESS)}")
    loc = h.get("Location", "")
    print("1 sso/start:", st, "->", loc.split("?")[0])
    q = dict(urllib.parse.parse_qsl(urllib.parse.urlsplit(loc).query))
    body = json.dumps({k: q[k] for k in ("client_id", "redirect_uri", "state", "code_challenge")}).encode()
    req = urllib.request.Request(f"{FORTRESS}/api/auth/sso/code", data=body, method="POST",
                                 headers={"Content-Type": "application/json", "Authorization": f"Bearer {tok}"})
    try:
        r = urllib.request.urlopen(req, timeout=20)
        to = json.loads(r.read())["redirect_to"]
        print("2 Fortress code:", r.status, "->", to.split("?")[0])
    except urllib.error.HTTPError as e:
        sys.exit(f"2 Fortress code: {e.code} {e.read()[:300]!r}")
    st, h, b = get(to)
    print("3 GeoInt callback:", st, "->", h.get("Location", ""), "| session cookie:", any("sess" in c.name.lower() for c in jar))
    st, h, b = get(f"{GEOINT}/fortress/access/session")
    try:
        s = json.loads(b)
        flat = {k: v for k, v in (s.get("user") or s).items() if not isinstance(v, (dict, list)) or k in ("roles",)} if isinstance(s, dict) else s
        print("4 GeoInt session:", st, {k: flat[k] for k in list(flat)[:12] if "token" not in k.lower() and "csrf" not in k.lower()})
    except ValueError:
        print("4 GeoInt session:", st, b[:200])
    for path in sys.argv[2:]:
        st, h, b = get(f"{GEOINT}{path}")
        try:
            d = json.loads(b)
            n = len(d) if isinstance(d, list) else {k: (len(v) if isinstance(v, list) else v) for k, v in list(d.items())[:6]}
        except ValueError:
            n = b[:120]
        print("5", path, st, n)
    # 6: one real picture from the NAS, through GeoInt (first place that has pictures)
    st, h, b = get(f"{GEOINT}/fortress/locations")
    locs = json.loads(b) if st == 200 else []
    locs = locs if isinstance(locs, list) else locs.get("locations", [])
    for loc in locs[:40]:
        lid = loc.get("location_id") or loc.get("id")
        st, h, b = get(f"{GEOINT}/mosaics/dates?location_id={lid}")
        ms = json.loads(b).get("mosaics", []) if st == 200 else []
        if ms:
            m = ms[0]
            st, h, b = get(f"{GEOINT}/mosaics/image/{m['mosaic_id']}")
            print("6 picture:", loc.get("name"), m.get("acquisition_date"), "->", st, h.get("Content-Type"), f"{len(b)/1e6:.1f} MB",
                  f"({len(ms)} dates for this place)", "" if st == 200 else b[:300])
            break
    else:
        print("6 picture: no place with pictures among the first 40")
finally:
    backend(LOGOUT, stdin=tok)
    print("test session logged out")
