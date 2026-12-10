"""Monitoring server for the News Intelligence POC.  python monitor/server.py [port]   ->  http://127.0.0.1:8892"""
import json, os, sys, time, glob, subprocess, threading, collections, datetime, pathlib, urllib.request
from http.server import ThreadingHTTPServer, BaseHTTPRequestHandler
sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))
import plan
ROOT = plan.ROOT
GEMMA = "http://10.10.180.241:30004/v1/models"
gpu_hist = collections.deque(maxlen=720)
_cache = {}

def sh(cmd, t=4):
    try: return subprocess.run(cmd, shell=True, capture_output=True, text=True, timeout=t).stdout
    except Exception: return ""

def sampler():
    while True:
        o = sh("nvidia-smi --query-gpu=utilization.gpu,memory.used,memory.total,temperature.gpu,power.draw --format=csv,noheader,nounits").strip().split(",")
        try: gpu_hist.append([time.time(), float(o[0]), float(o[1]), float(o[2]), float(o[3]), float(o[4])])
        except Exception: pass
        time.sleep(5)

def gemma_up():
    if time.time() - _cache.get("g_t", 0) < 20: return _cache.get("g", False)
    try: urllib.request.urlopen(GEMMA, timeout=2).read(); ok = True
    except Exception: ok = False
    _cache.update(g=ok, g_t=time.time()); return ok

def du(p):
    try: return sum(f.stat().st_size for f in pathlib.Path(p).rglob("*") if f.is_file())
    except Exception: return 0

def nlines(p):
    try:
        with open(p, "rb") as f: return sum(1 for _ in f)
    except Exception: return 0

_cnt = {}
def count(path):
    """Actual sample count of a data path (parquet rows, npy rows, jsonl lines, json list length, dir file count). Cached by mtime."""
    p = pathlib.Path(path if path.startswith("/") else ROOT / path)
    if not p.exists(): return None
    try: key = (str(p), p.stat().st_mtime)
    except OSError: return None
    if key in _cnt: return _cnt[key]
    n = None
    try:
        if p.is_dir():
            jl = list(p.rglob("*.jsonlines"))
            n = sum(nlines(f) for f in jl) if jl else sum(1 for f in p.rglob("*") if f.is_file())
        elif p.suffix == ".xml":
            n = 0 if b"<html" in p.read_bytes()[:2000].lower() else nlines(p)   # ASAM endpoint returned an HTML error page
        elif p.suffix == ".parquet":
            import pyarrow.parquet as pq; n = pq.ParquetFile(p).metadata.num_rows
        elif p.suffix == ".npy":
            import numpy as np; n = int(np.load(p, mmap_mode="r").shape[0])
        elif p.suffix == ".npz":
            import numpy as np; z = np.load(p, mmap_mode="r"); n = int(z[z.files[0]].shape[0])
        elif p.suffix in (".jsonl", ".txt", ".tsv"): n = nlines(p)
        elif p.suffix == ".json" and p.stat().st_size < 150e6:
            try: d = json.load(open(p)); n = len(d) if isinstance(d, (list, dict)) else 1
            except ValueError: n = nlines(p)      # JSON-lines
        else: n = 1
    except Exception: n = None
    _cnt[key] = n; return n

_sz = {}
def size(path):
    p = pathlib.Path(path if path.startswith("/") else ROOT / path)
    if not p.exists(): return None
    k = (str(p), p.stat().st_mtime)
    if k not in _sz: _sz[k] = du(p) if p.is_dir() else p.stat().st_size
    return _sz[k]

def runs():
    out = []
    for pf in glob.glob(str(ROOT / "**/progress.json"), recursive=True):
        if "/.venv" in pf or "/external/" in pf: continue
        try: d = json.load(open(pf))
        except Exception: continue
        el = (d.get("updated", time.time()) if d.get("status") == "done" else time.time()) - d.get("started", time.time())
        st, tot = d.get("step", 0), max(d.get("total", 1), 1)
        d["eta_s"] = None if st <= 0 or d.get("status") == "done" else max(0, el / st * (tot - st))
        d["stale"] = d.get("status") == "running" and time.time() - d.get("updated", 0) > 180
        d["path"] = os.path.relpath(pf, ROOT); out.append(d)
    return out

def procs():
    rows = []
    for l in sh("ps -eo pid,etimes,pcpu,pmem,args --sort=-pcpu | grep -E 'Topic_Modelling_Event_Grouping|scripts/train|gliner|train_|teacher/' | grep -v -E 'grep|monitor/server|pylance'").splitlines()[:12]:
        p = l.split(None, 4)
        if len(p) == 5: rows.append(dict(pid=p[0], up=int(p[1]), cpu=p[2], mem=p[3], cmd=p[4][:140]))
    return rows

