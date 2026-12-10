# Porting guide — Summarizer / Alerts / Digest / S2 fixes (7–9 Oct 2026)

> **Note (2026-10-11):** the `porting/patches/*.patch` series this guide refers to was removed from the tree
> (stale copies of the code that drifted immediately). It is still available in git history at commit
> `c6158bc` (`git show c6158bc:porting/patches/<file>` or `git checkout c6158bc -- porting/patches`).


Everything changed in this work, written so the **same changes can be applied to another version
of this codebase** (another fork, branch or server checkout).

- Source: repo `sharanraj369/Fotress_SNSF`, branch **`fix/alerts-digest-mail`**, base **`Dev` @ `feb829d`**
- 15 commits, 37 files (backend `summarizer_backend`, `s2grid_backend`, `social_media_service`;
  frontend `src/pages/Summarizer`)
- Ready-made patch series: [`porting/patches/`](porting/patches/) (one file per commit, in order)
- Detailed root causes and live evidence: [`ALERT_AND_MAIL_FIXES.md`](ALERT_AND_MAIL_FIXES.md) §1–§15
- Everything done to the cloned folder **outside the commits** (local Docker setup, env files,
  extra files next to the repo): **§9**

---

## 1. How to apply to another version

### Option A — patch series (fastest; works when the target is close to `Dev`)
```bash
cd <target-checkout>
git switch -c fix/alerts-digest-mail
git am -3 /path/to/Fotress_SNSF/porting/patches/*.patch
#   on a conflict: fix the file(s) using §3 of this guide, `git add` them, `git am --continue`
#   to skip a commit you don't want (e.g. a docs-only one): `git am --skip`
```
Already done this way on `/data/shreya/Fotress_SNSF` (base `c4542dd`): every patch applied
cleanly; only the taxonomy `.md` came out with CRLF line endings (harmless — the parser strips lines).

### Targets on the newer `Dev` (9d92f9a or later)
The patches were made against `feb829d`. On the newer `Dev` they conflict in six files:
`routers/summarizer.py`, `services/summarizer_service.py`, `AlertSessions.jsx`, `DailyDigest.jsx`,
`ReportGenerator.jsx`, `apiConfig.js`. This branch already contains that merge (`8ab1354`), resolved
by **keeping this branch's version of all six** — so the simplest route is to take those six files
from `fix/alerts-digest-mail` as they are. Then:
- add `"jspdf": "^4.2.1"` back to `package.json` (`npm install jspdf@^4.2.1 --save`, *without*
  `--legacy-peer-deps`, or `react-is` drops out of the lockfile and the build fails) — the kept
  `ReportGenerator.jsx` exports the PDF with it, Dev switched to browser print;
- Dev's report **Cancel** button is ported into the kept files (commit after `8ab1354`): the
  router's `_run_cancellable` + `POST /summarize/{request_id}/cancel`, `cancel=` checkpoints in
  `search_and_summarize` (each query, rerank/verify/inventory batch, before/after the LLM call;
  `SummarizeCancelled` is re-raised past the broad `except`s of the full relevance pass and the
  LLM summary), and the Cancel button + elapsed timer in `ReportGenerator.jsx`. `request_id`
  falls back to `crypto.getRandomValues` because `crypto.randomUUID` is missing on plain-http LAN URLs;
- add `COPY translator_backend ./translator_backend` to any local Dockerfile copy (Dev added that package);
- Dev's unified chat is **off unless** `UNIFIED_CHAT_ENABLED=true` (+ `UNIFIED_CHAT_HYBRID_ENABLED=true`,
  `UNIFIED_CHAT_WORKERS=1`); Dev's Translator needs `TRANSLATE_GEMMA_BASE_URL`, `TRANSLATE_QWEN_BASE_URL`,
  `TRANSLATE_INDICTRANS_SERVICE_URL` (model servers) and `TD_DB_HOST/PORT/USER/PASSWORD/NAME` (posts feed)
  in `backend/.env` — take the values from the deployment that already runs it;
- add `COPY unified_chat ./unified_chat` to `backend/Dockerfile` (and any local copy): Dev's
  `unified_api.py` imports it but Dev's Dockerfile omits it, so the backend fails to start (`eeac7f9`).

### Option B — by hand (when the target has diverged)
Apply the change groups in §3 **in order** (later groups build on earlier ones). Each group lists
the problem, the exact behaviour to implement, the files/functions, schema and config, and how to
check it. Copy the three data files in §3.G verbatim.

