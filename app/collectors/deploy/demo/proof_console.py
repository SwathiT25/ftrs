"""Live proof console for the demo: "crawlers use the internet (only via the gateway); the app does not, it reads the DB".

A local page (http://127.0.0.1:8899) with a live diagram, live counters and buttons that run the REAL checks
(docker exec into the containers). It runs a fixed list of commands only; nothing from the page is executed as input.
Container names default to the laptop's (fc-shadow-*). App login for the app-side count: PROOF_APP_USER / PROOF_APP_PASS.
Single machine (both stacks on one host, like the laptop demo). On two servers use deploy/server/internet_proof.sh on each host.
usage: python collectors/deploy/demo/proof_console.py      (then open http://127.0.0.1:8899)
"""
import json, os, re, subprocess, threading, time, urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

PORT = int(os.environ.get("PROOF_PORT", "8899"))
LAND, NEWS, ADSB = "fc-shadow-landing-pg-1", "fc-shadow-news-1", "fc-shadow-adsb-1"
BACK, FRONT, LINKS = "fc-shadow-backend-1", "fc-shadow-frontend-1", "fc-shadow-links-1"
APP = os.environ.get("PROOF_APP_URL", "http://localhost:8301")
APP_USER = os.environ.get("PROOF_APP_USER", "<redacted>")
APP_PASS = os.environ.get("PROOF_APP_PASS", "<redacted>")
ENV = dict(os.environ, MSYS_NO_PATHCONV="1")


def sh(args, timeout=30):
    try:
        p = subprocess.run(args, capture_output=True, text=True, timeout=timeout, env=ENV)
        return p.returncode, (p.stdout or "") + (p.stderr or "")
    except subprocess.TimeoutExpired:
        return 124, "timeout"


def psql(db, q):
    rc, out = sh(["docker", "exec", LAND, "psql", "-U", "landing", "-d", db, "-Atc", q], 20)
    return out.strip() if rc == 0 else None


def curl_code(container, *args, fmt="%{http_code}"):
    rc, out = sh(["docker", "exec", container, "curl", "-s", "--max-time", "15", "-o", "/dev/null", "-w", fmt, *args], 25)
    return out.strip()[-3:] if out else "000"


def py_reach(container, url):
    rc, _ = sh(["docker", "exec", container, "python", "-c",
                f"import urllib.request; urllib.request.urlopen('{url}', timeout=6)"], 15)
    return rc == 0


# id: (side, container, label, expected, function returning (reached: bool, note))
def t_direct(c):
    return lambda: (curl_code(c, "https://www.google.com") != "000", "no route around the gateway")


def t_gw_allowed(c, proxy, url, job):
    return lambda: (curl_code(c, "-x", proxy, url, fmt="%{http_connect}") == "200", job)


def t_gw_denied():
    def f():
        rc, out = sh(["docker", "exec", ADSB, "curl", "-sv", "--max-time", "15", "-o", "/dev/null", "-x",
                      "http://egress:3128", "https://www.google.com"], 25)
        m = re.search(r"[Xx]-[Ff]ortress-[Dd]eny: (\S+)", out)
        return (m is None, f"refused by the gateway: {m.group(1)}" if m else "not refused")
    return f


def t_app(url):
    return lambda: (py_reach(BACK, url), "the app's code knows this site; it cannot reach it")


def t_front():
    def f():
        rc, _ = sh(["docker", "exec", FRONT, "sh", "-c", "wget -q -T 6 -O /dev/null https://www.google.com"], 15)
        return (rc == 0, "serves pages only")
    return f


def t_db():
    def f():
        rc, _ = sh(["docker", "exec", BACK, "python", "-c",
                    "import socket; socket.create_connection(('links', 5432), 5)"], 15)
        return (rc == 0, "the only thing the app reads")
    return f


