"""Rehearsal of scripts/alert_schema_guard.py on SCRATCH COPIES (schemas guard_scratch / guard_scratch_alerts); production tables are never touched.
Run inside the backend image with the working tree mounted at /app (needs the app's database environment). 35 checks.
Runs inside the backend image with the working tree mounted at /app."""
import os, sys, subprocess, datetime as dt
sys.path.insert(0, "/app")
import psycopg, psycopg2
from app.config import NEWS_PG
res = []
def check(n, c, d=""): res.append(bool(c)); print(("PASS " if c else "FAIL ") + n + (f"  [{d}]" if d else ""))
kw = NEWS_PG.as_dsn_kwargs()
NEWS = "guard_scratch"; ALERTS = "guard_scratch_alerts"
def news():  # plain connection used for setup / inspection
    return psycopg2.connect(**kw)
def run_script(*args):
    out = subprocess.run([sys.executable, "/app/scripts/alert_schema_guard.py", *args, "--news-schema", NEWS, "--alerts-schema", ALERTS],
                         capture_output=True, text=True, env={**os.environ, "PYTHONPATH": "/app"})
    return out.returncode, out.stdout + out.stderr

# ---- scratch copies ----
with news() as c, c.cursor() as cur:
    cur.execute(f"DROP SCHEMA IF EXISTS {NEWS} CASCADE"); cur.execute(f"CREATE SCHEMA {NEWS}")
    for t in ("alert_sessions", "alert_session_runs", "digest_settings"):
        cur.execute(f"CREATE TABLE {NEWS}.{t} (LIKE public.{t} INCLUDING DEFAULTS INCLUDING INDEXES INCLUDING CONSTRAINTS)")
    cur.execute(f"INSERT INTO {NEWS}.alert_sessions SELECT * FROM public.alert_sessions WHERE status='active' ORDER BY id LIMIT 2")
    cur.execute(f"INSERT INTO {NEWS}.digest_settings SELECT * FROM public.digest_settings ORDER BY user_id LIMIT 1")
    cur.execute(f"SELECT id FROM {NEWS}.alert_sessions ORDER BY id LIMIT 1"); sid = cur.fetchone()[0]
    cur.execute(f"INSERT INTO {NEWS}.alert_session_runs (session_id, window_start, window_end, status, config_snapshot) VALUES (%s, now()-interval '1 day', now(), 'sent', '{{}}'::jsonb) RETURNING id", (sid,))
    run_id = cur.fetchone()[0]
    cur.execute(f"SELECT user_id FROM {NEWS}.digest_settings LIMIT 1"); uid = cur.fetchone()[0]
    c.commit()
# gdelt scratch for the script itself (poller_state + log shapes)
sys.path.insert(0, "/app")
from s2grid_backend import config
with psycopg.connect(config.s2_dsn(), autocommit=True) as g:
    g.execute(f"DROP SCHEMA IF EXISTS {ALERTS} CASCADE"); g.execute(f"CREATE SCHEMA {ALERTS}")
    g.execute(f"CREATE TABLE {ALERTS}.poller_state (id SMALLINT PRIMARY KEY DEFAULT 1, last_checked_bucket TIMESTAMPTZ)")
    g.execute(f"INSERT INTO {ALERTS}.poller_state (id, last_checked_bucket) VALUES (1, now())")
    g.execute(f"CREATE TABLE {ALERTS}.log (id BIGSERIAL PRIMARY KEY, rule_name TEXT)")

# the tolerant stores, pointed at the scratch schema via search_path
import summarizer_backend.services.alert_session_store as store
import summarizer_backend.services.digest_store as dstore
sp = {**kw, "options": f"-c search_path={NEWS},public"}
store._dsn_kwargs = lambda: sp; dstore._dsn_kwargs = lambda: sp
store._pool = None; dstore._pool = None
dstore._schema_applied = True            # do not run the digest migration against the scratch schema

def exercise(label, wm_expected):
    store._cols.invalidate(); dstore._cols.invalidate()
    act = store.list_active_sessions()
    check(f"[{label}] alert sessions list, and the dict key stays 'last_window_end'", len(act) >= 1 and "last_window_end" in act[0], f"{len(act)} sessions")
    check(f"[{label}] watermark column in use is {wm_expected}", store._watermark_column() == wm_expected)
    store.advance_watermark(sid, dt.datetime(2026, 10, 10, 17, 0, tzinfo=dt.timezone.utc))
    check(f"[{label}] advance_watermark writes through the right column", store.get_session(sid)["last_window_end"].astimezone(dt.timezone.utc).hour == 17)
    ds = dstore.load_settings(uid)
    check(f"[{label}] digest settings load and keep the 'send_time' key", ds is not None and "send_time" in ds, str(ds and ds.get("send_time")))
    ds["updated_at"] = None
    dstore.save_settings(uid, {**ds, "send_time": "09:15", "to_emails": ds["to_emails"], "keyword": ds["keyword"], "timezone": ds["timezone"], "enabled": ds["enabled"]})
    check(f"[{label}] digest settings save through the right column", dstore.load_settings(uid)["send_time"] == "09:15")
    check(f"[{label}] list_all_settings works", any(r["user_id"] == uid for r in dstore.list_all_settings()))