### After applying (either option)
1. Rebuild **backend and frontend** images; restart. The app applies the additive schema changes
   (§4) on startup — nothing is dropped or deleted.
2. Run the checks in §7.
3. Decide which deployment sends scheduled mail (§6).

---

## 2. Commit map

| # | Commit | What | Group |
|---|---|---|---|
| 1 | `58fcf67` | Duplicate alert/digest mail, scheduling, summarizer relevance, 29 review fixes, social-chat 500 | A–F |
| 2 | `6d36fe1` | Docs: rollout status | — |
| 3 | `5191aa4` | Alerts only at set times; Run now extra mail; 1-min parallel ticks | D |
| 4 | `7065371` | Docs | — |
| 5 | `87bee2f` | Digest "already sent" relative to today's send time | C |
| 6 | `d723955` | Alert windows from the set times only | D |
| 7 | `fa25710` | Docs | — |
| 8 | `2c85952` | BERT v4 taxonomy picker + BM25/dense search; >60k-id date-filter bug | G |
| 9 | `89af32b` | Docs | — |
| 10 | `484d343` | Drop D00 "Non-relevant / Other" | G |
| 11 | `dc90833` | Country focus + type-to-search selector | H |
| 12 | `9b9957a` | Docs | — |
| 13 | `ecb66cc` | Remove per-source topic tags (UI) | I |
| 14 | `c5a7e26` | LLM relevance check, one search per sub-topic, readable PDF | F, I |
| 15 | `ca5fe32` | Docs | — |

---

## 3. Change groups

### A. Social chatbot HTTP 500 (`KeyError: 'session_id'`)
- **File:** `backend/social_media_service/modules/social/infrastructure/session_store.py`, `get_context()`.
- **Fix:** add `t.session_id` to the `SELECT` (the shared `_row_to_messages()` reads `r["session_id"]`).

### B. Duplicate mails & multi-deployment safety
Several deployments share one database; each ran every scheduler.
1. **Switch** `SUMMARIZER_SCHEDULERS_ENABLED` (default `true`) in `summarizer_backend/main.py`
   lifespan; scheduler start failures are caught (one bad row / DB down must not stop the
   platform booting). S2 keeps its existing `S2_ALERTS_ENABLED`.
2. **Alert sessions** (`alert_session_store.py`, `alert_session_runner.py`):
   - `session_lock(session_id)`: `pg_try_advisory_lock(7301, session_id)` on a dedicated connection
     around each session's processing; busy → skip (`RunInProgressError` → HTTP 409 for Run now).
   - `create_run()` returns `(run, created)`; on `UniqueViolation` → `(existing, False)`; the runner
     returns immediately when `created` is False (no articles, no mail). **This was the root cause
     of 2–9 duplicate mails and 40/80/180 article rows per run.**
   - `create_run_articles()` locks the run row and refuses a second article set.
   - `get_run()` reads articles with `SELECT DISTINCT ON (ordinal) … ORDER BY ordinal, id`
     (filters old duplicates on read; nothing deleted).
3. **Daily digest** (`scheduler.py`, `digest_store.py`): `digest_lock(user_id)`
   (`pg_try_advisory_lock(7302, user_id)`) + "already sent" check (§C).
4. **S2 alert poller** (`s2grid_backend/service.py` `check_all_rules`): advisory lock
   `(7303, 1)`; watermark update is compare-and-set.

### C. Daily Digest scheduling
- Replace per-user in-memory `CronTrigger` jobs with a **60-s ticker** that re-reads
  `digest_settings` from the DB each minute (`_tick`, `_is_due`), so a Save takes effect in every
  process; `reschedule()` becomes a no-op log.
- Due when the user's local send time passed ≤ 6 h ago, not already sent **since today's send
  time** (`digest_store.today_attempts(user_id, since=send_at)`, `already_ran(user_id, since)`),
  ≤ 3 failed attempts spaced 15 min. Due users run in a 4-worker pool with an in-flight set.
- **Window:** scheduled run = exactly `(send_at − 24 h, send_at)`; Send Test Now = `(now − 24 h, now)`.
- **Send Test Now** (`scheduler.run_now`): ignores time/enabled/already-sent; lock held elsewhere →
  `DigestBusyError` → HTTP 409 "already being generated".
