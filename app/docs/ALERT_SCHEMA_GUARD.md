# Alert schema guard: one mail, whatever else runs against the database

**Problem.** Several deployments share the same databases (the live app, teammates' test stacks, other servers). Older
code has no cross-process lock and builds different windows, so one alert / digest / S2 alert is mailed once per copy
(seen on alert session #57: five mails)

**Build note:** `schema_guard.py` and `scripts/` are COPY'd by both backend Dockerfiles. A first live deploy without them crashed the backend on `import schema_guard` (rolled back within minutes); the image is now smoke-tested (`import unified_api, schema_guard, the stores`) before it replaces the live container.. No code in this repository can change what an older copy does, and nothing in a
database can stop a process from sending, **except making its first query fail**.

**What this adds** (`backend/schema_guard.py`, used by the summarizer stores, `s2grid_backend/service.py` and the script):

| System | Table (database) | Column the schedulers read first | Renamed to | Mail flag (checked after the report exists, before it is sent) |
|---|---|---|---|---|
| Alert sessions | `alert_sessions` (shaktidb_news) | `last_window_end` | `window_watermark` | `alert_session_runs.mail_claimed_at / mail_claimed_by` |
| Daily digest | `digest_settings` (shaktidb_news) | `send_time` | `send_at_local` | `digest_settings.send_claimed_for / send_claimed_at` |
| S2 grid alerts (thematic) | `alerts.poller_state` (gdelt) | `last_checked_bucket` | `watermark_bucket` | `alerts.log.mail_claimed_at` |

* The code in this repository reads **either** name (it asks the database which one exists, cached for 15 s, and retries
  once if a rename lands mid-request) and always exposes the old names to the rest of the program. It works before and
  after the rename.
* After the rename, code that does not know the new names fails on its first query ("column does not exist"), before it
  searches, generates or mails anything. It logs an error each tick and sends nothing.
* The flag is one atomic `UPDATE ... WHERE flag IS NULL`: exactly one process wins and sends. A failed digest send
  releases its claim so the retry logic still works; a digest claim left by a process that died is taken over after 20 min.
  Until the flag columns exist the claim helpers answer "yes", i.e. the earlier behaviour.
* The v4.1 taxonomy alerts (`alerts_v41` schema) are new and only this code uses them; they needed nothing.

**Cut-over. APPLIED on 2026-10-10 ~23:35 IST** (live backend `fotress_topicmodelling-backend` and the S2 test stack run the tolerant code; backups `alert_sessions_guard_backup_20261010`, `digest_settings_guard_backup_20261010`, `poller_state_guard_backup_20261010`; rollback image `fotress_topicmodelling-backend:pre-schema-guard-20261010`). Steps, for the record and for other servers:
1. Deploy this branch's code to **every deployment you keep**: the live containers (:8300/:8301), the S2 test stack. This
   step is what keeps them working after step 3.
2. Tell the owners of the deployments you do not keep (`adsb-test-backend` :8320, `summary-sm-backend` :8085, any server
   you cannot see): their alerts, digests and the Summarizer alert list stop working until they update.
3. `python backend/scripts/alert_schema_guard.py status`, then `apply --dry-run`, then
   `apply --yes --i-have-deployed-tolerant-code`. One transaction per database; copies of the three small control tables
   are kept as `<table>_guard_backup_<yyyymmdd>`; running it twice changes nothing.
4. Check: `status` shows the new names; the live container still sends; the other copies log
   `column "last_window_end" does not exist` and send nothing.

**Rollback** (older code works again at once): `python backend/scripts/alert_schema_guard.py rollback --yes`
(add `--drop-flags` to remove the flag columns too).

**Rehearsal on scratch copies** (never touches the real tables): `backend/scripts/alert_schema_guard_rehearsal.py`, run in
the backend image with the working tree mounted at `/app`: 35 checks (old names, apply, new names, claims, rollback, and
that the older queries really fail after the rename).