TESTS = [
    ("c1", "crawler", NEWS, "News crawler → google.com directly", "blocked", t_direct(NEWS), "cDirect"),
    ("c2", "crawler", ADSB, "ADS-B crawler → google.com directly", "blocked", t_direct(ADSB), "cDirect"),
    ("c3", "crawler", ADSB, "ADS-B crawler → gateway → opensky-network.org", "reach",
     t_gw_allowed(ADSB, "http://egress:3128", "https://opensky-network.org/", "allow-listed: its job"), "cGw"),
    ("c4", "crawler", NEWS, "News crawler → gateway → data.gdeltproject.org", "reach",
     t_gw_allowed(NEWS, "http://egress:3131", "https://data.gdeltproject.org/gdeltv2/lastupdate.txt", "allow-listed: its job"), "cGw"),
    ("c5", "crawler", ADSB, "ADS-B crawler → gateway → google.com", "blocked", t_gw_denied(), "cGw"),
    ("a1", "app", BACK, "App → google.com", "blocked", t_app("https://www.google.com"), "aNet"),
    ("a2", "app", BACK, "App → api.planespotters.net (photos)", "blocked", t_app("https://api.planespotters.net"), "aNet"),
    ("a3", "app", BACK, "App → fr24api.flightradar24.com", "blocked", t_app("https://fr24api.flightradar24.com"), "aNet"),
    ("a4", "app", BACK, "App → opensky-network.org", "blocked", t_app("https://opensky-network.org"), "aNet"),
    ("a5", "app", FRONT, "App frontend → google.com", "blocked", t_front(), "aNet"),
    ("a6", "app", BACK, "App → its database (through the relay)", "reach", t_db(), "aDb"),
]


def app_count():
    try:
        req = urllib.request.Request(APP + "/api/auth/login", data=json.dumps({"username": APP_USER, "password": APP_PASS}).encode(),
                                     headers={"Content-Type": "application/json"})
        tok = json.loads(urllib.request.urlopen(req, timeout=15).read())["access_token"]
        r = urllib.request.Request(APP + "/api/adsb/api/flights", headers={"Authorization": "Bearer " + tok})
        f = json.loads(urllib.request.urlopen(r, timeout=30).read())
        return len(f) if isinstance(f, list) else len(f.get("flights", []))
    except Exception:
        return None


def counts():
    h = psql("landing_flight", "select count(*)||'|'||coalesce(to_char(max(_collected_at) at time zone 'Asia/Kolkata','HH24:MI:SS'),'-')||'|'||coalesce(string_agg(distinct _feed, ','),'-') from flight_tracking_adsb.tactical_flight_history")
    live = psql("landing_flight", "select count(*) from flight_tracking_adsb.tactical_flights")
    rows, newest, feeds = (h.split("|") + ["", "", ""])[:3] if h else (None, None, None)
    return {"rows": int(rows) if rows and rows.isdigit() else None, "newest": newest, "feeds": feeds,
            "db_live": int(live) if live and live.isdigit() else None, "app_live": app_count(),
            "link_up": db_route_up(), "t": time.strftime("%H:%M:%S")}


def relay():
    rc, out = sh(["docker", "exec", LINKS, "cat", "/etc/nginx/nginx.conf"], 10)
    pairs = re.findall(r"listen (\d+); proxy_pass ([^;]+);", out)
    return [{"port": p, "to": ("frontend:80 (users → the UI)" if t == "$ui" else t)} for p, t in pairs]


LOCK = threading.Lock()


DBNET = os.environ.get("PROOF_DB_NET", "fc-shadow_lan")   # the route from the relay to the database (laptop: a docker network)


def db_route_up():
    rc, out = sh(["docker", "inspect", "-f", "{{json .NetworkSettings.Networks}}", LAND], 10)
    return DBNET in out


def link(action):
    """Cut / restore ONLY the app's route to the database. The relay keeps serving the UI, so the app stays open on
    screen and shows that it has no data. (On two servers the same cut is the firewall rule app host -> crawler :5432.)"""
    with LOCK:
        if action == "stop":
            sh(["docker", "network", "disconnect", "-f", DBNET, LAND], 40)
        else:
            sh(["docker", "network", "connect", DBNET, LAND], 40)
            sh(["docker", "restart", BACK], 60)          # drop the connections that broke while the route was cut
            for _ in range(40):
                rc, out = sh(["docker", "logs", "--since", "90s", BACK], 10)
                if "Application startup complete" in out:
                    break
                time.sleep(2)
    return {"ok": True}