- Report date = user's local date; email subject/history label includes taxonomy names and
  countries.

### D. Alert Sessions scheduling & windows
- **Set times only:** `session_times_minutes()` returns the user's custom times (no hidden 00:00 —
  that caused unset 12 AM mails). Preset intervals unchanged.
- **Window from set times:** `window_start_for(boundary)` = previous set time (one daily time ⇒
  24 h). The watermark (`last_window_end`) only marks which set times are done.
- **First window anchored at creation** (router `create_session` + runner fallback uses
  `created_at`).
- **Run now** (`runner.run_now`): process closed scheduled windows; otherwise an **ad-hoc** run
  `adhoc_window_start(now)` → now (one time: previous 24 h; several: since most recent set time),
  `config_snapshot.trigger="run_now"`, **watermark not moved** (scheduled alert still sends its
  full window). Scheduled runs carry `trigger="schedule"` (used by §6 guard).
- **Ticker** (`alert_session_scheduler.py`): every 60 s, due check, 4-worker pool, in-flight set,
  full pass every 5th tick (delivery retries).
- **Robustness:** failed-window back-off 5,10,20,40,60… min (`failed_attempts`); max 4 windows per
  call; resume (paused→active) resets watermark to current boundary; Run now on a paused session
  processes only the latest window; failed deliveries retried every 30 min for 6 h
  (`list_retryable_deliveries`, `retry_failed_deliveries`); stop sending after a quota error.
- **Validation:** IANA timezone validator; explicit `null` rejected for required PATCH fields;
  sending only one of interval/custom_times switches schedule type.
- **Topic attribution:** whole-word, most-hits wins, deterministic order.

### E. Email (`emailer.py`)
- `EmailError.kind`: `quota` (550 5.4.5), `auth` (535), `transient`, `config`, `permanent`.
- Quota → pause all sends `SMTP_QUOTA_PAUSE_MINUTES` (60); auth logged once/hour.
- Summary HTML escaped (`&`, `<`) before Markdown; non-citation links flattened (phishing fix).
- Alert mail window shown in the session's timezone.
- "Also covered by the summary (#N…)" list with `id="source-N"` anchors (digest, report, alert).

### F. Summarizer search (`summarizer_service.py`) — shared by all three pages
1. **Day timezone:** `_DAY_TZ` (`SUMMARIZER_DAY_TZ`, IST); GDELT UTC timestamps converted to the
   IST day; prefilter bounds from IST day boundaries; trusted range with `time_zone`.
2. **Date prefilter:** with a time window, scope to the exact window; id sets > 60k searched in
   **chunks** (`_DATE_PREFILTER_MAX_IDS`), hard cap `SUMMARIZER_PREFILTER_MAX_IDS`. **Bug fixed:
   two-day windows (every digest / 24 h alert) silently dropped the date filter → 0–2 results.**
3. **Duplicate index copies:** alias spans two indices; lookups sized ×`SUMMARIZER_ALIAS_COPIES`,
   de-dup by id/url, each term recorded once.
4. **Reranker:** CJK text capped; HTTP 400 → split batch / retry shorter; parallel batches;
   thread-local HTTP session.
5. **Single mode:** Limited/Complete removed; `mode` accepted and ignored; the relevance-checked
   inventory (`_complete_relevant_sources`: phrase match, GDELT filters, date check, rerank ≥
   `SUMMARIZER_COMPLETE_MIN_SCORE`) always runs.
