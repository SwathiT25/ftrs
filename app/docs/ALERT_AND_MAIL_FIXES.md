# Alert & Mail Fixes — Plan

**Status (7 Oct 2026, evening):** code fixes **applied in this checkout** (uncommitted) and
deployed to the local container only. Per instruction **nothing was deleted or rewritten in any
database** — Fix C/D replaced by read-time de-duplication. Other deployments still run the old
code until they are redeployed. See **§8 Implementation status** at the end.
**Date:** 7 Oct 2026
**Scope:** Alert Sessions, Daily Digest, S2 Grid alerts, and the SMTP layer they share.
**Test recipient:** `sharanraj3012@gmail.com` **only**. No other address may be used in any test.

---

## 1. Symptoms (from the Alert Sessions screenshots)

| #  | Symptom                                                                                                      | Example                                   |
| -- | ------------------------------------------------------------------------------------------------------------ | ----------------------------------------- |
| S1 | Header says "20 articles", list shows**Articles (80)** / **(180)**, each article repeated 4–9× | run 1526: 7 Oct 00:00–17:38              |
| S2 | Runs**FAILED** with `search failed for keyword='…'` and 0 articles                                  | 2–3 Oct windows                          |
| S3 | Runs**PARTIAL**: delivery `failed (Connection unexpectedly closed)`                                  | `clidelhi96@…`, `learningnew0595@…` |
| S4 | PARTIAL run whose only recipient shows**sent**                                                         | `timeprime0795@…`, 4–5 Oct            |
| S5 | Same story listed twice from different sites                                                                 | asiabulletin.com / beijingbulletin.com    |

### Status meanings (for reference)

| Status         | Search          | Articles stored | Email                                                                          |
| -------------- | --------------- | --------------- | ------------------------------------------------------------------------------ |
| `sent`       | ok              | yes             | delivered to every recipient                                                   |
| `partial`    | ok              | yes             | **at least one recipient failed** — articles are fine, only mail failed |
| `failed`     | **error** | no              | none — window retried next tick                                               |
| `no_results` | ok              | none in window  | none                                                                           |

---

## 2. Root causes

### RC1 — Every backend runs every scheduler against one shared database (affects everything)

`summarizer_backend/main.py` starts **both** the Alert Session ticker and the Daily Digest
scheduler unconditionally. `s2grid_backend/main.py` starts the S2 alert poller whenever
`S2_PG_DSN` is set. Every deployment pointed at the shared Postgres therefore runs all three:

- DB connections observed from: `192.168.32.1`, `10.10.180.241` (this host: `adsb-test-backend`
  + `topicmodel-social-media-backend`), `10.10.180.48`, `10.10.183.16`, `192.168.200.26`.
- Nothing coordinates them — no advisory lock, no leader election, no per-feature on/off switch
  (S2 has `S2_ALERTS_ENABLED`; the summarizer has none).

### RC2 — Alert Sessions: a race loser still inserts articles and re-sends mail (→ S1, S4)

`services/alert_session_runner.py::_process_one_window`:

1. `find_non_failed_run()` pre-check → "not processed" (true for every process at that moment).
2. `search_and_summarize()` — takes **minutes**, so N processes are all inside it at once.
3. `create_run()` — the partial unique index `alert_session_runs_window_unique` lets one INSERT
   win; the rest get `UniqueViolation`, and `create_run` **returns the winner's row**
   (`alert_session_store.py:311`).
4. The runner can't tell it lost: it calls `create_run_articles(run_id, …)` (appending another 20
   rows to the winner's run) and **emails every recipient again**.

Evidence (shared DB, 7 Oct):

| Metric                              | Value                                        |
| ----------------------------------- | -------------------------------------------- |
| `alert_session_run_articles` rows | **17,848**                             |
| distinct`(run_id, ordinal)`       | **8,404**                              |
| surplus duplicate rows              | **9,444**                              |
| worst run                           | 1526 → 180 rows / 20 distinct (9 processes) |

`alert_session_run_articles` has no `UNIQUE (run_id, ordinal)`, so the DB does not stop it.

**S4 explained:** `record_delivery` is an upsert on `(run_id, email)`. Process X's send failed →
run set to `partial`; process Y's send succeeded → overwrote the delivery row with `sent`. The
run stays `partial`; the row says `sent`.

### RC3 — Daily Digest: one cron job per process (→ duplicate digests, SMTP volume)

`services/scheduler.py` registers a `CronTrigger` per user in **every** process. At 07:00 each
backend runs `_run_digest_job` and sends its own copy. No claim/lock, no "already sent today"
check (history is only appended).

### RC4 — S2 alert poller: read-then-update watermark with no lock (→ duplicate S2 alerts)

`s2grid_backend/service.py::check_all_rules` reads `alerts.poller_state.last_checked_bucket`,
fires rules, then updates it. Two pollers ticking together both read the same `last` and both
fire the same rules → duplicate alert mails. `check_tier_rules()` runs every tick in every
process.

### RC5 — One personal Gmail account sends everything, capped at 500/day (→ S3)

`SMTP_USER` (summarizer) and `ALERT_SMTP_USER` (S2) are the **same** `ram***@gmail.com`.
Personal Gmail limit: **500 messages / rolling 24 h** (recipients counted); exceeding it
blocks sending for 1–24 h. RC1–RC4 multiply real demand several times over.

Delivery failures recorded (undercounted — upserts hide the duplicate sends):

| Error                                            | Count | Meaning                                    |
| ------------------------------------------------ | ----- | ------------------------------------------ |
| `550 5.4.5 Daily user sending limit exceeded`  | 148   | 500/day cap hit                            |
| `Connection unexpectedly closed`               | 46    | Gmail dropping connections while throttled |
| `535 5.7.8 Username and Password not accepted` | 9     | bad/rotating app password (28 Sep, 4 Oct)  |

Worst day: 27 Sep — 72 failed vs 17 sent.

The `s2grid` logs on this host also show a continuous stream of
`alert email error … SMTPServerDisconnected` — S2 alerts compete for the same quota.

### RC6 — "search failed" = OpenSearch outage; message hides the cause; retries flood (→ S2)

`summarizer_service.py:1165` raises `search failed for keyword=…` only when **every** term's BM25
call raised `ExternalServiceError`. All 122 failed runs fall in **2 Oct 08:00 – 3 Oct 18:00 IST**;
none since. `full-article-opensearch` restarted 4 Oct. So: infrastructure outage, not keywords.
Two code issues made it worse:

- The real exception (timeout / connection refused / 5xx) is dropped from the stored error.
- A failed window is retried every 5 min by **every** process, each attempt inserting a new
  `failed` row (failed rows don't occupy the unique slot) → dozens of FAILED rows per window.

### RC7 — De-dup is by article ID only (→ S5)

`_dedup_by_article` keys on `article_id`. Syndicated copies of one story on different sites are
different articles, so they all appear.

---

## 3. Fixes

Ordered by priority. Each is independently deployable.

### Fix A — Switch to turn background jobs off per deployment  *(stops the bleeding)*

**Files:** `backend/summarizer_backend/main.py`, `docker-compose.override.yml` (local only)

Add `SUMMARIZER_SCHEDULERS_ENABLED` (default `true`, so existing deployments are unchanged):

```python
# summarizer_backend/main.py, lifespan
def _schedulers_enabled() -> bool:
    return os.environ.get("SUMMARIZER_SCHEDULERS_ENABLED", "true").strip().lower() \
        not in {"false", "0", "no"}

if _schedulers_enabled():
    digest_scheduler.start()
    alert_session_scheduler.start()
else:
    logger.info("summarizer schedulers disabled (SUMMARIZER_SCHEDULERS_ENABLED=false)")
```

S2 already has `S2_ALERTS_ENABLED`. Then set on **every non-primary** deployment:

```yaml
environment:
  SUMMARIZER_SCHEDULERS_ENABLED: "false"
  S2_ALERTS_ENABLED: "false"
```

**Ops rule:** exactly **one** deployment per database keeps them on. This alone removes RC1's
multiplication even before B–E land everywhere.

Immediate local action: set both to `false` for `topicmodel-social-media-backend` (this
checkout's container is currently one of the duplicate senders).

### Fix B — Alert Sessions: losers exit; one process per session

**Files:** `services/alert_session_store.py`, `services/alert_session_runner.py`

B1. `create_run` reports whether it created the row:

```python
def create_run(...) -> tuple[dict, bool]:
    ...
            return result, True                 # we inserted it
        except psycopg2.errors.UniqueViolation:
            conn.rollback()
            existing = find_non_failed_run(session_id, window_start, window_end)
            if existing is not None:
                return existing, False          # someone else owns this window
            raise
```

B2. Runner returns immediately when it didn't create the run — no articles, no mail:

```python
run, created = store.create_run(...)
if not created:
    logger.info("session %s window %s..%s claimed by another process (run %s); skipping",
                session_id, window_start, window_end, run["id"])
    return run
```

B3. Per-session advisory lock around `process_due_windows`, so only one process even runs the
search (saves the duplicate LLM/OpenSearch work too). Held on a dedicated connection for the
whole call:

```python
@contextmanager
def session_lock(session_id: int):
    """Non-blocking cross-process lock; yields False if another process holds it."""
    conn = psycopg2.connect(**_dsn_kwargs())
    try:
        with conn.cursor() as cur:
            cur.execute("SELECT pg_try_advisory_lock(%s, %s)", (_LOCK_NS_ALERT_SESSION, session_id))
            got = cur.fetchone()[0]
        yield got
    finally:
        conn.close()   # closing the session releases the advisory lock
```

```python
with store.session_lock(session["id"]) as got:
    if not got:
        return []
    ...existing loop...
```

B4. Insert the run row and its articles in **one transaction** (`create_run_with_articles`), so a
run is never visible without its articles and articles can never be attached twice.

### Fix C — DB backstop: unique `(run_id, ordinal)`

**File:** `summarizer_backend/migrations/alert_sessions_schema.sql`

```sql
CREATE UNIQUE INDEX IF NOT EXISTS alert_session_run_articles_run_ordinal
    ON alert_session_run_articles(run_id, ordinal);
```

Fails while duplicates exist → run **Fix D first**.

### Fix D — Clean existing duplicate article rows  *(writes to shared prod DB)*

Removes 9,444 surplus rows, keeping the first copy of each `(run_id, ordinal)`. Backup first:

```sql
BEGIN;
CREATE TABLE alert_session_run_articles_backup_20261007 AS
    SELECT * FROM alert_session_run_articles;

DELETE FROM alert_session_run_articles a
USING alert_session_run_articles b
WHERE a.run_id = b.run_id AND a.ordinal = b.ordinal AND a.id > b.id;
-- expect: DELETE 9444 (more if new duplicates landed since 7 Oct)

SELECT count(*), count(DISTINCT (run_id, ordinal)) FROM alert_session_run_articles;  -- must be equal
COMMIT;
```

Rollback: `INSERT … SELECT` back from the backup table. Drop the backup after a week.
**Do this only after A (and ideally B) are live everywhere**, or duplicates reappear.

### Fix E — Daily Digest: once per user per day across all processes

**Files:** `services/scheduler.py`, `services/digest_store.py`

- Wrap `_run_digest_job` in the same advisory-lock pattern (`namespace=DIGEST, key=user_id`).
- Under the lock, skip (unless `force=True`) when today's history already has an entry with
  status `sent` or `no_results`.
- Record the claim **before** sending (`status='sending'`), update after — a crash mid-send
  can't produce a second send from another process.

### Fix F — S2 alert poller: one poller at a time

**File:** `s2grid_backend/service.py`

```python
def check_all_rules():
    with _poller_lock() as got:          # pg_try_advisory_lock on a dedicated connection
        if not got:
            return
        ...existing body...
```

Also change the watermark advance to a compare-and-set
(`UPDATE … SET last_checked_bucket = %s WHERE id = 1 AND last_checked_bucket IS NOT DISTINCT FROM %s`)
so a stale poller can never re-fire an already-covered range.

### Fix G — SMTP: respect the quota, make failures recoverable

**Files:** `summarizer_backend/services/emailer.py`, `alert_session_runner.py`,
`s2grid_backend/service.py`

G1. **Classify SMTP errors** in `EmailError` (`kind = quota | auth | transient | permanent`):
`550 5.4.5` → quota, `535` → auth, `SMTPServerDisconnected` / timeouts → transient.

G2. **Circuit breaker:** on `quota`, stop all sends from this process for 60 min (no point
hammering Gmail — every extra attempt extends the block); on `auth`, log at ERROR once per hour.

G3. **Retry failed deliveries:** a `partial` run's failed recipients are retried on later ticks
(max 3 attempts, within 24 h of the window). Run becomes `sent` once all succeed. Add
`attempts` and `last_attempt_at` columns to `alert_session_run_deliveries`.

G4. **Show the reason in the UI** in plain words ("Gmail daily sending limit reached — will
retry") instead of the raw SMTP string.

### Fix H — "search failed": real cause + back-off

**Files:** `summarizer_service.py`, `alert_session_runner.py`

H1. Include the first underlying error:
`search failed for keyword='…': ExternalServiceError(OpenSearch timeout after 30s)`.

H2. Back-off on repeated failures for the same window: retry after 5, 10, 20, 40 … min (cap 1 h)
based on the last `failed` row's `run_at`, instead of every 5-min tick. Stops FAILED-row floods
during an outage while still self-healing.

### Fix I — (Optional) collapse syndicated duplicates

**File:** `summarizer_service.py`

After `_dedup_by_article`, de-dup by normalised headline (lower-case, strip
` | Site`, ` - Site`, punctuation, collapse whitespace); keep the highest-scoring copy. Optionally
list the other outlets as "also on: …".

### Fix J — SMTP capacity  *(ops decision, no code)*

| Option                                                                            | Daily limit                  | Effort          |
| --------------------------------------------------------------------------------- | ---------------------------- | --------------- |
| Current: one personal Gmail                                                       | 500 (shared by all features) | —              |
| Separate Gmail per feature (`SMTP_*` vs `ALERT_SMTP_*` already separate keys) | 500 each                     | `.env` only   |
| Google Workspace account via`smtp.gmail.com`                                    | 2,000                        | new account     |
| Workspace SMTP relay (`smtp-relay.gmail.com`)                                   | 10,000 / user                | Workspace admin |
| Amazon SES / SendGrid / Mailgun                                                   | effectively unlimited        | new provider    |

Also rotate the app password that produced the `535` errors and confirm it is identical
across every deployment's `backend/.env`.

---

## 4. Rollout order

1. **A** locally now (this checkout stops sending).
2. **A** on every non-primary deployment — pick one primary per DB.
3. **B, E, F** code → deploy to primary, then all others.
4. **D** (cleanup) → then **C** (unique index).
5. **G, H** → deploy.
6. **I** optional, **J** whenever ops decides.

Until **every** deployment runs B/E/F, step 2 is what actually prevents duplicates.

---

## 5. Test plan  *(recipient: `sharanraj3012@gmail.com` ONLY)*

Pre-check before any send: the test session/digest/rule's recipient list must equal
`["sharanraj3012@gmail.com"]` exactly — abort otherwise.

| Test                           | Steps                                                                                                                                                                             | Pass criteria                                                                              |
| ------------------------------ | --------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- | ------------------------------------------------------------------------------------------ |
| T1 Offline unit                | `docker compose exec backend python -m pytest tests/test_alert_sessions.py -v` + new tests: losing `create_run` returns `created=False`; runner skips articles/mail on loss | all green                                                                                  |
| T2 Concurrency (alert session) | Create test session, recipient = test address only, 1 keyword. Fire`run-now` **twice in parallel**                                                                        | exactly 1 run row, 20 (≤20) article rows, 20 distinct ordinals,**1 email** received |
| T3 Lock                        | Same as T2 with 3 parallel calls                                                                                                                                                  | 2 calls return immediately (lock busy); 1 email                                            |
| T4 Scheduler off               | Container with`SUMMARIZER_SCHEDULERS_ENABLED=false`                                                                                                                             | log shows "schedulers disabled"; no ticks; API still serves                                |
| T5 Digest                      | Test account's digest`to_emails` = test address; trigger "send now" twice in parallel                                                                                           | 1 history entry`sent`, 1 email                                                           |
| T6 S2 alert                    | Temp-recipient rule = test address;`POST /api/s2/alerts/test`                                                                                                                   | 1 email; two parallel pollers fire once                                                    |
| T7 Quota handling              | Monkeypatch SMTP to raise`550 5.4.5`                                                                                                                                            | delivery`failed`/kind=quota, breaker open, run `partial`, retried later                |
| T8 Index                       | After D+C, insert duplicate`(run_id, ordinal)` in a rolled-back txn                                                                                                             | unique violation                                                                           |

Cleanup after tests: delete the test session, digest settings, and S2 rule; keep run rows for audit
or delete them by id.

---

## 6. Checklist

- [x] A — scheduler switch (`SUMMARIZER_SCHEDULERS_ENABLED`) + local container off
- [ ] A — one primary chosen; others switched off  *(ops — other deployments)*
- [x] B — race loser exits, advisory lock, article insert refuses a second set
- [x] E — digest once per user/day (advisory lock + already-ran check)
- [x] F — S2 poller lock + CAS watermark
- [~] D — **not run** (no deletes, per instruction); duplicates filtered on read instead
- [~] C — **not run** (would need D); insert-side guard added instead
- [x] G — SMTP error classes, quota pause, delivery retry (no schema change), UI text
- [x] H — real error + back-off
- [x] I — headline de-dup
- [ ] J — SMTP capacity decision; rotate app password  *(ops)*

---

## 7. Additional bugs found in code review (7 Oct)

Read-only review of Report Generator, Daily Digest and Alert Sessions (no files changed, no mail
sent, no DB writes). Items marked ✔ were re-checked against code/data before listing.
Status: **not fixed — awaiting approval**, same as sections 3–6.

### 7.1 Cross-cutting: IST vs UTC day boundaries  — HIGH ✔

GDELT `dateadded` / `mentiontimedate` and most datelines are **UTC**, but the callers pass
**IST** calendar dates, and the trusted-source prefilter uses a naive `T00:00:00` (read as UTC)
while `published_at` is stored with `+05:30`.

| Where                                                                                                  | Effect                                                                                                                                                                                                                                                    |
| ------------------------------------------------------------------------------------------------------ | --------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| Daily Digest`scheduler.py:55,72` — `date.today()` (IST) → `search_and_summarize(today, today)` | 07:00 IST digest searches a UTC day that began 1.5 h ago — misses all of yesterday's news; a 00:30 IST digest searches a UTC day that hasn't started (always`no_results`). User's own `timezone` never used.                                         |
| Alert Sessions`alert_session_runner.py:165-166` — `window_start.date()` in session tz             | IST window 00:00–06:00 = 18:30Z–00:30Z, but`date_from` is the IST date → 5.5 of 6 h filtered out before the window filter. DB: 0 articles ever kept from the 18:30Z–24:00Z slice; sessions 15 and 36 get `no_results` for every 00:00 IST window. |
| Report Generator`summarizer_service.py:507,564-565,260,705`                                          | Single-date D misses trusted articles published 00:00–05:30 IST on D (2026-08-15: 452 vs 466 docs); GDELT mentions 18:30–24:00 UTC attributed to the wrong IST day.                                                                                     |

**Fix:** one helper that turns a tz-aware `[start, end)` into the UTC search range; Digest uses
"previous 24 h (or yesterday) in the user's timezone"; Alert Sessions pass
`window_start.astimezone(UTC)` / `window_end.astimezone(UTC)`; OpenSearch range gets
`"time_zone": "+05:30"` (or explicit offsets).

### 7.2 Report Generator / Summarizer

| #     | Sev       | Where                                         | Defect → failure                                                                                                                                                                                                                                                                                                                                                                       | Fix                                                                                                                                      |
| ----- | --------- | --------------------------------------------- | --------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- | ---------------------------------------------------------------------------------------------------------------------------------------- |
| R1 ✔ | HIGH      | `summarizer_service.py:649, 447, 1156-1157` | Alias`full-articles` spans `-000001` (7.77 M) **and** `-000002` (2.00 M); many docs exist in both with the same `_id`. `terms` lookup with `size=len(batch)` returns ~half the ids → **Complete Data "All Sources" silently drops ~50 %** and shows some twice; `matched_keywords` = `["Pakistan","Pakistan"]`; candidate pool of 300 is effectively ~150. | De-dup hits by`_id`/url; paginate lookups to the hit total; append a term once. Long-term: remove the overlap between the two indices. |
| R2 ✔ | MED       | `schemas/summarizer.py:39-63`               | `SummarizeEventOut` / `SummarizeSourceOut` lack `published_time`; Pydantic drops it, so the UI's published badge / IST time never renders.                                                                                                                                                                                                                                        | Add`published_time: str \| None = None` to both.                                                                                        |
| R3    | MED-HIGH  | `emailer.py:72-74` + `/send-report`       | Summary HTML not escaped and comes verbatim from the client → any signed-in user can send arbitrary HTML/links from the org mailbox to up to 25 addresses (phishing); LLM-echoed HTML also passes.                                                                                                                                                                                     | `html.escape` before markdown or sanitize (bleach/nh3); send by server-held report id.                                                 |
| R4    | MED       | `summarizer_service.py:1223`                | `_complete_url_appendix` uncaught → OpenSearch timeout in Complete mode = HTTP 500, whole report lost.                                                                                                                                                                                                                                                                               | Catch, log, return partial with`all_sources_complete=False`.                                                                           |
| R5    | LOW-MED   | `ReportGenerator.jsx:403`                   | Enter key bypasses the`loading` guard → two concurrent LLM requests; the later one overwrites the result.                                                                                                                                                                                                                                                                            | `if (loading) return` + AbortController/request id.                                                                                    |
| R6    | LOW       | `summarizer_service.py:205-224`             | Dateline regex accepts impossible dates ("Feb 30") and "may 5" from prose; year-less dates can land in the future.                                                                                                                                                                                                                                                                      | Validate with`date()`, case-sensitive month, roll back a year if future.                                                               |
| R7    | LOW       | `summarizer_service.py:1038`                | Keyword`" , ,"` becomes a junk search term.                                                                                                                                                                                                                                                                                                                                           | Return`[]` → 400.                                                                                                                     |
| R8    | PLAUSIBLE | `summarizer_service.py:873, 881`            | One blank candidate text fails the whole rerank batch → falls back to mixed BM25/vector scores without the relevance floor; shared`requests.Session` across threads.                                                                                                                                                                                                                 | Drop blank texts before rerank; per-thread session.                                                                                      |

### 7.3 Daily Digest

| #     | Sev       | Where                                                                                                                      | Defect → failure                                                                                                                                                                                                                       | Fix                                                                      |
| ----- | --------- | -------------------------------------------------------------------------------------------------------------------------- | --------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- | ------------------------------------------------------------------------ |
| D1 ✔ | HIGH      | `schemas/digest.py` (no tz validator), `routers/digest.py:56-57`, `scheduler.py:117-121`, `unified_api.py:203-206` | Free-text timezone ("IST", "asia/kolkata") is**saved first**, then `reschedule()` raises → 500 but bad row stored. On next restart `scheduler.start()` raises inside the lifespan → **whole platform fails to boot**. | Validate with`ZoneInfo` in schema; try/except per user in `start()`. |
| D2    | MED       | `DailyDigest.jsx:124-134`                                                                                                | Prune effect runs before`/digest/filters` loads → saved event codes pruned to `[]`; next Save wipes them (users with 1, 3, 174 codes exposed).                                                                                     | Prune only after filters loaded.                                         |
| D3    | MED       | `scheduler.py:114`                                                                                                       | DB error while loading settings at startup propagates → platform won't start if NEWS_PG is down.                                                                                                                                       | try/except, start empty, schedule lazily.                                |
| D4    | PLAUSIBLE | `scheduler.py:118-124`                                                                                                   | No`misfire_grace_time`/`coalesce` (default 1 s) → digest silently skipped if loop is busy at fire time; no history row.                                                                                                            | `misfire_grace_time=3600, coalesce=True`.                              |
| D5    | LOW       | `emailer.py:72-74`                                                                                                       | Same unescaped-summary issue as R3.                                                                                                                                                                                                     | Same fix.                                                                |
| D6    | LOW       | `routers/digest.py:56-58`                                                                                                | Save + reschedule not atomic → UI says "Failed to save" while settings are stored.                                                                                                                                                     | Validate first; catch reschedule errors.                                 |

Checked OK: per-user isolation, history capped at 90, `send_time` validation, recipient regex,
no header injection.

### 7.4 Alert Sessions

| #     | Sev       | Where                                                                                      | Defect → failure                                                                                                                                                                                                                                                                                     | Fix                                                                                   |
| ----- | --------- | ------------------------------------------------------------------------------------------ | ----------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- | ------------------------------------------------------------------------------------- |
| A1 ✔ | HIGH      | runner`:165-166`                                                                         | IST/UTC day mismatch — see 7.1.                                                                                                                                                                                                                                                                      | See 7.1.                                                                              |
| A2    | HIGH      | runner`:146`, `summarizer_service.py:1255-1263`                                        | LLM summary is written over the**unfiltered day pool** (top 15) and kept when ≥1 article survives → email narrative describes out-of-window articles; its "(see #N)" refs don't match the listed articles (28 of last 200 runs cite #N > article_count, e.g. run 781: 2 articles, cites #12). | Filter to window first, then summarize only kept events.                              |
| A3    | HIGH      | `schemas/alert_sessions.py:56,98`, `scheduler.py:83`, `routers/alert_sessions.py:69` | Invalid timezone accepted → create returns 500 after commit; afterwards`GET /alert-sessions` 500s for that user (UI shows "No alert sessions yet", can't edit/delete); ticker logs an exception every 5 min.                                                                                       | `ZoneInfo` validator on In and Patch.                                               |
| A4    | MED       | runner`:180-188`                                                                         | Topic attribution = first plain-substring match in unordered dict; "terror" in 4 topics; "pok" matches "spoke" → wrong`matched_topic_code` (1,295 `TER_POK_JK` tags incl. Nigeria/Australia stories).                                                                                            | Word-boundary match, score by # distinct keywords, deterministic ties.                |
| A5    | MED       | runner`:295-319`                                                                         | Resuming a paused session (or Run Now on paused) back-fills**every** missed window in one tick, one email each (6 h session paused a week → ~28 emails per recipient), blocking other sessions meanwhile.                                                                                      | Reset watermark to current boundary on paused→active, or cap catch-up.               |
| A6    | MED       | `schemas/alert_sessions.py:93-125`, router `:150`                                      | Explicit`null` survives `exclude_unset`: `recipients: null` deletes all recipients (runs "sent" to nobody); `name/timezone/mode: null` → 500; `{"interval_hours": 6}` on a custom-times session violates the schedule CHECK → 500.                                                        | Reject nulls for non-nullable fields; null the other schedule field when one is sent. |
| A7    | LOW       | `AlertSessions.jsx:115-119`                                                              | Run history doesn't refresh after Run Now / Pause / Edit.                                                                                                                                                                                                                                             | `refreshKey` / key on `last_run.id`.                                              |
| A8    | LOW       | runner`:140`                                                                             | "N articles" silently capped at 20.                                                                                                                                                                                                                                                                   | Store pre-cap count or show "20+".                                                    |
| A9    | LOW       | `emailer.py:299`, UI `formatIST`                                                       | Times always shown in IST, not the session's timezone.                                                                                                                                                                                                                                                | Format in session tz.                                                                 |
| A10   | LOW       | `routers/alert_sessions.py:60-63`                                                        | "Current window" shows the last run's window, not the in-progress one.                                                                                                                                                                                                                                | Compute from grid.                                                                    |
| A11   | PLAUSIBLE | runner`:45`                                                                              | 200-candidate cap over 1–2 whole days can crowd out in-window articles on busy days.                                                                                                                                                                                                                 | Push window into search or scale cap.                                                 |
| A12   | PLAUSIBLE | `_parse_published_time`                                                                  | Date-only timestamps treated as 00:00Z and placed in a window (306 stored articles at exactly 00:00:00Z).                                                                                                                                                                                             | Exclude values without a time part.                                                   |

Checked OK: ownership/authz on every `/{id}` route and run lookup.

Note: `backend/tests/` is not copied into the Docker image, so
`docker compose exec backend pytest tests/…` (as CLAUDE.md suggests) fails with "file not found".

### 7.5 Suggested priority

1. **7.1 timezone fix** (D-digest, A1, Report) — biggest silent data loss.
2. **D1 / A3 timezone validation** — one typo can take the platform down / lock a user out.
3. **R1 duplicate-index handling**, **A2 summary/window mismatch**, **R2 published_time**.
4. **R3/D5 HTML escaping**, **A6 null handling**, **A5 resume flood**, **D2 filter wipe**.
5. The LOW items.

### 7.6 Checklist

- [x] 7.1 UTC/IST window helper used by Digest, Alert Sessions, Report
- [x] D1 + A3 timezone validation; D3 startup resilience
- [x] R1 alias duplicates; R2 published_time; R4 complete-mode errors
- [x] A2 summarize after window filter
- [x] R3/D5 escape summary HTML
- [x] A4 topic attribution; A5 resume back-fill; A6 null/partial PATCH
- [x] D2 event-code prune; D4 misfire grace; D6 save atomicity
- [x] R5–R8, A7–A10 · [ ] A11 (candidate cap) · [~] A12 (date-only times now excluded via `require_time`)
- [x] Copy `tests/` into image — local `Dockerfile.local` only


---

## 8. Implementation status (applied 7 Oct 2026)

All changes are in the working tree of this checkout (branch `Dev`, **not committed**), built
into the local `topicmodel-*` containers only.

### 8.1 Files changed

| File | Fixes |
|---|---|
| `backend/summarizer_backend/main.py` | A (`SUMMARIZER_SCHEDULERS_ENABLED`), D3 (scheduler start failures don't stop the platform) |
| `backend/summarizer_backend/services/summarizer_service.py` | 7.1 (`_DAY_TZ`, IST day bounds for GDELT/OpenSearch, all date signals converted to IST), R1 (alias copies: lookups sized ×`_ALIAS_COPIES`, de-dup by id/url, terms recorded once), `time_window`/`require_time` (A2), R4, R6, R7, R8 (blank docs, thread-local HTTP session), H1, I (`_dedup_by_headline`) |
| `backend/summarizer_backend/services/alert_session_runner.py` | B (lock, loser exits), 7.1/A1 dates, A2, A4, A5 (paused Run Now = latest window only), catch-up cap (4/tick), H2 back-off, G3 delivery retry, quota stop, A8 `matched_total`, A9 tz in mail |
| `backend/summarizer_backend/services/alert_session_store.py` | `create_run → (run, created)`, `session_lock`, insert refuses a 2nd article set, **DISTINCT ON read de-dup**, back-off/retry queries |
| `backend/summarizer_backend/routers/alert_sessions.py` | A5 (resume resets watermark), A6 (schedule switch, null handling), A10 (in-progress window), safe `next_run` |
| `backend/summarizer_backend/schemas/alert_sessions.py` | A3 timezone validation, A6 explicit-null rejection |
| `backend/summarizer_backend/services/scheduler.py` | E (lock + already-ran), 7.1 (last 24 h in user tz), D3/D1 per-user try, D4 misfire grace |
| `backend/summarizer_backend/services/digest_store.py` | `digest_lock`, `already_ran` |
| `backend/summarizer_backend/routers/digest.py`, `schemas/digest.py` | D6, D1 |
| `backend/summarizer_backend/routers/summarizer.py`, `schemas/summarizer.py` | R7 (400 on empty keyword), R2 `published_time` |
| `backend/summarizer_backend/services/emailer.py` | R3/D5 escaping, G1 error kinds, G2 quota pause / auth log, A9 tz |
| `backend/s2grid_backend/service.py` | F (poller advisory lock + compare-and-set watermark) |
| `src/pages/Summarizer/AlertSessions.jsx` | A7 refresh, A8 "N of M", A9 tz display, G4 plain-language errors, stable keys |
| `src/pages/Summarizer/DailyDigest.jsx` | D2 |
| `src/pages/Summarizer/ReportGenerator.jsx` | R5 |
| `backend/tests/test_alert_sessions.py`, `backend/tests/test_summarizer_fixes.py` (new) | regression tests |
| `docker-compose.override.yml`, `backend/Dockerfile.local` (local only) | schedulers off locally, tests in image |

New environment knobs (all optional, defaults shown): `SUMMARIZER_SCHEDULERS_ENABLED=true`,
`SUMMARIZER_DAY_TZ=Asia/Kolkata`, `SUMMARIZER_ALIAS_COPIES=4`, `SMTP_QUOTA_PAUSE_MINUTES=60`,
`ALERT_SESSION_MAX_WINDOWS_PER_TICK=4`, `ALERT_DELIVERY_RETRY_HOURS=6`,
`ALERT_DELIVERY_RETRY_GAP_MINUTES=30`.

**No schema changes.** No migration, no `ALTER`, no `DELETE`. Advisory locks are session-scoped
and leave no trace in the database.

### 8.2 Behaviour changes to be aware of

- **Daily Digest** now covers the **24 hours before it fires** (was: the calendar day so far).
- **Alert summaries** are written only from the articles in the window (one LLM call over fewer
  articles); windows with only untimed articles are `no_results`.
- **Failed windows** retry after 5, 10, 20, 40, 60 … min instead of every 5 min.
- **Paused session → Active** starts from the current window (missed windows are not back-filled);
  **Run Now on a paused session** processes only the latest completed window.
- **Failed deliveries** of a `partial` run are retried every 30 min for 6 h; the run flips to
  `sent` once all succeed.
- After a Gmail `5.4.5` daily-limit error the process stops sending mail for 60 min.

### 8.3 Verification

| Check | Result |
|---|---|
| Offline: `test_alert_sessions.py` + new `test_summarizer_fixes.py` | **68 passed** |
| Full backend suite (repo mounted) | 1717 passed, 11 failed — **identical 11 failures on the unmodified `HEAD`** (layout/Docker-config tests unrelated to these changes) |
| Frontend `vite build` | ✓ |
| Live, read-only: run 1526 via `get_run` | 20 distinct articles returned (180 rows still stored, untouched) |
| Live: Report Generator, "Kashmir, Pakistan", 2026-10-06, complete mode | 20 events, all with `published_time` in the API response; no doubled keywords; no duplicate headlines; all datelines in range |
| Live race (T2/T3): test session #46, recipient **only** `sharanraj3012@gmail.com`, 3 concurrent runners | 2 skipped on the lock, **1 run, 16 articles / 16 distinct, 1 email delivered**; session then soft-deleted (`status='deleted'`) |
| Not run live | Daily Digest (would need editing a real user's digest settings) and S2 alerts (would need a new alert rule) — covered by unit tests only |

### 8.4 Still to do (outside this checkout)

1. Commit / review, then deploy to **every** deployment sharing these databases — until then the
   other hosts keep producing duplicates and extra mail.
2. Choose one primary deployment per database for the schedulers (or rely on the locks once all
   are upgraded).
3. SMTP capacity (Fix J) and rotate the app password behind the `535` errors.
4. A11 (200-candidate cap on busy days) — not changed.

---

## 9. Complete Data mode — relevance fix (applied 7 Oct 2026)

### 9.1 Problems found (live data: "protest, fight, war, saudi arabia, houthis, yemen", 2026-10-06)

| # | Problem | Evidence |
|---|---|---|
| C1 | "All Sources" was a **plain substring scan** of title+content with **no relevance check** | 26,053 sources for one day |
| C2 | Substring, not whole-word: "war" ⊂ award/toward/software, "fight" ⊂ Street Fighter | 17,982 of 26,053 (69 %) matched only inside another word |
| C3 | Daily Digest's GDELT country/root/event filters were **ignored** for All Sources | digest with root code 19 still listed all 26,053 |
| C4 | No per-article date check (curated list has one) | — |
| C5 | Reranker 512-token limit: 1,000 chars of CJK text ≈ 680 tokens → HTTP 400 for the **whole batch** → search silently fell back to unscored BM25 with **no relevance floor** (affects Limited Data and alerts too) | live log: alert run, 7 Oct 12:16 & 12:25, `reranker call failed` |
| C6 | Syndicated copies of one story listed several times | "Saudi-backed Yemeni forces expel Houthis" ×3 |

### 9.2 Fix (`summarizer_service._complete_relevant_sources`, replaces `_complete_url_appendix`)

1. Keyword match done by OpenSearch `match_phrase` on title/content (word boundaries by the
   index analyzer); each term is a named query so the matched terms are known exactly.
2. Same GDELT metadata filters as the curated search.
3. Same date resolution/range check as the curated results (and the time window when given).
4. Every candidate reranked against the term(s) it matched (4 parallel workers); kept only if
   score ≥ **`SUMMARIZER_COMPLETE_MIN_SCORE` (default 0.30)**. Chosen from live score bands:
   0.05–0.2 mostly off-topic, 0.2–0.3 mixed, ≥ 0.3 consistently on-topic. The curated top-N keeps
   its 0.05 floor (it only shows the best N).
5. Syndicated copies collapsed; sorted most relevant first; each source carries its `score`.
6. Candidate cap `SUMMARIZER_COMPLETE_MAX_CANDIDATES` (default 3000, highest BM25 first);
   when hit, or when the reranker is unavailable, `all_sources_complete=false` and the UI says
   the list is partial.
7. Reranker robustness (both modes): CJK-heavy text capped at ~333 chars; a 400 splits the
   batch and retries the offending document at half length instead of failing everything;
   other failures (service down) are not retried.

UI wording in Report Generator / Daily Digest updated ("every relevant source …", partial-list
note). `SummarizeSourceOut` gains `score`.

### 9.3 Results (live, same query/day)

| | Before | After |
|---|---|---|
| Report Generator (no filters) | 26,053 sources, 69 % substring-only | **556** sources, all score ≥ 0.30, flagged partial (8,042 whole-word matches > 3,000 cap); 135 s |
| Daily Digest style (root 19) | 26,053 (filter ignored) | **64** sources, complete; 49 s |
| Top-20 curated events contained in All Sources | — | 20 / 20 |

Tests: +5 in `test_summarizer_fixes.py` (73 in the two summarizer files); full suite 1722 passed,
same 11 pre-existing failures.

### 9.4 Notes

- For broad keywords without filters the candidate cap is reached; raise
  `SUMMARIZER_COMPLETE_MAX_CANDIDATES` for completeness at the cost of time (~20 s per 1,000
  candidates on the current reranker).
- Alert Sessions don't expose Complete Data in the UI and don't email All Sources; unchanged.

---

## 10. Scheduling fixes, full-coverage summaries, single data mode (7 Oct 2026, night)

| Change | Detail |
|---|---|
| Daily Digest scheduler | One in-memory cron job per user (set at process start; a Save only rescheduled the process that served it) → replaced by a **1-minute ticker that reads settings from the DB**: due when the user's local send time has passed (≤ 6 h ago), not completed today, ≤ 3 failed attempts spaced 15 min. Lock + once-a-day check prevent duplicates. |
| Alert Session first window | Anchored **at creation** (router) / to `created_at` (runner fallback) instead of to whichever process's tick first saw the session (a tick 14 s after the alert time skipped the window). |
| Send Test Now | Runs immediately regardless of time / Enabled / already-sent; clear **409 "already being generated"** instead of a 500 when the lock is held; texts say "last 24 hours". |
| Summary coverage | The LLM used to see only the first **15** articles (25 for Report depth). Now it is written over **every** article scoring ≥ `SUMMARIZER_COMPLETE_MIN_SCORE` (0.30) from the curated pool **and** the full relevance-checked inventory (max `SUMMARIZER_SUMMARY_MAX_ARTICLES` = 600), snippets shortened to fit `SUMMARIZER_SUMMARY_PROMPT_CHARS` (150 k). Response gains `summary_sources` (citation numbering: #1–#20 = cards, then the rest). |
| Limited / Complete Data | **Removed** from Report Generator and Daily Digest UI; backend ignores `mode` (field still accepted). The full relevance pass always runs. "All Sources" replaced by **"Also covered by the summary (#21–#N)"** in page, PDF and email, so every `#N` citation resolves. |
| Alert run view | Shows the **summary** (markdown, `#N` citations jump to the article) with the article list behind a toggle; runs store every covered article. Alert and digest emails list the extra covered articles. |

Live check (2026-10-06, "protest, fight, war, saudi arabia, houthis, yemen"): Report Generator
summarized **561** articles (129 s; 235 citations up to #560, none dangling); digest-style with
root code 19: **64** articles, all ≥ 0.309. Tests: 1730 passed, the same 11 pre-existing failures.

---

## 11. Rollout — status 8 Oct 2026 and steps for the remaining servers

### Root cause of "2 alert mails at once" / "no digest at my time" (8 Oct)

Five deployments share the production databases. The fixes were only on 8301 (sending off);
the four deployments doing all scheduled sending ran the old code:
- **Alerts:** two old servers processed the same window concurrently; the race loser
  re-sent (run 1598: 40 article rows for 20 articles → 2 mails; overnight run 1589: 80 → 4).
- **Digest:** old servers hold each user's send time in memory from their last restart;
  saving a new time never reaches them (they still had 16:50 for a 10:54 setting).

### Current state

| Deployment | Code | Digest/alert sending |
|---|---|---|
| 10.10.180.241:8301 (`topicmodel-*`) | **fixed** (`fix/alerts-digest-mail`) | **on** (S2 alerts off) |
| 10.10.180.241:3003 / :8320 (`/data/shreya`, `adsb-test-*`) | **fixed** (local branch `fix/alerts-digest-mail` on top of `c4542dd`; backend + frontend rebuilt, ingestor untouched) | on |
| 10.10.180.48:8300 | old | on — **must be upgraded or stopped** |
| 10.10.183.16:8300 | old | on — **must be upgraded or stopped** |
| 192.168.200.26:8300 | old | on — **must be upgraded or stopped** (future home: 192.168.200.26:8301) |

Verified after the switch: digest for user 43 (10:54, overdue) sent **once** at 11:17 by one
fixed server; the other fixed server skipped it (lock / once-a-day check).

Until the three remote servers are upgraded, they can still send duplicate alerts and digests
at their old in-memory times. Fixed servers never send as a race loser.

### Steps for each remaining server (10.10.180.48, 10.10.183.16, 192.168.200.26)

1. Get the code: `git fetch https://github.com/sharanraj369/Fotress_SNSF.git fix/alerts-digest-mail`
   and merge/cherry-pick commit `58fcf67` onto that server's branch (it applies cleanly on
   `c4542dd`, the `shreyapaniyoor` fork's Dev head).
2. Rebuild **backend and frontend** (`docker compose ... build backend frontend` then
   `up -d --no-deps backend frontend`). The backend Dockerfile on `Dev` clones the private
   `VCoder4646/yukta-Dev`; the build needs a `GITHUB_TOKEN` with access to it (or the
   vendored-yukta Dockerfile from `c4542dd`).
3. Decide who sends. Several fixed servers sending is safe (locks); to keep a single sender set
   `SUMMARIZER_SCHEDULERS_ENABLED=false` (and `S2_ALERTS_ENABLED=false` if not the S2 sender)
   in that server's compose `environment:`.
4. Verify: `curl http://<host>:8300/openapi.json | grep -c summary_sources` → non-zero means
   fixed code. No server should return 0.
5. For the move to **192.168.200.26:8301**: replace (not add beside) the old backend there;
   use distinct `container_name`s/subnet/Phoenix volume if other stacks exist on that host.

### Verification once all servers are fixed (test address only: sharanraj3012@gmail.com)
- Alert with Run now → one mail; `SELECT count(*), count(DISTINCT ordinal) FROM
  alert_session_run_articles WHERE run_id=<id>` → equal.
- Change digest time → sent once at the new time; one `digest_history` row for the day.

---

## 12. Alert timing: no hidden 12 AM alert, on-time sends, Run now (8 Oct 2026)

**Audit (36 h, 44 runs):** 18 windows ended at 00:00 although no user set 00:00; send delay
median 5.4 min, max 59 min; 0 stored articles outside their window (timestamp filtering OK).

| Root cause | Fix (commit `5191aa4`) |
|---|---|
| `session_times_minutes()` added a hidden 00:00 boundary to every custom-time session → unset 12 AM mails | Only the user's times; each window = previous set time → this set time (one daily time ⇒ last 24 h). Preset intervals unchanged. |
| Tickers every 5 min, sessions one after another (1–2 min each) | Both tickers every 60 s; due sessions/digests run in a 4-worker pool with an in-flight guard |
| Run now moved the schedule | Run now = extra instant mail (last scheduled alert → now), `trigger=run_now`, watermark untouched; scheduled alert still sends its full window. UI badge + message |

**Live check (session #50, test address only):** Run now 11:48:54 → instant mail (2 articles);
scheduled 11:52 alert sent 11:52:52 (52 s late) by one fixed server, the other skipped (lock);
90/90 article rows, no duplicate after 5 min. An **old remote server** also sent a
`yesterday 11:52 → 00:00` window at 11:49 (hidden-midnight logic, no `trigger` tag) — the
remaining 12 AM-style mails come only from the three servers still on old code (§11).

### 12.1 Windows come from the set times only (commit `d723955`)

| Situation | Window |
|---|---|
| One set time | previous 24 h (yesterday T → today T) |
| Several set times | previous set time → this set time |
| Session edited / delayed / after a Run now | still from the (current) set times — the last-run watermark only decides which set times are due |
| Run now | one set time: previous 24 h → click; several: most recent set time → click |

Example that prompted it: #51 edited 12:05 → 12:36 produced a 12:05 → 12:36 window (31 min, 0
articles); now 12:36 covers yesterday 12:36 → today 12:36. Live: Run now on #51 → 24 h, 7
articles, mailed once to the test address.

Known data limitation: GDELT timestamps arrive ~2.5 h behind (newest 10:15 at 12:42). Articles
whose publish time is in the last ~2.5 h before an alert are usually not in the database yet
and fall into a window that has already closed.

---

## 13. BERT v4 taxonomy picker (commit `2c85952`, 8 Oct 2026)

- **Taxonomy:** `data/taxonomy_v4/bert_semantic_hierarchy_v4.md` (Part 1 only; Part 2 actors
  excluded by request) → 10 domains / 38 topics / 105 categories / 297 sub-topics, served by
  `GET /api/summarizer/taxonomy`. Keywords per sub-topic in `subtopic_keywords.json`
  (LLM-generated with `python -m summarizer_backend.scripts.generate_v4_keywords`; edit freely).
- **Selection:** any level (Domain/Topic/Category/Sub-Topic) selects all sub-topics beneath it;
  shared `TaxonomyPicker` (tri-state cascade, whole-row click, filter, chips, search-term
  preview) on Report Generator, Daily Digest and Alert Sessions. Old 11-topic selections keep
  working for existing alert sessions ("Earlier taxonomy").
- **Search:** each sub-topic → BM25 over its keywords + dense/ANN over its sentence, reranked
  against the sentence; queries and reranking run in parallel. Live: one category (6 sub-topics)
  54 s, a whole domain (37) 149 s; dense search added up to 94 articles BM25 missed.
- **Storage (additive):** table `alert_session_taxonomy_v4`, column `digest_settings.taxonomy_codes`.
- **Bug found and fixed:** any window spanning two IST days (every Daily Digest, every 24 h alert,
  multi-day reports) produced > 60k candidate ids, which silently disabled the date filter →
  0–2 results. Now scoped to the exact window and searched in chunks (digest test: 0 → 20).
- **Digest timing:** a scheduled digest covers the 24 h ending at its send time.
- **Verified live (test address only):** Report Generator taxonomy-only search (20 cards / 21
  summarized); Daily Digest Send Test Now → sent, 20 articles; Alert session (#52, taxonomy only)
  Run now → sent, 99 articles covered, then soft-deleted. Tests: 1751 passed, the 11 known
  baseline failures. Deployed to 8301 and /data/shreya.
- **Left in place:** test user 14's digest settings (taxonomy D05.T01, **disabled**, recipient
  sharanraj3012@gmail.com) — never sent on a schedule.

---

## 14. Country focus (commit `dc90833`, 8 Oct 2026)

- **Selector:** `CountryPicker` on Report Generator, Daily Digest and Alert Sessions — type to get
  suggestions (name or code), Enter/click to add, chips with ×. Countries from
  `GET /api/summarizer/countries` (GDELT `geo_dim`, 248 after dropping junk rows). Replaces the
  Digest's old country checklist (saved `countries` carry over).
- **Rule (user's choice: fold the country into the search):** every query (typed keyword or
  taxonomy sub-topic) runs once per selected country — BM25 on keywords + country name,
  dense/ANN and rerank on "<topic> in <country>"; the full relevance pass needs topic AND
  country phrases; a final guard keeps only articles that name the country (whole word) or whose
  GDELT event location is that country. **No country selected → no country focus** (all countries).
- Sub-topic cap = 120 ÷ number of countries, so total searches stay bounded.
- Storage (additive): `alert_session_countries`; Digest reuses `digest_settings.countries`
  (now a search focus, no longer the GDELT action-country metadata filter).
- **Live (D05.T01, 7 Oct):** no country → 21 articles, 4 about Pakistan; Pakistan → 14, all about
  Pakistan; Pakistan + India → 20 across both. Digest Send Test Now (Pakistan) → sent, 16;
  Alert Run now (Pakistan) → sent, 16 (test session #53 soft-deleted). Tests: 1756 passed,
  11 known baseline failures. Deployed to 8301 and /data/shreya.

---

## 15. Report validation → precision, coverage and PDF fixes (commit `c5a7e26`, 8 Oct 2026)

Validated `event-summary-taxonomy-d05-d06-countries-pk-ch-in.pdf` (D05+D06, Pakistan/China/India,
8 Oct). Correct: header, country rule, summary faithful to sources (spot-checked), citations,
links. Wrong:
- **~9 of 20 sources off-topic** (Transcendental Meditation, IndiGo lightning, Modi "25 years of
  leadership", Global Pandemic Agreement, a machine-tool trade show…). Cause: the cross-encoder
  reranker scored them 0.88–0.98 on shared words ("war"↔nuclear test, "crash"↔military accident).
- **D06 mostly not searched**: 50 sub-topics × 3 countries > 120 searches → only 3 of 13 D06.
- **PDF**: raw `**`/`###`, header cut off, codes instead of names, no trimmed-topics note.

Fixes:
1. **LLM relevance check** (`_llm_verify`) for taxonomy searches: top 150 candidates classified
   ("does it report one of the selected event types in the selected countries?"); only confirmed
   articles listed and summarized. Reranker only orders taxonomy candidates (its floor cut all but
   11 of 2,634); floor kept for keyword searches and as fallback if the LLM is down.
2. **One search per sub-topic with all countries folded in** → no trimming of large selections.
3. **PDF**: Markdown rendered, header wrapped, `query_label` names, trimmed-topics note.

Same report after the fixes: LLM pool 150 → **43 confirmed relevant** (Mecca pact / Pakistan
troops in Saudi Arabia, India–Canada and India–Côte d'Ivoire defence ties, MQ-9B, IAF
modernisation, Pakistan–Belarus, Kashmir dispute…); the off-topic items are dropped; ~2 min.