def status(pace=1.0):
    ov = {}
    try: ov = json.load(open(ROOT / "store/status_override.json"))
    except Exception: pass
    states = {t["id"]: plan.task_state(t, ov) for t in plan.TASKS}
    rs = runs(); running_ids = set()
    for r in rs:
        if r.get("status") == "running" and not r["stale"]: running_ids.add(str(r.get("task", "")))
    for i in running_ids & set(states):
        if states[i][0] != "done": states[i] = ("running", states[i][1])
    # the first non-done task in order whose deps are done is "current"
    done = {i for i, s in states.items() if s[0] == "done"}
    for i in plan.ORDER:
        t = plan.BY[i]
        if states[i][0] == "pending" and all(d in done for d in t["deps"]) and not any(s[0] == "running" for s in states.values()):
            states[i] = ("next", states[i][1]); break
    sch = plan.schedule(states, pace)
    iso = lambda d: d.isoformat(timespec="seconds")
    tasks = []
    for t in plan.TASKS:
        st, fr = states[t["id"]]; s = sch.get(t["id"])
        mt = max([(plan.ROOT / a).stat().st_mtime for a in t["art"] if (plan.ROOT / a).exists()] or [0])
        tasks.append(dict(id=t["id"], name=t["name"], phase=t["phase"], res=t["res"], deps=t["deps"], code_h=t["code"], mach_h=t["mach"],
                          model=plan.META.get(t["id"], {}).get("model", ""),
                          data=[dict(label=d["label"], path=d["path"], exp=d["exp"], role=d["role"], n=count(d["path"]),
                                     size=size(d["path"])) for d in plan.META.get(t["id"], {}).get("data", [])],
                          state=st, frac=round(fr, 2), art=[(a, (plan.ROOT / a).exists()) for a in t["art"]],
                          finished=(datetime.datetime.fromtimestamp(mt).isoformat(timespec="seconds") if st == "done" and mt else None),
                          **({k: iso(v) for k, v in s.items()} if s else {})))
    ends = [s["mach_end"] for s in sch.values()]
    gj = {}
    for k, tot in plan.GEMMA_JOBS.items():
        n = nlines(ROOT / plan.GEMMA_FILES.get(k, f"teacher/out/{k}.jsonl")); gj[k] = dict(n=n, total=tot, eta_s=max(0, (tot - n) / plan.GEMMA_RATE * 3600) if n < tot else 0)
    gates = []
    try: gv = json.load(open(ROOT / "eval/gates.json"))
    except Exception: gv = {}
    for gid, label, op, tgt, tk in plan.GATES:
        v = gv.get(gid); ok = None if v is None else (v >= tgt if op == "ge" else v <= tgt)
        gates.append(dict(id=gid, label=label, op=op, target=tgt, task=tk, value=v, ok=ok))
    ext = {n: du(ROOT / "external" / n) for n in os.listdir(ROOT / "external")} if (ROOT / "external").exists() else {}
    df = os.statvfs("/home")
    logs = sorted(glob.glob(str(ROOT / "logs/*.log")), key=os.path.getmtime, reverse=True)[:8]
    return dict(now=iso(datetime.datetime.now()), t0=iso(plan.T0), eta_all=iso(max(ends)) if ends else iso(datetime.datetime.now()),
                done=len(done), total=len(plan.TASKS), tasks=tasks, runs=rs, procs=procs(), gemma_up=gemma_up(), gemma_jobs=gj, gates=gates,
                external=ext, disk=dict(free_gb=round(df.f_bavail * df.f_frsize / 1e9, 1), total_gb=round(df.f_blocks * df.f_frsize / 1e9)),
                gpu=list(gpu_hist)[-180:], logs=[os.path.basename(l) for l in logs],
                gpu_procs=sh("nvidia-smi --query-compute-apps=pid,used_memory --format=csv,noheader").strip().splitlines())

class H(BaseHTTPRequestHandler):
    def log_message(self, *a): pass
    def send(self, body, ct="application/json"):
        b = body if isinstance(body, bytes) else body.encode()
        self.send_response(200); self.send_header("Content-Type", ct); self.send_header("Cache-Control", "no-store"); self.send_header("Content-Length", str(len(b))); self.end_headers(); self.wfile.write(b)
    def do_GET(self):
        u = urllib.parse.urlparse(self.path); q = urllib.parse.parse_qs(u.query)
        if u.path == "/api/status":
            try: pace = float(q.get("pace", ["1"])[0])
            except ValueError: pace = 1.0
            return self.send(json.dumps(status(max(.2, min(pace, 4)))))
        if u.path == "/api/log":
            name = os.path.basename(q.get("name", [""])[0]); p = ROOT / "logs" / name
            return self.send(sh(f"tail -n 120 '{p}'") if p.is_file() else "", "text/plain; charset=utf-8")
        if u.path in ("/", "/index.html"): return self.send((pathlib.Path(__file__).parent / "index.html").read_bytes(), "text/html; charset=utf-8")
        self.send_response(404); self.end_headers()
import urllib.parse
if __name__ == "__main__":
    port = int(sys.argv[1]) if len(sys.argv) > 1 else 8892
    threading.Thread(target=sampler, daemon=True).start()
    print(f"monitor on http://127.0.0.1:{port}", flush=True)
    ThreadingHTTPServer(("127.0.0.1", port), H).serve_forever()