6. **Summary over all relevant articles** (not first 15): `summary_sources` (#1..#limit = cards),
   adaptive snippet length within `SUMMARIZER_SUMMARY_PROMPT_CHARS`, max
   `SUMMARIZER_SUMMARY_MAX_ARTICLES`; headline de-dup of syndicated copies.
7. **`time_window` / `require_time`** args: filter by publish time before the LLM summary.
8. **Taxonomy queries** (`taxonomy_queries`): per sub-topic BM25 on its keywords + dense/ANN on its
   sentence, reranked against the sentence; parallel (`SUMMARIZER_QUERY_WORKERS`); pool
   `SUMMARIZER_TAXONOMY_CANDIDATES`.
9. **Country focus** (`focus_countries`, `focus_country_codes`): one query per topic with all
   countries folded in (BM25 + names; dense "… in A, B or C"); complete pass needs topic AND country
   phrase; final guard `_about_countries` (names the country, whole word, or GDELT
   `action_country`).
10. **LLM relevance check** (`_llm_verify`, taxonomy searches only): top `SUMMARIZER_VERIFY_MAX`
    candidates classified in batches of 25; only confirmed kept; reranker only orders taxonomy
    candidates; fallback to the 0.05 floor if the LLM is down. **Removed off-topic sources
    (meditation, lightning strike, pandemic treaty…) that the reranker scored 0.88–0.98.**
11. Smaller: dateline calendar validation; keyword of only commas rejected (400);
    `published_time` in API models; Complete-pass errors don't 500; "search failed" includes cause;
    `query_label` (readable keywords/taxonomy/countries) and `taxonomy_truncated` in the response.

### G. BERT v4 taxonomy
- **Copy verbatim** (new files):
  - `backend/summarizer_backend/data/taxonomy_v4/bert_semantic_hierarchy_v4.md`
  - `backend/summarizer_backend/data/taxonomy_v4/subtopic_keywords.json` (293 curated keyword lists)
  - `backend/summarizer_backend/services/taxonomy_v4.py`
  - `backend/summarizer_backend/scripts/generate_v4_keywords.py` (+ `scripts/__init__.py`)
- Parser: Part 1 only; `EXCLUDED_DOMAINS = {"D00"}`; result 9 domains / 37 topics / 103
  categories / 293 sub-topics. Any level expands to all sub-topics beneath (`expand`);
  `search_specs()` (cap `SUMMARIZER_TAXONOMY_MAX_LEAVES`); `describe()`; `unknown_codes()`.
- API `GET /api/summarizer/taxonomy`. Old 3-level taxonomy kept only for existing alert sessions.

### H. Country focus
- `gdelt_filters.get_country_options()` (junk rows dropped, names cleaned), `country_names()`,
  `unknown_country_codes()`; API `GET /api/summarizer/countries`.
- Report `countries` request field; Digest reuses `digest_settings.countries` (now a search focus,
  not the action-country metadata filter); Alerts table `alert_session_countries`.

### I. Frontend (`src/pages/Summarizer/`)
- New shared components: `TaxonomyPicker.jsx/.module.css` (tri-state cascade, whole-row click,
  filter, chips, search-term preview), `CountryPicker.jsx/.module.css` (type-ahead, keyboard,
  chips). `apiConfig.js`: `taxonomy`, `countries` endpoints.
- `ReportGenerator.jsx`: pickers; Data Mode removed; "Also covered" list; Enter double-submit
  guard; PDF — Markdown rendered (`drawMarkdown`), wrapped header, `query_label`, trimmed note,
  links on every line, ASCII-safe URLs; per-source topic tags removed.
- `DailyDigest.jsx`: pickers (country box replaces old checklist); Data Mode removed; prune bug
  (saved event codes wiped) fixed; Send Test Now messages.
- `AlertSessions.jsx`: pickers; run view shows the **summary** with `#N` links into a collapsible
  article list; RUN NOW badge; timezone-aware times; plain-language delivery errors; "N of M
  articles"; history refresh after actions; legacy taxonomy shown read-only.

---

## 4. Database changes (all additive, applied by the app at startup)
```sql
-- migrations/alert_sessions_schema.sql
CREATE TABLE IF NOT EXISTS alert_session_taxonomy_v4 (
    session_id BIGINT NOT NULL REFERENCES alert_sessions(id) ON DELETE CASCADE,
    code TEXT NOT NULL, PRIMARY KEY (session_id, code));
CREATE TABLE IF NOT EXISTS alert_session_countries (
    session_id BIGINT NOT NULL REFERENCES alert_sessions(id) ON DELETE CASCADE,
    country_code TEXT NOT NULL, PRIMARY KEY (session_id, country_code));
-- migrations/digest_schema.sql
ALTER TABLE digest_settings ADD COLUMN IF NOT EXISTS taxonomy_codes TEXT[] NOT NULL DEFAULT '{}';
```
If the target **shares the same database** as an already-upgraded deployment these already exist.
No `DELETE`, no `DROP`, no row rewrites. Advisory-lock ids used: 7301 (alert session), 7302
(digest), 7303 (S2 poller).

---

## 5. Configuration (all optional; defaults shown)
| Variable | Default | Purpose |
|---|---|---|
| `SUMMARIZER_SCHEDULERS_ENABLED` | `true` | run digest + alert schedulers in this deployment |
| `S2_ALERTS_ENABLED` (existing) | `true` | run the S2 alert poller |
| `SUMMARIZER_DAY_TZ` | `Asia/Kolkata` | calendar-day timezone for searches |
| `SUMMARIZER_PREFILTER_MAX_IDS` | `400000` | hard cap of the date-scoped id set |
| `SUMMARIZER_ALIAS_COPIES` | `4` | copies of a doc the search alias may return |
| `SUMMARIZER_QUERY_WORKERS` | `8` | parallel BM25+dense queries |
| `SUMMARIZER_TAXONOMY_CANDIDATES` | `100` | candidates per sub-topic per retriever |
| `SUMMARIZER_TAXONOMY_MAX_LEAVES` | `120` | max sub-topics per search |
| `SUMMARIZER_VERIFY_MAX` | `150` | candidates sent to the LLM relevance check |
| `SUMMARIZER_COMPLETE_MIN_SCORE` | `0.3` | relevance floor of the full inventory |
| `SUMMARIZER_COMPLETE_MAX_CANDIDATES` | `3000` | inventory candidates relevance-checked |
| `SUMMARIZER_COMPLETE_RERANK_WORKERS` | `4` | parallel rerank batches |
| `SUMMARIZER_SUMMARY_MAX_ARTICLES` | `600` | articles the summary may cover |
| `SUMMARIZER_SUMMARY_PROMPT_CHARS` | `150000` | prompt budget (snippets shrink to fit) |
| `ALERT_SESSION_MAX_WINDOWS_PER_TICK` | `4` | catch-up windows per call |
| `ALERT_DELIVERY_RETRY_HOURS` / `_GAP_MINUTES` | `6` / `30` | failed-delivery retry |
| `SMTP_QUOTA_PAUSE_MINUTES` | `60` | pause after Gmail 5.4.5 |

---

## 6. Deployment notes (lessons from this rollout)
- **Upgrade or stop every deployment on the same DB.** Old-code servers keep double-sending,
  sending hidden 12 AM alerts and ignoring new digest times; the new code's locks don't bind them.
  Check each: `curl http://<host>:8300/openapi.json | grep -c summary_sources` → non-zero = new code.
- **Optional DB guard** (prepared, *not* applied; needs explicit approval) — rejects alert runs
  without `config_snapshot.trigger`, stopping old-code alert mail:
  ```sql
  CREATE OR REPLACE FUNCTION alert_session_runs_require_trigger() RETURNS trigger AS $$
  BEGIN
    IF NEW.config_snapshot IS NULL OR NOT (NEW.config_snapshot ? 'trigger') THEN
      RAISE EXCEPTION 'alert run rejected: written by outdated alert-session code' USING ERRCODE = 'check_violation';
    END IF; RETURN NEW;
  END $$ LANGUAGE plpgsql;
  CREATE OR REPLACE TRIGGER alert_session_runs_require_trigger
    BEFORE INSERT ON alert_session_runs FOR EACH ROW EXECUTE FUNCTION alert_session_runs_require_trigger();
  -- remove: DROP TRIGGER alert_session_runs_require_trigger ON alert_session_runs;
  ```
- **Backend image build:** `backend/Dockerfile` on `Dev` clones private `VCoder4646/yukta-Dev`
  (needs a token with access). Locally a git-ignored `backend/Dockerfile.local` installs the
  vendored `backend/vendor/yukta` instead (also copies `tests/`).
- **Same-host clashes:** give each checkout its own `COMPOSE_PROJECT_NAME`, `container_name`s,
  subnet and Phoenix volume (a git-ignored `docker-compose.override.yml` was used); replace — don't
  run beside — an existing backend on the same port.
- **Email capacity:** one personal Gmail = 500 mails/day shared by all features (hit on 8 Oct).
  Use a dedicated sender / Workspace / relay.

---

## 7. Verification checklist (test address only: sharanraj3012@gmail.com)
- [ ] Backend tests: `docker compose run --rm --no-deps -v "$PWD:/repo" -w /repo/backend backend python -m pytest tests -q`
      → only the pre-existing failures of the target (here 11, unrelated).
- [ ] `npx vite build` succeeds; `npx oxlint src/pages/Summarizer` clean.
- [ ] `GET /api/summarizer/taxonomy` → 9 domains; `GET /api/summarizer/countries` → ~248.
- [ ] Report Generator: category + country → relevant sources only; PDF has bold headings, full
      header with names, clickable links.
- [ ] Alert: create (one set time a few minutes ahead) → Run now mails instantly, `trigger=run_now`,
      watermark unchanged; scheduled mail ~1 min after the set time; run articles
      `count(*) = count(DISTINCT ordinal)`.
- [ ] Digest: change time later in the day → sends once at the new time; Send Test Now → sent.
- [ ] Two deployments on the same DB → one mail per alert/digest (logs show the other skipped).

---

## 8. Not included / pending
- **S2 Grid review** (analysed 8 Oct, *not implemented*, on hold): selectable colour rule
  (mean / any critical / share of critical) and count unit (events / articles); fix event-weighted
  cell mean (cell 667 mean 0.177 > max 0.097); unit mix ("N events" is distinct articles);
  frontend stale selection count / lost highlight / antimeridian label. Colours were verified
  correct for the current rule; black wedges are empty cells (not a bug).
- Remote servers 10.10.180.48, 10.10.183.16, 192.168.200.26 still on old code at time of writing.
- Data limitation: GDELT timestamps arrive ~2.5 h late.

---

## 9. Changes to the cloned folder outside the commits

Folder: `/home/sherya/Conflict_and_trend_Analysis/07102026_Fotress_topicmodelling/`

### 9.1 Clone baseline
| Item | Value |
|---|---|
| Cloned | 2026-10-07 11:22 IST, `git clone https://github.com/sharanraj369/Fotress_SNSF.git` |
| Base commit | `feb829d` "Merge pull request #54 from BaskarTV/Dev" on branch `Dev` (`Dev` itself untouched) |
| Working branch | `fix/alerts-digest-mail`, created from `feb829d` on 2026-10-08 11:14 IST |
| Commits since clone | the 15 in §2 + `d48ebe1`, `20953c3` (this guide, `porting/patches/`) + merge of new `Dev` `8ab1354`; all pushed |
| Uncommitted edits to tracked files | none; no stash |

### 9.2 Local files inside the repo (not in git — recreate them on the other checkout)
These made the clone **build and run beside other copies of the same project on one host**.
They carry no code change; recreate them only if the target has the same constraints.

**a) `docker-compose.override.yml`** (untracked; Compose merges it automatically)
```yaml
services:
  phoenix:
    container_name: topicmodel-snsf-phoenix
  backend:
    container_name: topicmodel-social-media-backend
    build:
      dockerfile: Dockerfile.local          # see b)
    environment:
      SUMMARIZER_SCHEDULERS_ENABLED: "true" # this deployment sends digest + alert-session mail
      S2_ALERTS_ENABLED: "false"            # S2 grid alerts are sent by another deployment
      UNIFIED_CHAT_ENABLED: "true"          # Dev's unified News/Social/Hybrid chat (off by default)
      UNIFIED_CHAT_HYBRID_ENABLED: "true"
      UNIFIED_CHAT_WORKERS: "1"
  frontend:
    container_name: topicmodel-social-media-frontend
networks:
  social-media-net:
    ipam:
      config:
        - subnet: 10.94.0.0/24              # avoid clashing with other checkouts' networks
volumes:
  phoenix-data:
    external: true
    name: fotress_topicmodelling_phoenix-data   # create once: docker volume create fotress_topicmodelling_phoenix-data
```
Why: the default `container_name`s and subnet were already taken by other checkouts on this host.
Pick your own names/subnet on another host; set the two scheduler flags per §6 (only one
deployment should send each kind of mail, and every deployment on the shared DB must run the new code).