print("--- BEFORE: old names, no flag columns")
exercise("old names", "last_window_end")
check("[old names] claim_run_mail answers True while the flag column is missing (earlier behaviour)", store.claim_run_mail(run_id, "h1") and store.claim_run_mail(run_id, "h2"))
check("[old names] claim_send answers True while the flag columns are missing", dstore.claim_send(uid, dt.datetime(2026, 10, 10, 3, tzinfo=dt.timezone.utc), "h1"))

rc, out = run_script("status"); print(out)
rc, out = run_script("apply", "--yes")
check("apply refuses without the explicit confirmation", rc != 0 and "tolerant" in out)
rc, out = run_script("apply", "--dry-run"); check("dry run succeeds and rolls back", rc == 0 and "rolled back" in out, out.strip().splitlines()[-1])
with news() as c, c.cursor() as cur:
    cur.execute("SELECT column_name FROM information_schema.columns WHERE table_schema=%s AND table_name='alert_sessions'", (NEWS,)); cols = {r[0] for r in cur.fetchall()}
check("dry run changed nothing", "last_window_end" in cols and "window_watermark" not in cols)
rc, out = run_script("apply", "--yes", "--i-have-deployed-tolerant-code"); print(out)
check("apply succeeds", rc == 0)
rc2, out2 = run_script("apply", "--yes", "--i-have-deployed-tolerant-code")
check("apply twice changes nothing the second time", rc2 == 0 and "already done" in out2 and "already there" in out2)

print("--- AFTER: new names + flag columns")
# older code: its very first statements name the old columns -> must fail BEFORE it can search or mail
with news() as c, c.cursor() as cur:
    cur.execute(f"SET search_path = {NEWS}, public")
    for label, sql in (("older alert-session code (list active sessions)", "SELECT id, name, keywords, mode, interval_hours, custom_times, timezone, status, last_window_end FROM alert_sessions WHERE status = 'active'"),
                       ("older digest code (list every user's settings)", "SELECT user_id, keyword, to_emails, send_time FROM digest_settings")):
        cur.execute(f"SET search_path = {NEWS}, public")          # a rollback below also undoes SET: set it per statement
        try:
            cur.execute(sql); ok = False
        except psycopg2.errors.UndefinedColumn:
            ok = True; c.rollback()
        check(f"{label} now FAILS on its first query", ok)
with psycopg.connect(config.s2_dsn()) as g:
    try:
        g.execute(f"SELECT last_checked_bucket FROM {ALERTS}.poller_state WHERE id = 1"); ok = False
    except psycopg.errors.UndefinedColumn:
        ok = True
check("older S2 poller (SELECT last_checked_bucket FROM alerts.poller_state) now FAILS on its first query", ok)
exercise("new names", "window_watermark")
check("claim_run_mail: exactly one winner", store.claim_run_mail(run_id, "h1") is True and store.claim_run_mail(run_id, "h2") is False)
send_at = dt.datetime(2026, 10, 11, 3, 0, tzinfo=dt.timezone.utc)
check("claim_send: exactly one winner for a send time", dstore.claim_send(uid, send_at, "h1") is True and dstore.claim_send(uid, send_at, "h2") is False)
dstore.release_send(uid, send_at)
check("a failed send releases the claim, so the retry can run", dstore.claim_send(uid, send_at, "h3") is True)
check("a later send time can be claimed", dstore.claim_send(uid, send_at + dt.timedelta(days=1), "h1") is True)
# stale takeover: a claim older than 20 minutes (crashed claimant) can be taken over
with news() as c, c.cursor() as cur:
    cur.execute(f"UPDATE {NEWS}.digest_settings SET send_claimed_at = now() - interval '25 minutes' WHERE user_id=%s", (uid,)); c.commit()
check("a stale claim (claimant died > 20 min ago) is taken over", dstore.claim_send(uid, send_at + dt.timedelta(days=1), "h9") is True)

print("--- ROLLBACK")
rc, out = run_script("rollback", "--yes"); print(out)
check("rollback succeeds", rc == 0)
exercise("rolled back (old names again)", "last_window_end")
with news() as c, c.cursor() as cur:
    cur.execute(f"SET search_path = {NEWS}, public")
    cur.execute("SELECT id, last_window_end FROM alert_sessions LIMIT 1"); check("older code works again after the rollback", cur.fetchone() is not None)
# cleanup
with news() as c, c.cursor() as cur:
    cur.execute(f"DROP SCHEMA IF EXISTS {NEWS} CASCADE"); c.commit()
with psycopg.connect(config.s2_dsn(), autocommit=True) as g:
    g.execute(f"DROP SCHEMA IF EXISTS {ALERTS} CASCADE")
print("scratch schemas dropped")
bad = [i for i, ok in enumerate(res) if not ok]
print(f"\n{len(res)-len(bad)}/{len(res)} passed")