class H(BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def send(self, obj, code=200, ctype="application/json"):
        body = obj if isinstance(obj, bytes) else json.dumps(obj).encode()
        self.send_response(code); self.send_header("Content-Type", ctype); self.send_header("Cache-Control", "no-store")
        self.end_headers(); self.wfile.write(body)

    def do_GET(self):
        if self.path in ("/", "/index.html"):
            return self.send(PAGE.encode(), ctype="text/html; charset=utf-8")
        if self.path == "/api/counts":
            return self.send(counts())
        if self.path == "/api/relay":
            return self.send(relay())
        if self.path == "/api/tests":
            return self.send([{"id": t[0], "side": t[1], "container": t[2], "label": t[3], "expected": t[4], "edge": t[6]} for t in TESTS])
        if self.path.startswith("/api/test/"):
            tid = self.path.rsplit("/", 1)[-1]
            t = next((x for x in TESTS if x[0] == tid), None)
            if not t:
                return self.send({"error": "unknown"}, 404)
            reached, note = t[5]()
            got = "reach" if reached else "blocked"
            return self.send({"id": tid, "result": got, "pass": got == t[4], "note": note})
        self.send({"error": "not found"}, 404)

    def do_POST(self):
        if self.path in ("/api/link/stop", "/api/link/start"):
            return self.send(link(self.path.rsplit("/", 1)[-1]))
        self.send({"error": "not found"}, 404)


PAGE = r"""<!DOCTYPE html><html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">
<title>Fortress live proof</title><style>
:root{--bg:#070b16;--s:#0e1528;--s2:#121b33;--l:#1f2a47;--i:#e8ecf5;--i2:#9aa6c2;--i3:#64708e;--g:#3ddc97;--gb:rgba(61,220,151,.12);--r:#ff6b6b;--rb:rgba(255,107,107,.12);--b:#4f8dff;--a:#f5b94a}
*{box-sizing:border-box}body{margin:0;background:radial-gradient(1200px 600px at 20% -10%,#14204a 0,transparent 60%),var(--bg);color:var(--i);font:15px/1.5 system-ui,-apple-system,"Segoe UI",Roboto,sans-serif}
.w{max-width:1320px;margin:auto;padding:22px 26px 40px}
.top{display:flex;justify-content:space-between;align-items:center;gap:16px;flex-wrap:wrap}
h1{margin:0;font-size:24px;letter-spacing:.02em}.sub{color:var(--i2);margin:2px 0 0}
.btns{display:flex;gap:8px;flex-wrap:wrap}
button,.btn{border:1px solid var(--l);background:var(--s2);color:var(--i);border-radius:10px;padding:9px 14px;font:inherit;font-weight:600;cursor:pointer;text-decoration:none;display:inline-flex;gap:8px;align-items:center}
button:hover,.btn:hover{border-color:var(--b)}button.pri{background:var(--b);border-color:var(--b);color:#fff}button.dan{border-color:var(--r);color:var(--r)}button.ok{border-color:var(--g);color:var(--g)}
button:disabled{opacity:.5;cursor:wait}
.grid{display:grid;grid-template-columns:minmax(0,1.55fr) minmax(0,1fr);gap:16px;margin-top:16px}@media(max-width:1000px){.grid{grid-template-columns:1fr}}
.card{background:linear-gradient(180deg,var(--s2),var(--s));border:1px solid var(--l);border-radius:16px;padding:16px}
.k{font-size:11.5px;letter-spacing:.08em;text-transform:uppercase;color:var(--i3);font-weight:700}
.stats{display:grid;grid-template-columns:repeat(3,1fr);gap:12px;margin-top:16px}@media(max-width:800px){.stats{grid-template-columns:1fr}}
.stat .n{font-size:38px;font-weight:800;font-variant-numeric:tabular-nums;line-height:1.1;margin-top:4px}.stat .d{color:var(--i2);font-size:13px}
.up{color:var(--g)}.down{color:var(--r)}
.match{display:inline-block;margin-top:6px;font-size:12.5px;font-weight:700;border-radius:999px;padding:2px 10px}
svg{width:100%;height:auto;display:block}svg text{font-family:inherit}
.flow{stroke-dasharray:7 7;animation:fl 1s linear infinite}@keyframes fl{to{stroke-dashoffset:-14}}
.pulse{animation:pu 1.6s ease-in-out infinite}@keyframes pu{50%{opacity:.35}}
table{width:100%;border-collapse:collapse;font-size:13.5px}td{padding:8px 6px;border-bottom:1px solid var(--l);vertical-align:middle}
.side{font-size:11px;font-weight:800;letter-spacing:.06em;text-transform:uppercase;border-radius:6px;padding:2px 7px}
.side.crawler{color:var(--b);background:rgba(79,141,255,.12)}.side.app{color:var(--a);background:rgba(245,185,74,.12)}
.res{font-weight:800;white-space:nowrap}.res.reach{color:var(--g)}.res.blocked{color:var(--r)}
.spin{width:14px;height:14px;border:2px solid var(--l);border-top-color:var(--b);border-radius:50%;display:inline-block;animation:sp .8s linear infinite;vertical-align:-2px}@keyframes sp{to{transform:rotate(360deg)}}
.note{color:var(--i3);font-size:12px}
.score{font-size:22px;font-weight:800}.pill{border-radius:999px;padding:2px 10px;font-size:12px;font-weight:800}
pre{background:#0a1022;border:1px solid var(--l);border-radius:10px;padding:10px 12px;margin:8px 0 0;font-size:13px;white-space:pre-wrap}
.banner{margin-top:14px;padding:12px 16px;border-radius:12px;font-weight:700;display:none}
@media (prefers-reduced-motion: reduce){.flow,.pulse,.spin{animation:none}}
</style></head><body><div class="w">
<div class="top"><div><h1>FORTRESS · live separation proof</h1><p class="sub">Everything below is measured live from the running containers. <span id="clock" class="note"></span></p></div>
<div class="btns"><button class="pri" id="runBtn">▶ Run internet test</button><button class="dan" id="cutBtn">✂ Cut the app's database link</button><a class="btn" href="http://localhost:8301" target="_blank" rel="noopener">↗ Open the app</a></div></div>

<div class="stats">
 <div class="card stat"><div class="k">Crawler writing the database</div><div class="n up" id="rows">…</div><div class="d">ADS-B rows · newest <b id="newest">…</b> IST · by <span id="feeds">…</span> <span id="delta" class="pill"></span></div></div>
 <div class="card stat"><div class="k">Live aircraft in the database</div><div class="n" id="dbLive">…</div><div class="d">what the crawler stored</div></div>
 <div class="card stat"><div class="k">Live aircraft the app shows</div><div class="n" id="appLive">…</div><div class="d">read through its only link</div><span id="match" class="match"></span></div>
</div>
<div class="banner" id="banner"></div>

<div class="grid">
 <div class="card"><div class="k">Who talks to whom</div><svg id="dg" viewBox="0 0 860 460" role="img" aria-label="Live diagram"></svg>
  <div class="note">Green moving line = data flowing · red ✕ = blocked (proved by the test) · the app's only exit is the relay.</div></div>
 <div class="card"><div style="display:flex;justify-content:space-between;align-items:center"><div class="k">Internet test</div><div class="score" id="score"></div></div>
  <table id="tt"></table>
  <div class="k" style="margin-top:14px">The app's relay forwards exactly this, nothing else</div><pre id="relay">…</pre></div>
</div></div>
<script>
const $=id=>document.getElementById(id); let tests=[], results={}, lastRows=null, linkUp=true, busy=false;
function box(x,y,w,h,t,s,c,fill){return `<rect x="${x}" y="${y}" width="${w}" height="${h}" rx="14" fill="${fill||'#0b1328'}" stroke="${c}" stroke-width="2"/><text x="${x+w/2}" y="${y+h/2-4}" text-anchor="middle" font-size="16" font-weight="800" fill="#e8ecf5">${t}</text><text x="${x+w/2}" y="${y+h/2+16}" text-anchor="middle" font-size="12" fill="#9aa6c2">${s}</text>`}
function edge(id,x1,y1,x2,y2,state,label,lx,ly){const col=state==='ok'?'#3ddc97':state==='bad'?'#ff6b6b':'#3a4766';const cls=state==='ok'?'flow':'';
 let s=`<line id="${id}" x1="${x1}" y1="${y1}" x2="${x2}" y2="${y2}" stroke="${col}" stroke-width="${state==='bad'?3:3.5}" class="${cls}" ${state==='bad'?'stroke-dasharray="4 6"':''}/>`;
 if(state==='bad'){const mx=(x1+x2)/2,my=(y1+y2)/2;s+=`<g class="pulse"><circle cx="${mx}" cy="${my}" r="15" fill="#2a0f16" stroke="#ff6b6b" stroke-width="2"/><text x="${mx}" y="${my+6}" text-anchor="middle" font-size="18" font-weight="900" fill="#ff6b6b">✕</text></g>`}
 if(label)s+=`<text x="${lx}" y="${ly}" text-anchor="middle" font-size="12.5" font-weight="700" fill="${state==='bad'?'#ff6b6b':state==='ok'?'#3ddc97':'#9aa6c2'}">${label}</text>`;return s}
function st(edgeName){const ts=tests.filter(t=>t.edge===edgeName);if(!ts.length||ts.some(t=>!results[t.id]))return 'idle';
 if(edgeName==='aDb')return results[ts[0].id].result==='reach'?'ok':'bad';
 if(edgeName==='cGw')return ts.every(t=>results[t.id].pass)?'ok':'bad'; return ts.every(t=>results[t.id].result==='blocked')?'bad':'ok'}
function draw(){let s=`<rect x="10" y="80" width="400" height="370" rx="18" fill="rgba(79,141,255,.05)" stroke="rgba(79,141,255,.35)" stroke-dasharray="5 5"/><text x="28" y="104" font-size="12" font-weight="800" letter-spacing="1.5" fill="#4f8dff">CRAWLER SIDE</text>
 <rect x="450" y="80" width="400" height="370" rx="18" fill="rgba(245,185,74,.04)" stroke="rgba(245,185,74,.35)" stroke-dasharray="5 5"/><text x="468" y="104" font-size="12" font-weight="800" letter-spacing="1.5" fill="#f5b94a">APP SIDE</text>`;
 s+=`<ellipse cx="430" cy="38" rx="120" ry="30" fill="#0b1328" stroke="#64708e" stroke-width="2"/><text x="430" y="44" text-anchor="middle" font-size="16" font-weight="800" fill="#e8ecf5">🌐 INTERNET</text>`;
 const gw=st('cGw'), cd=st('cDirect'), an=st('aNet'), ad=linkUp?st('aDb'):'bad';
 s+=edge('e1',230,140,360,64,gw==='idle'?'ok':gw,'only via the gateway',260,96);
 s+=edge('e2',90,250,330,64,cd==='idle'?'idle':(cd==='bad'?'bad':'ok'),'',0,0);
 s+=edge('e3',690,250,520,64,an==='idle'?'idle':(an==='bad'?'bad':'ok'),'app → internet',640,140);
 s+=box(150,140,160,60,'Gateway','allow-list + reasons','#4f8dff');
 s+=box(30,250,150,62,'News crawler','GDELT · SATP','#4f8dff');s+=box(220,250,150,62,'ADS-B crawler','live flights','#4f8dff');
 s+=edge('e4',105,250,190,200,'ok','',0,0);s+=edge('e5',295,250,250,200,'ok','',0,0);
 s+=box(140,370,210,64,'Database','landing (shared)','#a78bfa','#140f2a');
 s+=edge('e6',150,312,210,370,'ok','writes',150,350);s+=edge('e7',295,312,290,370,'ok','',0,0);
 s+=box(620,250,200,62,'App','backend + frontend','#f5b94a');s+=box(500,370,150,60,'Relay','only exit','#f5b94a');
 s+=edge('e8',350,402,498,402,ad==='idle'?'ok':ad,linkUp?'port 5432 only':'link cut',425,392);s+=edge('e9',575,370,680,312,linkUp?'ok':'bad','',0,0);
 $('dg').innerHTML=s}
function fmt(n){return n==null?'—':n.toLocaleString('en-IN')}
async function poll(){try{const c=await (await fetch('/api/counts')).json();
 $('rows').textContent=fmt(c.rows);$('newest').textContent=c.newest||'—';$('feeds').textContent=c.feeds||'—';$('dbLive').textContent=fmt(c.db_live);
 if(lastRows!=null&&c.rows!=null){const d=c.rows-lastRows;$('delta').textContent=d>0?'+'+d+' since last check':'';$('delta').style.background=d>0?'rgba(61,220,151,.15)':'';$('delta').style.color='#3ddc97'}lastRows=c.rows;
 linkUp=c.link_up; const a=$('appLive'); a.textContent=c.app_live==null?'no data':fmt(c.app_live); a.className='n '+(c.app_live==null?'down':'');
 const m=$('match'); if(c.app_live!=null&&c.db_live!=null){const diff=Math.abs(c.app_live-c.db_live);m.textContent=diff<=Math.max(5,c.db_live*.02)?'✓ matches the database':'≈ updating';m.style.background='rgba(61,220,151,.15)';m.style.color='#3ddc97'}else{m.textContent=linkUp?'loading…':'✂ database link cut: the app is open but has no data';m.style.background='rgba(255,107,107,.15)';m.style.color='#ff6b6b'}
 $('cutBtn').textContent=linkUp?'✂ Cut the app\'s database link':'⟲ Restore the database link';$('cutBtn').className=linkUp?'dan':'ok';$('clock').textContent='· updated '+c.t;draw()}catch(e){}}
function table(){$('tt').innerHTML=tests.map(t=>{const r=results[t.id];return `<tr><td><span class="side ${t.side}">${t.side}</span></td><td>${t.label}<div class="note">${r?r.note:'expected: '+(t.expected==='reach'?'reaches':'blocked')}</div></td><td class="res ${r?r.result:''}">${r==='run'?'<span class="spin"></span>':r?(r.result==='reach'?'✓ reaches':'✕ blocked'):'·'}</td></tr>`}).join('');
 const done=tests.filter(t=>results[t.id]&&results[t.id]!=='run');const ok=done.filter(t=>results[t.id].pass).length;$('score').innerHTML=done.length?`<span style="color:${ok===done.length?'#3ddc97':'#ff6b6b'}">${ok}/${tests.length} PASS</span>`:''}
async function run(){if(busy)return;busy=true;$('runBtn').disabled=true;results={};table();draw();
 for(const t of tests){results[t.id]='run';table();try{results[t.id]=await (await fetch('/api/test/'+t.id)).json()}catch(e){results[t.id]={result:'?',pass:false,note:'error'}}table();draw()}
 const ok=tests.every(t=>results[t.id].pass);const b=$('banner');b.style.display='block';b.style.background=ok?'rgba(61,220,151,.12)':'rgba(255,107,107,.12)';b.style.border='1px solid '+(ok?'#3ddc97':'#ff6b6b');
 b.innerHTML=ok?'✓ Proven live: the crawlers reach the internet only through the gateway, and only allowed sites. The app reaches nothing on the internet — only its database.':'Some checks did not match: see the table.';busy=false;$('runBtn').disabled=false}
async function cut(){const b=$('cutBtn');b.disabled=true;b.textContent=linkUp?'cutting…':'restoring (≈40 s)…';await fetch('/api/link/'+(linkUp?'stop':'start'),{method:'POST'});b.disabled=false;await poll();relayLoad()}
async function relayLoad(){try{const r=await (await fetch('/api/relay')).json();$('relay').textContent=r.length?r.map(x=>`port ${x.port}  →  ${x.to}`).join('\n'):'relay stopped: the app has no connection at all'}catch(e){}}
$('runBtn').onclick=run;$('cutBtn').onclick=cut;
(async()=>{tests=await (await fetch('/api/tests')).json();table();draw();relayLoad();poll();setInterval(poll,6000)})();
</script></body></html>"""

if __name__ == "__main__":
    print(f"Fortress live proof console: http://127.0.0.1:{PORT}  (Ctrl+C to stop)")
    ThreadingHTTPServer(("127.0.0.1", PORT), H).serve_forever()