**b) `backend/Dockerfile.local`** (git-ignored) = a copy of `backend/Dockerfile` with two edits:
```diff
-ARG GITHUB_USER
-ARG GITHUB_TOKEN
-RUN git clone https://${GITHUB_USER}:${GITHUB_TOKEN}@github.com/VCoder4646/yukta-Dev.git /opt/yukta-forked-1 \
-    && cd /opt/yukta-forked-1 \
-    && pip install --no-cache-dir -e .
+# Local build: install yukta from the vendored checkout (no private clone).
+COPY vendor/yukta ./vendor/yukta
+RUN pip install --no-deps -e vendor/yukta
 ...
 COPY unified_api.py .
+# Local build: ship the offline tests so `docker compose exec backend pytest tests/` works.
+COPY tests ./tests
```
Why: the clone of private `VCoder4646/yukta-Dev` returned 404 with the available token; the
vendored `backend/vendor/yukta` (already in the clone) was used instead. If the target can
clone yukta-Dev, keep the tracked Dockerfile and add only the `COPY tests` line if you want
in-container tests.

**c) `.env` (repo root, git-ignored)** — one line added:
```
COMPOSE_PROJECT_NAME=fotress_topicmodelling
```
Why: another checkout used the same default project name; this keeps containers, network
(`fotress_topicmodelling_social-media-net`) and volumes separate. The rest of `.env` was already
present (frontend/Vite and shared settings; secrets — not reproduced here).

