"""GeoInt's OWN data-access code under N users: the real functions, on a copy of the real database, behind the same wiring the backend has.

What the backend does (platform/database.py, fortress/schema.py, gunicorn.conf.py): ONE process (workers = 1), FastAPI runs a normal route in a thread pool of 40, and every
read or write of the master database goes through one process-wide lock (shared_duckdb_lock) plus a file lock. So DuckDB's parallelism is not what limits GeoInt: the lock is.
This script runs the real functions (chat polling, places list, review layer, trend timeline, an operations write) from N virtual users with think time through a pool of 40
threads and reports what each kind of request feels like.

usage (inside the backend image, env as in the unit tests plus the three DB paths):  bench_app.py <users,..> <seconds> <think> <out.json>
"""
import asyncio
import collections
import concurrent.futures as cf
import json
import random
import sys
import threading
import time

users_list = [int(x) for x in sys.argv[1].split(",")]
seconds, think, out = float(sys.argv[2]), float(sys.argv[3]), sys.argv[4]
POOL = 40                                                    # FastAPI / anyio default thread pool for synchronous routes

from geoint.modules.assistant.infrastructure import chat_store          # noqa: E402
from fortress.api import routes as fapi          # noqa: E402
from geoint.modules.medium_resolution.store.schema import with_ops_read, with_ops_write   # noqa: E402
from geoint.modules.medium_resolution.trend_analysis import series as trend

# ---- what to ask for (drawn from the data once)
runs = with_ops_read(lambda c: c.execute("""SELECT r.change_run_id FROM monitoring_change_runs r JOIN (SELECT change_run_id, count(*) n FROM monitoring_change_features GROUP BY 1) f USING (change_run_id)
                                            WHERE f.n BETWEEN 5 AND 150 ORDER BY random() LIMIT 200""").fetchall())
runs = [r[0] for r in runs]
trend_places = [r[0] for r in with_ops_read(lambda c: c.execute("SELECT location_id FROM change_runs GROUP BY 1 HAVING count(*) > 5 ORDER BY random() LIMIT 60").fetchall())]
conv = chat_store.create_conversation("bench-user")["conversation_id"]
chat_store.get_messages("bench-user", conv)
mid = f"bench-m-{time.time_ns()}"
with_ops_write(lambda c: c.execute("INSERT INTO assistant_messages (message_id, conversation_id, seq, role, status, created_at, updated_at) VALUES (?, ?, 1, 'assistant', 'running', now(), now())", [mid, conv]))


def r_poll(rnd):        # the chat panel asking whether its answer is ready (every ~0.7 s while an answer is being made)
    chat_store.get_messages("bench-user", conv, 0)


def r_places(rnd):      # the places list
    fapi.list_locations(True)


def r_review(rnd):      # a review layer (the polygons of one scan result)
    rid = rnd.choice(runs)
    with_ops_read(lambda conn: fapi._db_change_geojson(conn, rid))


def r_trend(rnd):       # the trend page: series + frames + polygons of a place
    asyncio.run(trend.get_trend_timeline(location_id=rnd.choice(trend_places), days_back=365, start_date=None, end_date=None))


def r_write(rnd):       # a progress write (a chat draft, a scan item): a durable commit
    chat_store._update(mid, progress=f"bench {time.time_ns()}")


import os
_wt = [int(x) for x in os.environ.get("APP_WEIGHTS", "35,10,20,25,10").split(",")]     # poll, places, review, trend, write
MIX = [(f, w, n) for (f, n), w in zip([(r_poll, "chat poll"), (r_places, "places list"), (r_review, "review layer"), (r_trend, "trend timeline"), (r_write, "ops write")], _wt) if w > 0]
TOTAL = sum(w for _, w, _ in MIX)


def pick(rnd):
    x = rnd.uniform(0, TOTAL)
    for fn, w, name in MIX:
        if x < w:
            return fn, name
        x -= w
    return MIX[0][0], MIX[0][2]


def pct(v, p):
    if not v:
        return None
    v = sorted(v)
    return round(v[min(len(v) - 1, int(len(v) * p / 100))], 1)


# warm-up (untimed): the spatial extension, the caches, one of every request
_w = random.Random(1)
for _fn, _wt, _nm in MIX:
    for _ in range(3):
        _fn(_w)
for _ in range(10):
    r_trend(_w)

results = {}
for n in users_list:
    pool = cf.ThreadPoolExecutor(max_workers=POOL)
    lat = collections.defaultdict(list)
    errors = [0, ""]
    lock = threading.Lock()
    go = threading.Event()
    stop_at = [0.0]

    def one(fn, name, rnd):
        t = time.perf_counter()
        fn(rnd)
        return name, (time.perf_counter() - t) * 1000

    def user(k):
        rnd = random.Random(7000 + k)
        go.wait()
        time.sleep(rnd.uniform(0, think))
        while time.perf_counter() < stop_at[0]:
            fn, name = pick(rnd)
            t = time.perf_counter()
            fut = pool.submit(lambda fn=fn: fn(rnd))          # waits in the pool's queue when all 40 threads are busy: the wait is part of what the user feels
            try:
                fut.result()
                ms = (time.perf_counter() - t) * 1000
                with lock:
                    lat[name].append(ms)
                    lat["ALL"].append(ms)
            except Exception as exc:  # noqa: BLE001
                with lock:
                    errors[0] += 1
                    errors[1] = errors[1] or f"{type(exc).__name__}: {str(exc)[:160]}"
            time.sleep(rnd.expovariate(1.0 / think))

    threads = [threading.Thread(target=user, args=(k,), daemon=True) for k in range(n)]
    [t.start() for t in threads]
    t0 = time.perf_counter()
    stop_at[0] = t0 + seconds
    go.set()
    [t.join() for t in threads]
    wall = time.perf_counter() - t0
    pool.shutdown(wait=True)
    row = {"users": n, "seconds": round(wall, 1), "offered_rps": round(n / think, 1), "done_rps": round(len(lat["ALL"]) / wall, 1), "errors": errors[0], "first_error": errors[1],
           "by_request": {k: {"n": len(v), "p50": pct(v, 50), "p95": pct(v, 95), "p99": pct(v, 99)} for k, v in sorted(lat.items())}}
    results[str(n)] = row
    a = row["by_request"].get("ALL", {})
    print(f"users={n:4d} offered={row['offered_rps']:6.1f}/s done={row['done_rps']:6.1f}/s  ALL p50={a.get('p50')} p95={a.get('p95')} p99={a.get('p99')}  poll p95={row['by_request'].get('chat poll', {}).get('p95')}  err={errors[0]}", flush=True)
json.dump(results, open(out, "w"), indent=1)
