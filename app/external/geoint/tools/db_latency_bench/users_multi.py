"""The same virtual-users test as bench.py users_phase, but the users are spread over several client PROCESSES, so one Python process (the GIL, building multi-MB GeoJSON bodies) is
not what limits the test. Only for engines reached over the network (ShaktiDB, PostGIS, GeoServer); DuckDB is embedded in the one process, exactly as in GeoInt, so it cannot be spread.
Raw latencies are merged, so the percentiles are exact.   usage: users_multi.py <engine> <users> <seconds> <think> <procs> <pool_total> <mix> <out.json>"""
import json
import multiprocessing as mp
import os
import queue
import random
import sys
import threading
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import bench  # noqa: E402
from common import summarize  # noqa: E402


def child(engine, users, seconds, think, pool, mix, seed, start_at, conn):
    s = json.loads(open(bench.SAMPLES).read())
    eng = bench.make_engine(engine)
    shared = bench.mixed_requests(s, mix, random.Random(4242), eng)
    pooled = isinstance(eng, bench.PG)
    free = queue.Queue()
    handles = [None] * users
    if pooled:
        for _ in range(min(pool, users)):
            free.put(eng.thread_local())
    else:
        handles = [eng.thread_local() for _ in range(users)]
    lat, waits, errs = [], [], [0, ""]
    lock = threading.Lock()
    stop_at = start_at + seconds

    def user(k):
        rnd = random.Random(seed * 100000 + k)
        i = rnd.randrange(len(shared))
        mine, w = [], []
        while time.time() < start_at:
            time.sleep(0.01)
        time.sleep(rnd.uniform(0, think))
        while time.time() < stop_at:
            m, item = shared[i % len(shared)]
            i += 1
            t = time.perf_counter()
            try:
                if pooled:
                    h = free.get()
                    w.append((time.perf_counter() - t) * 1000)
                    try:
                        getattr(h, m)(item)
                    finally:
                        free.put(h)
                else:
                    getattr(handles[k], m)(item)
                mine.append((time.perf_counter() - t) * 1000)
            except Exception as exc:  # noqa: BLE001
                with lock:
                    errs[0] += 1
                    errs[1] = errs[1] or f"{type(exc).__name__}: {str(exc)[:160]}"
            time.sleep(rnd.expovariate(1.0 / think))
        with lock:
            lat.extend(mine)
            waits.extend(w)

    ts = [threading.Thread(target=user, args=(k,), daemon=True) for k in range(users)]
    [t.start() for t in ts]
    [t.join() for t in ts]
    conn.send((lat, waits, errs))
    conn.close()


if __name__ == "__main__":
    engine, users, seconds, think, procs, pool, mix, out = sys.argv[1], int(sys.argv[2]), float(sys.argv[3]), float(sys.argv[4]), int(sys.argv[5]), int(sys.argv[6]), sys.argv[7], sys.argv[8]
    ctx = mp.get_context("spawn")
    start_at = time.time() + 20 + users / 40           # every process creates its connections first, then all start together
    pipes, ps = [], []
    for p in range(procs):
        a, b = ctx.Pipe(duplex=False)
        n = users // procs + (1 if p < users % procs else 0)
        proc = ctx.Process(target=child, args=(engine, n, seconds, think, max(1, pool // procs), mix, p + 1, start_at, b))
        proc.start()
        ps.append(proc)
        pipes.append(a)
    lat, waits, errs, first = [], [], 0, ""
    for a in pipes:
        l, w, e = a.recv()
        lat += l
        waits += w
        errs += e[0]
        first = first or e[1]
    [p.join() for p in ps]
    r = summarize(lat)
    r.update({"users": users, "procs": procs, "seconds": seconds, "throughput_rps": round(len(lat) / seconds, 1), "offered_rps": round(users / think, 1), "errors": errs, "first_error": first,
              "pool_total": pool, "pool_wait_p95_ms": round(summarize(waits)["p95"], 1) if waits else None, "slo_ok": bool(lat) and errs == 0 and r["p95"] <= 500.0})
    print(f"{engine:10s} users={users:4d} procs={procs} offered={users / think:6.1f}/s done={r['throughput_rps']:6.1f}/s p50={r['p50']:8.1f} p95={r['p95']:8.1f} p99={r['p99']:8.1f} err={errs} slo={r['slo_ok']}", flush=True)
    json.dump(r, open(out, "w"), indent=1)