**d) `backend/.env` (git-ignored)** — copied in at clone time, values not changed by this work.
The new code reads **no new required keys**; the ones it depends on must exist in the target:
`NEWS_PG_*` (digest/alert tables, app_users), `SUMMARIZER_OPENSEARCH_*` (search),
`EMBEDDING_URL`, `RERANK_URL`, `LLM_BASE_URL`/`LLM_MODEL`/`LLM_API_KEY`/`LLM_PROVIDER`
(summary + LLM relevance check), `SMTP_HOST`/`SMTP_PORT`/`SMTP_USER`/`SMTP_PASSWORD` (digest/alert
mail), `ALERT_SMTP_*` (S2 alert mail), `S2_PG_DSN`, `S2_TAXONOMY_JSON`. The optional tuning keys
are in §5.

**e) Runtime output (git-ignored):** `logs/`, `backend/data/logs/` — logs only.

### 9.3 Running stack of this clone
| Container | Port(s) | Image |
|---|---|---|
| `topicmodel-social-media-frontend` | **8301** → 80 | `fotress_topicmodelling-frontend` |
| `topicmodel-social-media-backend` | **8300** | `fotress_topicmodelling-backend` |
| `topicmodel-snsf-phoenix` | **6018** → 6006, 4317 | `arizephoenix/phoenix` |

Start / rebuild: `docker compose up -d --build backend frontend` (from `Fotress_SNSF/`).
Rebuild both images after applying the patches — the frontend bakes `src/` in at build time.

### 9.4 Items next to the repo (in `07102026_Fotress_topicmodelling/`, not in git, not needed for porting)
| Path | What it is |
|---|---|
| `PLAYWRIGHT-MCP.md` | Playwright MCP browser-tool notes; installed as a Claude Code skill (`~/.claude-max/skills/playwright-mcp/`) and used for UI checks |
| `image/` | screenshots used to report the issues (mails, alerts, digest, taxonomy, S2) and the report PDF that was validated (`event-summary-taxonomy-d05-d06-countries-pk-ch-in.pdf`) |
| `benchmark/` | model benchmark files (scripts, logs, 3 × 16 MB `.npz`, CSVs, `BENCHMARK_REPORT.md`), dated 2026-10-07 12:19–12:28 — not part of these changes |
| `Fotress_SNSF_changes_since_clone.docx` | earlier write-up of the same commit list |

### 9.5 Other places touched from this work (outside this folder)
- `/data/shreya/Fotress_SNSF` (ports 3003 / 8320): patches 1–15 applied with `git am` onto
  `c4542dd`; backend and frontend rebuilt with
  `docker compose -f docker-compose.test.adsb.yml up -d --build --no-deps backend frontend`
  (ingestor left running untouched).
- Shared production database: only the additive schema in §4 (created by the app at startup).
  The optional guard in §6 was **not** applied.

### 9.6 Checklist to reproduce this clone's setup on another machine/version
1. `git clone https://github.com/sharanraj369/Fotress_SNSF.git && cd Fotress_SNSF`
2. Bring the code to this state: `git switch fix/alerts-digest-mail` (same repo), or apply
   `porting/patches/*.patch` (other version; §1).
3. Copy `backend/.env` and root `.env` from a working deployment; add `COMPOSE_PROJECT_NAME` (9.2c).
4. If the private yukta clone fails: create `backend/Dockerfile.local` (9.2b).
5. If other copies run on the host: create `docker-compose.override.yml` (9.2a) with free names,
   subnet and ports; `docker volume create <project>_phoenix-data`.
6. Choose the mail sender per §6 (`SUMMARIZER_SCHEDULERS_ENABLED`, `S2_ALERTS_ENABLED`).
7. `docker compose up -d --build`, then run §7.
