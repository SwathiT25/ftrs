# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

## Project Overview

**Fotress_SNSF** is an intelligence platform combining a React frontend with multiple Python-based intelligence pipelines. It provides analysis of social media, news, satellite imagery, and other data sources through a unified web interface.

The repository is a monorepo: the frontend (React + Vite) and backend (Python + FastAPI) are separate but deployed together.

## Architecture

### Frontend (`/`)

- **Framework:** React 19 with Vite 5 (ES modules)
- **Routing:** React Router v7, pages defined in `src/router.jsx`
- **Pages:**
  - `S2Grid` - **the dashboard**, mounted at `/`. Collapsible filter rail + Leaflet map +
    metrics rail, ported from the standalone `S2_Grid/` project so the two match: severity
    map with growth halos, code/country ticks, "growing only", stored per-location metrics
    (`/api/s2/location`), the news panel (`/api/s2/news`, scoped to a dot, a cell, or one
    picked event), alert rules and the bell. The globe dashboard that used to own `/home`
    has been deleted; `/home` and `/s2-grid` both redirect to `/`.
  - `SocialMedia` - RAG chatbot over social media platforms
  - `NewsMedia` - GDELT news analysis
  - `AdsBData` - ADS-B aircraft tracking; a whole app ported in-tree, see below
  - `SatelliteImagery` - satellite data visualization: an iframe of the separate GeoInt app, at the
    address in `VITE_SATELLITE_IMAGERY_URL` (`http://192.168.200.26:8096/`, root `.env`, baked in at build
    time; http(s) only, no credentials in the URL). Unset → the page says "unavailable"
  - `NightLightSatellite` - night lights analysis
  - `PropagandaDetection` - misinformation detection
  - `GenAIMaritime` - maritime intelligence
  - `Summarizer` - Report Generator + Daily Digest + Alert Sessions (its own top tab bar).
    **News Media / Social Media switch (2026-10-21):** a toggle at the top right of the tab bar
    (`SourceSwitch.jsx`) swaps the whole tab set between the News backend above (Report
    Generator + Alert Sessions, Daily Digest disabled) and the Social backend — ported from the
    standalone "Social Media Insights" app, ships all three tabs including Daily Digest. See
    Social Summarizer Backend below. The nav rail's hover tooltip for this item
    (`src/layout/SideNavBar.jsx`, `id: 'summarizer'`) was renamed from "News Media Dashboard" to
    "News / Social Media Summarizer" to match — one label, not role-conditional, so it reads
    correctly for every account (admin or not) that can see the item at all.
  - `SocialMonitor` - collection pipeline health; **in this fork it is the iframe version**
    (`/social-app/`), not the in-tree port — see below
  - `Feedback` - analyst feedback form; not a module. There is **no admin view of the
    submissions** in the UI: `GET /api/feedback` exists (admin only) but nothing in `src/`
    calls it
  - `UserProfile` (`/user-profile`), `UserManagement` (`/user-management`, admin),
    `AdminUserTracking` (`/admin-usermanagement-tracking`, admin), `Login` + `ForgotPassword`
- **Key dependencies:** leaflet + react-leaflet (S2 map, ADS-B map), jspdf (report export),
  react-markdown + remark-gfm, react-router-dom, framer-motion and @turf/turf (ADS-B).
  **21 of the 28 runtime dependencies are imported nowhere in `src/`** (checked 2026-10-03):
  all of MUI + Emotion, `@mui/x-*`, `@mui/lab`, recharts, `@tanstack/react-query`, axios,
  react-hook-form, zod, `@hookform/resolvers`, maplibre-gl, cobe, date-fns, dayjs,
  prop-types, `@fontsource/inter`, and `pg` / `http-proxy` (leftovers of the deleted
  `proxy.cjs`). They arrived with a Social Monitoring port that this fork does not have.
  `npm audit` flags a critical advisory in the unused `maplibre-gl`.
- **Global chat:** `src/layout/FloatingChatBox.jsx` renders from `AppLayout` in `src/router.jsx`,
  gated to the S2 Grid dashboard (`location.pathname === '/'`) — every other page either has its
  own dedicated `ChatbotPanel` or no chat surface. Pages must not render their own — `AdsBData`
  used to, and showed two bubbles. **Dock states (2026-10-07):** opening (bubble, top-bar AI CHAT, `toggle-intel-chat`)
  gives a `full` overlay from the nav rail to the right edge; the buttons on its left edge: › steps full → half
  (right 50%, map usable) → collapsed (a 40px tab on the right edge), ‹ steps back. Collapsing keeps the chat mounted
  (draft, in-flight request, progress survive). Free drag/resize and `useChatGeometry.js` were removed.
  Its toolbar is a social/news **mode switch**, **new chat**, and **history**; the mode
  defaults to the route via `src/data/chatEndpoints.js` but an explicit pick sticks until the
  route changes. History lists the caller's past conversations, one card per session, from the
  owner-scoped `GET /api/sessions` (News) or `GET /api/social/sessions` (Social). Opening a card
  loads `/…/sessions/{id}/history` and makes it the active session; the trash button deletes
  the whole conversation (added 2026-10-05; it used to list only the current session's turns). Both stores are Postgres-backed and survive a restart (social:
  `social_media_service/modules/social/infrastructure/session_store.py`; news:
  `news_backend/services/session_store.py` over `news_turns`). Session ids live in localStorage
  per browser (`session_id_SOCIALBOT` / `session_id_AIPARTNER`) and are **not** cleared on
  logout. Social enforces ownership (`owner_id`), except for legacy rows with a NULL owner,
  which any user can read and the first writer claims; **News checks no ownership**. Known
  bugs H1/H2 in `docs/FRONTEND_AUDIT_2026-10-03.md` ("New chat" also keeps sending the old id).
- **ADS-B is in-tree** (ported 2026-08-31; it used to be an iframe). The whole
  application lives here now: UI in `src/pages/AdsBData/app/`, API in
  `backend/adsb_backend/`. The `/flight/` proxy, its body-rewrite lists in
  `vite.config.js` and `nginx.conf`, the synthetic `/auth/me` that suppressed its
  login screen, and `proxy.cjs` (which held a second, hand-written SQL copy of its
  API) were all deleted with it. Four things to know before editing it:
  - **It is a whole app, not a page.** It brings its own navbar, sidebar, status bar
    and six routes, so `router.jsx` mounts it at `/adsb-data/*` (splat — an exact
    path renders only its dashboard and 404s every link in its own sidebar) and it
    renders inside `AppLayout`, not `AppShell`. Its route *definitions* stay
    relative; outbound links and `location.pathname` checks go through
    `app/routes.js`, which rebases them onto `/adsb-data`.
  - **Its backend is prefix-stripped at `/api/adsb`,** like socialmon and for the
    same reason: its own routes declare `/api/auth`, `/api/chat`, `/api/statistics`
    and four more that News and Social already own. Hence the doubled segment —
    `/api/adsb/api/flights`. `app/apiBase.js` is the single place that knows this.
  - **Identity is the platform's, one sign-in.** The page shows no login of its
    own: `App.jsx` reads `useAuth()` and reshapes the platform account into the
    dict its components expect, and `lib/api.js` sends the platform bearer token
    on every call (`adsbAuthHeaders` in `app/apiBase.js`). On the backend,
    `get_current_user` tries that token first via `_platform_user` — the same
    bridge `socialmon_backend/dependencies.py` uses — and falls back to its own
    `session_token` cookie, so a direct `POST /api/adsb/api/auth/login` still
    works for anything outside the UI.
    **Admin/user gating follows that one login.** `role` maps straight across
    (both systems use the literal `admin`/`user`), and `allowed_menus` — which
    this app has but `app_users` does not — is derived from the role in *two*
    places that must agree: `toAdsbUser()` in `App.jsx` for the nav, and
    `_platform_user()` in `main_v3.py` for the API. Verified: a platform `user`
    gets 403 from `/api/adsb/api/alert-recipients` and no ADMIN PANEL entry,
    while an `admin` gets both.
    Its own `users` / `user_sessions` tables still exist in `fortress_ntxx_db`
    and still back its alert preferences and approval queue; a platform identity
    simply has no row there, which is what `is_platform_account` marks.
  - **It is the only Tailwind in the repo,** and it is fenced. `adsb.css` pins
    source scanning to that subtree and does *not* import preflight; the reset it
    needs is restated under `.adsb-root`, and the ported stylesheet's `html`/`body`/
    `#root` rules were rewritten to that class. The wrapper in `AdsBData.jsx` is
    load-bearing — without it those rules reach every other page.
- **Social Monitoring is the iframe version, with auto sign-in** (restored 2026-10-05 at
  Keshav's request). The page frames the separate "Social Media Pipeline Health Monitor" deployment
  (upstream `http://10.10.180.68:8082`, overridable with `VITE_SOCIAL_APP_UPSTREAM`), re-published
  **same-origin under `/social-app/`**. `nginx.conf` (prod) and `vite.config.js` (dev) carry the proxy,
  its body-rewrite rules (`/assets/`, `/api/`, the backtick `` `/api/ `` form, `url(/assets/`, and a
  `<head>` script that strips the prefix for the app's router) and strip the upstream's CSP and
  `X-Frame-Options`. Keep the two rewrite lists in step. On every visit `useSocialAppSession.js` signs
  in with the **shared account `VITE_SOCIAL_APP_EMAIL` / `VITE_SOCIAL_APP_PASSWORD`** and writes the
  token to localStorage `auth_token`, which the framed app reads, so there is never a login screen.
  Upstream tokens last 24 h with no refresh, and each visit mints a new one. Accepted trade-offs
  (audit H6; Keshav accepted them explicitly on 2026-10-05):
  - Vite inlines `VITE_*`, so **the shared password ships in the public JS chunk** for this page.
  - The framed app runs on the platform origin, so its JS could read the platform token.
  - Platform sign-out clears `auth_token` (`AuthContext.logout`).
  - A sign-in failure shows "Could not sign in to Social Monitoring" with the upstream's own message.
  - The remediation's unused broker/bridge (`socialmon_backend/broker.py`,
    `SocialMonitor/bridge.js`, `SocialMonitorFrame.jsx`) remains as a starting point for server-side
    token minting. nginx no longer routes to it.
  - The route is `adminOnly` in `router.jsx`, and the rail hides it from non-admins.
  - `backend/socialmon_backend/` is mounted at `/api/socialmon` (prefix-stripped), but this
    frontend does not call it. Its `DB_*` keys are set since 2026-10-05.
- **Monitoring = News Monitoring + Social Monitoring behind one rail entry** (`src/pages/Monitoring/`, 2026-11-30).
  `/monitoring/news/*` and `/monitoring/social` are switched by `ViewSwitch` in the TopBar `actions` slot (links, so the view
  is in the URL); `/social-monitor` redirects to `/monitoring/social`. The module key stays `social-monitor` (stored
  `allowed_modules` and the rail's `isAllowed` exception are keyed on it); the rail label and `modules.js` name are "Monitoring".
  The Social view is the iframe above (`SocialMonitorView`), kept mounted once opened so toggling does not re-sign-in.
  **News Monitoring is the second Tailwind app in the repo** (ported in-tree from the standalone `monitoring-ui` project, Classic
  screens only: Dashboard, SATP/GDELT/Trusted Source workspaces, Content, Sources, Pipelines, Trends; its "Problems" screens were not
  ported, so a run's "Problems this run belongs to" list is plain text). Same fence as ADS-B: `newsmon.css` imports no preflight, pins
  scanning with `source(none)` + `@source './app'`, imports utilities unlayered, and the `.newsmon-root` wrapper in `NewsMonitor.jsx`
  is load-bearing. **Its colours are Fortress's:** `newsmon.css` maps the original palette (`--surface`, `--accent`, `--status-*`) onto
  Fortress tokens, so it follows the TopBar light/dark switch; nothing under `app/` has a hard-coded colour. In-app links are rebased
  onto `/monitoring/news` by `app/nav.jsx` (a drop-in for `Link`/`NavLink`/`Navigate`/`useNavigate`/`useLocation`, built on
  `app/routes.js`), which also covers links the API sends back (`"/satp/logs"`). `app/api.js` calls `/api/newsmon/api/...` with the
  platform token (`authFetch`); the CSV export is a fetch + blob download for the same reason. Everyone signed in can view; add / edit /
  remove / crawl buttons are hidden for non-admins (`app/canEdit.js`) and the API refuses them anyway.
  `node scripts/check-tailwind-leaks.mjs` (after a build) checks that no page outside the two Tailwind apps uses a bare utility class name.
- **Every page requires a session, including `/`.** The gate sits on the individual
  routes in `router.jsx` rather than on `AppLayout`. `/` (S2 Grid) is now wrapped in
  `ProtectedRoute` too — the comments in `router.jsx` and `SideNavBar.jsx` that still say it
  "stays open signed out" are stale, and the rail's "Sign in" button is unreachable. The
  **API is still open**: `/api/s2/*` carries no auth dependency (`s2grid_backend/main.py`),
  so the gate is frontend-only — including `alerts/rules` create/delete.
  There is **no catch-all route** inside `AppLayout`: an unknown URL renders the nav rail
  beside an empty page. Module RBAC (`RequireModuleAccess`) treats `allowed_modules: []` as
  unrestricted while `SideNavBar` treats it as "nothing allowed".
- **AppShell:** `children` may be a render function receiving the active sub-menu id. Only the
  five placeholder modules use AppShell now (Social Media, News Media, Night Light,
  Propaganda, Maritime). **Their dashboards are mock data** — hardcoded stats, detections and
  pipeline health in `ModuleDashboard.jsx`/`modules.js`, plus `SystemAlerts` and
  `NewsMediaNotifications`, which *generate random "critical" alerts and headlines every
  12–18 s*. None of these five routes is in the left rail; they are reachable by URL or from
  each other's `RightMenu`. Summarizer composes its own tab bar and does not use AppShell.
- **Linting:** Oxlint (not TypeScript)
- **Build:** Vite with react plugin + `@tailwindcss/vite`. `build.rollupOptions.output.manualChunks`
  still lists MUI/recharts chunks from the port this fork doesn't have (it emits an empty
  `vendor-charts` chunk). Measured 2026-10-03: entry chunk 1.32 MB (372 kB gzip); the 593 kB
  jsPDF chunk is preloaded on every page including `/login`; `src/pages/AdsBData/app/lib/flightUtils.js`
  fetches the 395 KB `public/adsb/india_states.geojson` at module load, so every page
  downloads it. `index.html` loads five Google Font families.
- **npm installs:** `react-simple-maps` is no longer in `package.json`, and
  `npm install --dry-run` resolves without `--legacy-peer-deps` (checked 2026-10-03). The flag
  is harmless if a script still passes it. If `vite build` fails with "Cannot find package
  '@tailwindcss/vite'", `node_modules` is stale — run `npm install`.

### Backend (`/backend`)

Unified FastAPI dispatcher (`unified_api.py`) routing to seven independent backends. Ownership
is disjoint by path prefix; `_pick_child` resolves five of them, and socialmon and adsb are
dispatched separately because they need their prefixes stripped (`_strip_prefix`).

1. **Social Media Backend** — agentic RAG over social platforms.
   **The live service is `backend/social_media_service/`** (`unified_api.py:137-149`): ported
   on 2026-09-28 to a layered module with owner-scoped sessions
   (`migrations/001_social_session_ownership.sql`). The `backend/app/` tree described in the
   bullets below is the **legacy implementation, kept as a rollback path**; check
   `social_media_service/` before relying on any detail here (the Backend Structure tree below
   also still shows `app/`).
   - 10 platforms: Facebook, Instagram, Pinterest, Reddit, Snapchat, Telegram, LinkedIn, Twitter/X, YouTube comments, YouTube videos
   - 2-agent pipeline: Scout (history resolution + routing + retrieval, one turn) → [route] → direct_answer / Analyst (evidence-bounded answer, one call) — see `backend/ARCHITECTURE.md`
   - Conversation memory: Postgres-backed and persistent (`app/session_store.py`, migration
     `app/migrations/social_history.sql`); model context is the last 3 *successful* turns
   - Routing: `/api/query`, `/api/social/sessions/*`

2. **News Backend** (`news_backend/`) — GDELT news intelligence with India focus
   - Conversation memory: bounded by turn count (12) and total characters (48K)
   - Routing: `/api/chat`, `/api/news/recent`, `/api/sessions/*`, `/api/auth/*`, `/api/users/*`
   - `/api/news/recent` is **unused and broken**: nothing in `src/` calls it and the production
     nginx has logged no requests to it. It queries `gdelt-chunks` on
     `http://10.10.180.48:9200`, hardcoded in `rag_pipeline_updated/app_support.py:110-111` (not
     env-driven, unlike the chat's `RAG_OPENSEARCH_URL`). That address is this host's
     `gdelt-opensearch-lan-proxy` (nginx, `/data/keshav/GDELT/docker-compose.opensearch.yml`),
     whose upstream `gdelt-opensearch` container no longer exists, so every call returns 502
     ("OpenSearch recent-news query failed"). Last success 2026-08-17, failing since 2026-08-18.
     Candidate for removal

3. **Summarizer Backend** (`summarizer_backend/`) — Report Generator + Daily Digest
   - Folded in from the standalone Summarizer-Dashboard project
   - Routing: `/api/summarizer/*` (was `/api/news/*` + `/api/digest/*`, which collide with News)
   - Self-contained: its trimmed copies of the LLM client and retrieval modules live in
     `summarizer_backend/_vendor/`, **not** shared with `app/` or `rag_pipeline_updated/` —
     those are much larger, diverged versions of the same file names
   - Runs the daily-digest scheduler from its lifespan
   - **Alert Sessions mail is claimed once per WINDOW** (`alert_session_store.claim_run_mail`: advisory lock + a claim keyed on
     session + window, not on the run row). Losing the claim never finalises a run as `sent`: to a finished run it is
     `superseded`; to an unfinished one the attempt fails and is retried. A claim whose run has not finished after
     `CLAIM_STALE_MINUTES` (30) is a dead sender and is taken over, skipping addresses with a recorded delivery
     (`delivered_emails`). Tests cannot open a real database connection (`tests/conftest.py`, `_no_real_database`).
   - **DAILY DIGEST IS DISABLED (2026-10-18)**: its tab, scheduler, router and module-menu entries are switched off (search for
     `DAILY DIGEST`), so no digest is sent for digests saved earlier and its endpoints answer 404. The digest router is also mounted
     by the ADS-B app, which is left untouched: the switch for that copy is `_digest_disabled` in
     `summarizer_backend/routers/digest.py`. Only the Report Generator and Alert Sessions are live;
     `SUMMARIZER_SCHEDULERS_ENABLED` now governs the Alert Sessions ticker alone. To re-enable, uncomment every line marked
     `DAILY DIGEST` (5 in `backend/summarizer_backend/main.py`, the import and `digest` tab in
     `src/pages/Summarizer/Summarizer.jsx`, the `digest` menu entry and 3 feature lines in `src/data/modules.js`), remove the
     `_digest_disabled` dependency from the router, and rebuild both images; saved digests then send again at their times, on
     the owning server only. The tracking work
     below is kept in place for when it comes back.
   - **Daily Digest tracking (2026-10-18).** The page shows a status card (state, next run, retries left, last run,
     recipients, what it watches, when settings last changed) with Edit / Pause / Send Test Now, and a run history
     filterable by Sent / Failed / No matches / Tests. Each failed run carries a plain-language reason from
     `scheduler.classify_error` (smtp_quota, smtp_auth, smtp_transient, smtp_config, smtp_rejected, llm_unavailable,
     search_unavailable, database, other); the UI text is in `src/pages/Summarizer/digestStatus.js`.
     `GET /api/summarizer/digest/status` is `scheduler.build_status` (a pure function that mirrors `_is_due`);
     `POST /api/summarizer/digest/enabled` pauses/resumes without saving the form. Runs record recipients, the
     scheduled slot, `run_type` (`scheduled`/`test`), attempt number and error kind in five nullable columns added to
     `digest_history` by `migrations/digest_schema.sql`; the store reads and writes them only when the table has them,
     and rows from before are shown with what they have. "Send Test Now" rows (`run_type='test'`) no longer count
     toward "already sent today" or the 3-attempt cap. The thematic root/event code filters were removed from the page
     and are ignored by the scheduler; saving clears any left in the settings row.

4. **S2 Grid Backend** (`s2grid_backend/`) — GDELT event severity on S2 cells
   - **Where an event is drawn (2026-10-27, `service_v41.py`):** only from `tmc.m_event_base` — each event at its OWN
     GDELT action place (`fullname`, `lat`, `lon`, `loc_key`), with its own severity, label and time. `tmc.m_event_map`
     (an article placed at every place of every event, next to one representative event's columns) is no longer read: it
     paired an event with another event's location (43% of its rows). Counts stay distinct articles; where a query
     needs one row per article per place it takes the article's most severe event there (`ARTICLE_PLACE_ORDER`). GDELT's
     own wrong action places are unchanged by this. Events whose action place is country-level are not drawn (not point places).
   - `service.py` is S2_Grid-main/app.py ported near-verbatim; `main.py` is the FastAPI shell
     that replaced its stdlib `http.server` front end, exposing the original `ROUTES` /
     `POST_ROUTES` dicts under `/api/s2/*`
   - `config.py` replaces two helpers the original imported from a sibling `Gdelt` project that
     is not in this repo (`resolve_dsn`, `_read_env_file`); the severity constants it also
     imported are restated in `service.py` from `SEVERITY_SCORE_REFERENCE.md`
   - Owns an `alerts` schema it creates and writes; everything else is read-only. The "Alert
     user" dropdown (`alerts.users`) is mirrored from `app_users` in `shaktidb_news` — the
     same accounts table User Management edits — via `_sync_alert_users()`, since `alerts.*`
     and `app_users` live in different databases and can't share a real foreign key. The sync
     runs (cached, `CACHE_TTL`) on every `GET /api/s2/alerts/users` call and only ever upserts;
     it never deletes a row, because `alerts.rules.user_id` is `ON DELETE CASCADE` and
     `alerts.log.user_id` is `ON DELETE SET NULL` — losing a row would silently delete that
     person's live rules and blank out who past alerts fired for. `api_alert_users` instead
     *filters* the picker to just the names `_sync_alert_users()` returned (i.e. currently
     active `app_users` accounts): a stale identity (renamed, deactivated, or one of the
     original three seeded placeholders — `Analyst 1`/`Analyst 2`/`Ops Desk`, deleted on
     schema init only if nothing references them) stops being offered for *new* rules while
     its existing rules and log history keep displaying its name correctly.

5. **Social Monitoring Backend** (`socialmon_backend/`) — collection pipeline administration.
   *This fork's frontend does not call it* (Social Monitoring is the iframe there). Its `DB_*`
   keys have been set on the live deployment since 2026-10-05
   - Folded in from the standalone Social-Media project, SQLAlchemy over its own `DB_*` database
     (`shaktidb_social`, the same instance the `PG_*` block points at — different key names)
   - Routing: `/api/socialmon/*`, **prefix-stripped** — its routers carry bare `/api/auth` and
     `/api/users` prefixes that collide with the platform's, so `unified_api` rewrites
     `scope["path"]` rather than editing its routes. Hence the doubled `/api`:
     `/api/socialmon/api/platforms/reddit/overview`
   - `dependencies.py` accepts the platform's bearer token first and falls back to its own, so
     analysts sign in once
   - **Eleven platforms**, not nine: Twitter and Translation were resynced from the upstream
     project when the frontend was ported, along with the Twitter entries in
     `notification_service` / `pipeline_alert_service` and a milliseconds-optional timestamp
     in `utils/log_parser.py` (the Twitter collector's formatter omits them)
   - Keyword/channel/profile CRUD **writes JSON files on disk**, not the database, under
     `SOCIAL_MEDIA_ROOT` (default `backend/social_media/`, built into the image at `/app/social_media` since 2026-11-26;
     it was at the repo root and needed a mount). Edits saved from the UI live in the running container until the next
     deploy, and the scrapers on 10.10.180.68 do not read them. Only the `config/` subtrees and
     `twitter/usernames.json` are checked in — the scraper logs the Logs pages parse are not,
     so those views are empty unless that variable points at a mount that has them

6. **Feedback Backend** (`feedback_backend/`) — analyst feedback
   - `POST /api/feedback` (any account), `GET /api/feedback` (admin only)
   - Rows in `app_feedback` in the news database, next to `app_users`; reuses `backend/auth/`

7. **ADS-B Backend** (`adsb_backend/`) — live flight tracking, ported from the standalone
   flight_tracking_adsb_pipeline project on 2026-08-31
   - Routing: `/api/adsb/*`, **prefix-stripped** — seven of its own top-level prefixes
     (`/api/auth`, `/api/chat`, `/api/chats`, `/api/user`, `/api/admin`, `/api/statistics`,
     `/api/health`) collide with News's and Social's. Hence the doubled `/api`:
     `/api/adsb/api/flights`
   - 76 routes over `fortress_ntxx_db` (asyncpg, its own database — not the news or social one)
   - **Accepts the platform's bearer token first** (`_platform_user`, mirroring
     `socialmon_backend/dependencies.py`), falling back to its own `session_token` cookie over
     `users` / `user_sessions` in that same database. The UI has no login of its own, so the
     bridge is what makes admin/user gating follow the platform sign-in
   - Config resolves in the lifespan, never at import (`ADSB_DATABASE_URL`, or the
     `FORTRESS_PG_*` fields in `backend/.env`); a missing or unreachable database degrades
     this backend alone and the reconnect loop is bounded, because an unbounded one would
     block every later child's startup. **Live since 2026-10-05:** `ADSB_DATABASE_URL` points at
     `shaktidb_flight` on 10.10.116.215:13388, which takes precedence over `FORTRESS_PG_*`. The
     `FORTRESS_PG_*` block (`fortress_ntxx_db` on :5433) is used only by `auth/user_store.py`'s
     best-effort ADS-B user ingestion; that port refuses connections, so startup logs a warning.
     The ADS-B registry schedulers (daily FAA/ADS-B, weekly OpenSky) run once a DB is configured
   - **Auth hole:** `get_optional_admin` (`main_v3.py:3043`) returns a synthetic admin whenever
     authentication fails, so `PUT /api/rules/{code}` and `POST /api/rules/reset[/{code}]` are
     effectively unauthenticated; `/api/watchlist` and `/api/aircraft/registry/override` take no
     auth dependency at all. `unified_api` also aliases bare `/api/airports`, `/api/flights`,
     `/api/rules`, `/api/watchlist` and similar to this backend (`_ADSB_BARE_PREFIXES`)
   - **Chat pipeline (2026-10-06, plan `docs/ADSB_HYBRID_DB_HARNESS_CHATBOT_REVAMP.md`):** `POST /api/chat`
     first tries `chat_harness.try_answer()` when `ADSB_CHAT_HARNESS_ENABLED=true` (code default off; set as a
     deploy override on the live container): a rule-based classifier plus certified read-only SQL tools (fleet
     count/summary, aircraft status, daily history, anomalies, PoL, prediction, emergency squawks) that answer
     in ~20-80 ms with no LLM call. Everything else falls through to the legacy LLM path, which now routes before
     taking a DB connection, runs only the context blocks the question needs, concurrently (<=4 connections,
     10-20 s per block, 25 s total), validates history roles/sizes and no longer logs question/context text.
     **Stage 3 (live):** when Stage 2 declines and `ADSB_CHAT_NL2SQL_ENABLED=true`, `chat_harness/stage3.py` routes
     aggregates to guarded NL2SQL (`chat_harness/nl2sql/`: pglast AST guard, EXPLAIN caps, restricted role
     `adsb_chat_reader` over the `adsb_chat` views via `ADSB_HARNESS_DATABASE_URL`) and single-aircraft multi-evidence
     questions to a bounded loop (`orchestrator.py`: <=3 LLM calls). **No time-window refusals (Keshav, 2026-10-06):**
     views allow 366-day windows (prediction 2 d, per aircraft); a plan over the fast tier (EXPLAIN cost 150k / 4 s) runs on
     a *long tier* instead of being refused: the chat streams a "running a long query" notice, SSE keep-alives, then the
     result (`executor.execute_long`: 600 s statement timeout, one at a time, work_mem 128MB; the role's 128MB
     `temp_file_limit` is superuser-only and still applies). September military COUNT(DISTINCT hex) = 219,673, 69-299 s
     (I/O-bound); closing the tab cancels the query. **Follow-ups (2026-10-06):** saved conversations live in
     `chat_sessions` (`/api/chats`, the Chat page's session list) and the UI sends the transcript as `history`, but every
     stage reads only the current message, so before routing `chat_harness/followup.py` rewrites a context-dependent
     message ("what about august?", "its pattern of life") into a standalone question: deterministic gate, one 6 s
     JSON LLM call over the last 3 exchanges, rejected if it adds an identifier absent from the conversation. The
     answer starts with "_Follow-up read as: ..._". On with the harness; `ADSB_CHAT_FOLLOWUP_ENABLED=false` turns it off.
     `ChatRequest` now trims history to the last 12 turns / 4,000 chars each instead of returning 422 (which used to end
     any conversation after 6 exchanges or one long answer). NL2SQL windows stated in the question (rolling, today/
     yesterday, months, "last month", weeks, dates) are resolved by the server (`planner.question_window`); the model's
     own `time_window` is used only when the question states none. The app's own DB user `adsb_admin` is a
     **superuser**, so model-written SQL must only ever run on the reader role. Migration + rollback:
     `adsb_backend/DB/migrations/2026-10-06_adsb_chat_reader.sql`. Benchmark `scripts/adsb_chat_bench.py`: median
     TTFT 37.3 s -> 0.05 s, sum of totals 1,324 s -> 122 s; details in `.pair/adsb-chatbot-revamp-2026-10-06/`
   - **History queries must hit an index (2026-10-09/10).** `tactical_flight_history` is ~44M rows (11 GB heap, ~2.5M
     rows/day) and reads at roughly 2.5M rows per 25 s, so any filter on an unindexed column -- or `ILIKE '%x%'` without a
     trigram index, or a function on an indexed column (`lower(aircraft_category)` bypasses `idx_fh_cat_ts`) -- is a
     multi-minute scan that holds one of the 15 pool connections (30 s command timeout) and starves `/flights` and the
     map. Usable indexes: `(timestamp)`, `(hex, timestamp)`, `(callsign, timestamp)`, `(registration, timestamp)`,
     `(aircraft_category, timestamp)`, `(lower(reg_country), timestamp)`, `(lower(current_airspace), timestamp)`, trigram on
     hex/callsign/registration, and `idx_tfh_border_zone_ts` (partial, border-zone rows; added 2026-10-10 with `CREATE INDEX
     CONCURRENTLY`). Each of `(timestamp)`, `(hex, timestamp)` and `(callsign, timestamp)` existed twice on the live DB (`idx_fh_*`
     from `01-schema.sql` plus hand-made `idx_tfh_*`); the unused `idx_fh_ts`/`idx_fh_hex_ts`/`idx_fh_callsign` were dropped on
     2026-11-17 (`DB/migrations/2026-11-17_drop_duplicate_history_indexes.sql`, ~9.6 GB). `current_airspace` only ever holds `India` or NULL. Model search goes through
     `classification_master_aircraft_registry` (one row per aircraft), not history: a trigram index on
     `history.aircraft_model` was built and dropped the same day because common models ("800", "C-130") still matched
     millions of observation rows. Multi-week *broad* aggregates (e.g. all Military over 11 days, 5.5M rows) stay slow even
     with indexes; the Statistics page reports them as partial after 25 s -- a pre-aggregated rollup table would fix that.
   - **Rule engine rework (2026-10-11): MIL-001/002/003 v2 + identity gates + dedupe** (`adsb_backend/mil_rules.py`,
     `mil_airspace.py`, `nationality.py`; replay `backfill_mil_rules_v2.py`, one-shot `cleanup_alerts_v2.py`; migration
     `DB/migrations/2026-10-11_mil_rules_v2.sql`; tests `tests/test_mil_rules.py`, `tests/test_adsb_rule_gates.py`).
     **No alert may rest on a predicted/unknown identity.** The ingestor tags each record `category_source` /
     `country_source` (`build_record`); a *trusted* category is the data source's own flag/type code, an imported military
     type code, or an operator/feed-confirmed registry row; a *trusted* country is the data source's own (FR24 card), an
     operator verification (a verified `Unknown` never alerts) or a registry country that the **ICAO hex-block allocation
     confirms**. The registry itself is not trusted blindly: it holds 118k legacy `system` Military rows learned from
     heuristics and ~11k rows keyed by FR24's synthetic 8-char radar ids (`valid_icao_hex`), so bare `Military` rows and
     8-char ids give no trust until the feed/an operator confirms them. Data source wins over the registry for type,
     category and country, and the registry is corrected from the feed (`_flush_registry_*_fixes`); heuristic categories are
     no longer written to it. Operator verifications reach the running ingestor every 2 min.
     MIL rules: airspace = country polygons (`geo/world_countries.geojson`, India via `india_geo`) + 12 nm sea. M = Pakistan,
     China, Nepal, Bhutan, Bangladesh, Myanmar, Sri Lanka, Iran, Turkey, Afghanistan. MIL-001 any known foreign nationality in
     M; MIL-002 M-country aircraft in a non-M country (India included); MIL-003 M-country aircraft moved >= 50 km inside its
     own country, once per sortie (HIGH). One alert per rule+airspace per sortie, a landing updates it; state in
     `mil_track_state`. RULE-005 (both paths), 016, 017, 018, 019, 020 use the same gates. Fixed dead rules: 015 (needed an
     empty `reg_country`, which is never empty), 016/017 (their previous-state fields were never stored), 019's rows were
     labelled RULE-014; 018 matches ICAO type codes, not substrings. Central dedupe (`_drop_recent_duplicates`): one alert
     per aircraft+type per 6 h (60 min for squawks). `run_live_path_rules` persists RULE-006/007/011/012/013/021 (path rules
     that only the track view computed) every 10 min for trusted-military/VIP/watchlist aircraft. The legacy
     `FOREIGN_MILITARY_GEOGRAPHIC_ALERT` path is removed. RULE-014 (signal loss) stays disabled by earlier directive.
   - **User areas + per-user AIR-001 (2026-10-22)** (`user_areas.py`, `user_areas_schema.py`; tests `tests/test_user_areas.py`,
     scenario `scripts/adsb_air001_user_lists_scenario.py`). DRAW GEOFENCE now offers Circle, Polygon, Import file (CSV/XLSX/GeoJSON/KML,
     templates from `GET /api/user-areas/template?format=`), My areas, and for admins the old shared circle (GEO-001, everyone). A user
     area (`user_areas`, owner-only; admins may *read* all with `?all=true`, never edit) owns one zone alert rule (`user_zone_alert_rules.area_id`,
     zone id `area:<id>`), so events (enter/exit/dwell/landing/takeoff + new **approach**: outside, <=25 km from the edge, closing in) and
     aircraft types (default: everything) reuse the zone engine; the ingestor loads areas into `user_areas.AreaSet` (circle = distance, polygon =
     point-in-ring). Limits: 50 areas/user, 200 corners, radius 0.1-500 km, files 2 MB / 50 areas; KML with DOCTYPE/ENTITY is refused;
     an outline that crosses itself or the date line is refused. The areas only draw on the map while the DRAW GEOFENCE menu/panels are open.
   - **Geofence effective dates/times, KMZ and reports (2026-10-22)** (`geofence_schedule.py`, `geofence_report.py`, `user_areas.py`; tests `tests/test_geofence_schedule.py`,
     `test_geofence_report.py`, `test_user_areas.py`). An area's rule carries `schedule` {dates, start, end, tz IST|UTC} (NULL = always): dates only = whole
     dates in that zone, dates + times = one window per date (end <= start runs past midnight, belongs to the start date). The ingestor skips inactive rules
     and wipes their `zone_alert_state` (rows + memory) so aircraft already inside when a window opens raise "enter"; alert text carries "Effective: ...".
     An all-past schedule is refused on save; expired areas show EXPIRED / EXTEND. Import: KML, **KMZ** (zip, <=20 entries, <=20 MB unpacked, DOCTYPE refused),
     GeoJSON, CSV, Excel; schedule from columns/properties/ExtendedData `effective_dates,start_time,end_time,timezone` or a KML TimeSpan; the dialog's default
     schedule covers areas whose file gives none. Polygons keep **holes and multiple parts** (GeoJSON Polygon/MultiPolygon, `AreaSet` honours both), up to 5,000
     corners per outline (imports above that are simplified with a warning, drawn shapes refused); shapes from files are not corner-editable. Lines are refused.
     `GET /api/user-areas/{id}/report` (owner; admins read) = Excel: Summary, Active periods, Aircraft, Observations (every `tactical_flight_history` row inside during
     the effective periods up to now; bbox + exact shape test; 150k rows, 110 s, one report at a time), Anomalies of those aircraft (visibility rules applied).
     Admin's shared GEO-001 circles are shown read-only to everyone while the DRAW GEOFENCE menu/panels are open.
   - **Personal versions of core rules (2026-10-22)** (`rule_overrides.py`, `rule_variants.py`, table `user_rule_overrides`, API `/api/rule-overrides*`;
     tests `tests/test_rule_overrides.py`, scenario `scripts/adsb_rule_overrides_scenario.py`; UI `AdsBData/app/components/UserRules/` in the Rule Builder's
     Core tab for non-admins, review for admins). The admin's `rules_config` row is never touched; a user stores only the fields they changed (so the
     rest keeps following the admin) plus `mode` = original | edited | both (default **both**) and per-rule channels (email / in_app / sms: on, off or follow
     the default). Editable today only where the detector reads the value: AIR-001 (airports add/hide, distances, altitude/speed limits), GEO-001 (the
     user's own areas), MIL-001/002/003 (countries add/hide, MIL-003 displacement), severity of those; every other rule can only get channels
     (RULE-001's squawk list and all the PoL/telemetry thresholds in `rules_config` are NOT read by their detectors, so they are not offered).
     **Mechanism:** a user's "my version" is a second run of the same detector with the merged rule (`rules.eval_priority_airbase_rule(rule=...)`,
     `mil_rules.evaluate(cfg=...)` with its own `mil_track_state` key `hex#u<id>`), done by the ingestor for users in edited/both with a real change;
     its alerts are stored as **private** rows (`rule_parameters.audience=private`, `owner`, `variant=true`), so only that user and admins see them.
     Delivery (`alert_config.apply_rule_prefs`): a shared alert is not sent to a user in `edited`, nor to one in `both` whose own version raised the same
     alert (they get the one titled "(your version)"); channel switches apply per rule (an admin's e-mail-off rule can still be switched on by a user).
     In-app lists hide those shared alerts too (`_hidden_codes`, `watchlist_access.alert_visible(hidden=)`, also on `/api/notifications/history`, which
     used to list other users' private alerts). Caps: 100 changed fields per user, 60 users with a running personal version (`ADSB_MAX_RULE_VARIANT_USERS`).
     India cannot be added to a country list. Reset = delete a field or the row. GEO-001 `mode=original` mutes the user's areas.
     The first per-user AIR-001 design (union evaluation + delivery filter, `user_airport_overrides`) was replaced by this; old rows migrate.
   - **AREA tool export (2026-10-22)** (`area_export.py`, `POST /api/area-export`, tests `tests/test_area_export.py`): the AREA panel's single EXPORT ZIP button
     sends the polygon and every aircraft counted inside (the rows the map holds, `flight.raw`, so history/time-travel works) and gets back a ZIP: polygon
     GeoJSON, **one Excel workbook** (sheets: *Current position* = one row per aircraft with all fields + `registry_*` columns joined from
     `classification_master_aircraft_registry`; *Observations today* = every `tactical_flight_history` row of those aircraft on the UTC day of the shown
     observation, read via `(hex, timestamp)`, each marked `inside_polygon`; *Polygon* summary; *Vertices*) and the current positions as GeoJSON points.
     No CSV. Caps: 5,000 aircraft, 150,000 observation rows (cut with a note in the Polygon sheet/README), 25 s read timeout (empty sheet + note).
     Text starting with `=`/`@`/`+x`/`-x` is defused against spreadsheet formulas. The Measure/Pin COPY buttons use `copyText()` (`tools/toolUtils.js`):
     `navigator.clipboard` is undefined on plain-http LAN origins, so it falls back to `execCommand`.
   - **Hijack watch, squawk 7500 (2026-10-22)** (`emergency_watch.py`, ingestor `_run_emergency_watch`, rule `EMG-7500`, tests `tests/test_emergency_watch.py`,
     API `GET /api/emergency/episodes[?active=&days=]` and `/{id}`). Runs on the RAW feed before the airliner/scope filters, worldwide, civilian only (military
     flags excluded), so only 7500 aircraft are touched. FR24's squawk field is emergency-only by design, so its 7500 is a real signal; adsb.fi `/sqk/7500` is polled
     once a minute as a cross-check (`ADSBFI`). An episode (by hex) is confirmed by 2 sightings or 2 sources, then ONE critical shared alert goes to everyone
     (`alert_delivery`, rule prefs apply; Indian aircraft are not excluded) plus one more if altitude/speed jumps (3,000 ft / 100 kt between sightings). Every
     position is stored in `emergency_observations` until landing (on ground after being airborne, twice) or 60 min of silence. FR24 `clickhandler` (>= 4.5 s apart,
     episode aircraft only, at start and every 5 min) fills `emergency_episodes.meta` (aircraft, airline, route, times, status) and backfills the pre-squawk trail.
     FR24 7700/7600 on an episode aircraft are kept as context text only. `ADSB_EMERGENCY_WATCH=false` turns it off. No frontend view yet.
   - **Statistics page roll-up (2026-10-26)** (`flight_summary.py`, tables `flight_day_summary` + `airport_country`, `main_v3._filtered_flights_v2`, tests
     `tests/test_flight_summary.py`). `GET /api/statistics/filtered-flights` no longer touches `tactical_flight_history` (52 GB; a 90-day view took > 5 min): history
     reads `flight_day_summary` (one row per aircraft per UTC day: category, source, last position, observation count and **resolved origin / destination /
     registration country** -- airport country first, else the country of the first/last position, via `mil_airspace.airspace_of`; `*_basis` columns say which),
     live reads `tactical_flights` + the same resolution. 90-day window = 5 s, 7 days = 0.4 s. History is counted by UTC day; `total_count` = distinct aircraft,
     `total_rows` = rows listed (aircraft-days), `total_observations` = stored positions (live: last 24 h of the live aircraft); the page paginates on `total_pages`.
     `GET /api/statistics/filtered-flights/export?scope=flights|observations` streams every match as CSV (1 at a time, `ADSB_EXPORT_MAX_ROWS` = 1,000,000);
     the page's "All flights" / "All observations" use it. Maintenance: the ingestor recomputes today's row of recently seen aircraft every
     `ADSB_SUMMARY_REFRESH_SECONDS` (600; `ADSB_SUMMARY_REFRESH=false` stops it); backfill / rebuild a range with
     `python -u -c "import ingest_shakti as i, flight_summary as f; print(f.backfill(i.get_conn()))"` in the ingestor container (resumable, ~1 min per busy day;
     `days=N` limits it). Rows are not re-derived if history is edited later: rebuild a day with `build_day`.
   - The ADS-B profile's "request password change" stores the **plaintext** new password in
     `user_change_requests.requested_data` and returns it from the request-list endpoints

8. **Unified News/Social chat** (`unified_chat/`, mounted at `/api/unified-chat/*`) — **off unless
   `UNIFIED_CHAT_ENABLED=true`**; then the chat UI shows a News / Social / Hybrid picker in the input bar
   (`src/layout/ChatModePicker.jsx`) and sends turns here instead of `/api/query` / `/api/chat`. **Enabled on the
   main :8300/:8301 deployment since 2026-10-07** (`UNIFIED_CHAT_ENABLED`, `UNIFIED_CHAT_HYBRID_ENABLED`,
   `UNIFIED_CHAT_WORKERS=1` in `backend/.env`; backup `backend/.env.bak-20261007`); its traces go to
   `fortress-media-rag`. The isolated test pair (`docker compose -p fortress-unified-test -f
   docker-compose.unified-test.yml`, :8400/:8401, Phoenix project `fortress-unified-test`) is stopped, not removed. Pipeline: intake
   agent -> planner -> concurrent News/Social retrieval -> relevance assessment/replan (<=3 tries/source) ->
   per-source reasoning -> synthesis; owner-scoped history in `unified_chat_sessions`/`unified_chat_turns`
   (`shaktidb_news`, migration applied 2026-10-06). One worker only (process-local progress/cancel registry);
   `UNIFIED_CHAT_ACTIVE_MODEL_CALLS` (default 3). Cancel = `POST /turns/{request_id}/cancel` or client disconnect;
   progress = `GET /turns/{request_id}/progress`. Traces carry content (OpenInference, like Social);
   `UNIFIED_CHAT_TRACE_CONTENT=false` restores metadata-only.
   **SATP + source score (2026-10-27):** the News branch also searches the OpenSearch index `satp-v1` (South Asia
   Terrorism Portal; `adapters/satp.py`: kNN + BM25 per subquery, reranked, <=6 hits >= 0.05 appended to the News evidence
   as `satp:<_id>`; a failed SATP lane is silent to the user, `metrics.satp_failed`; `UNIFIED_CHAT_SATP_ENABLED=false` turns
   it off; SATP text goes to the 512-token reranker at 1,200 chars, retried once at 600 on a 400). SATP records carry only a
   date, so a strict window of 7+ days now sets `allow_day_precision` itself (`intake.IntakeDecision.scope`; the whole day
   must still lie inside the window) -- without it SATP vanished from every "last N months" question. Every citation carries `score` = {value 0-1, band high/medium/low, relevance, trusted, outlets} from
   `source_score.py`: News = rerank^0.75 x trust^0.25 x corroboration (trust 1.0 for `scraped_articles_trusted` and SATP,
   0.6 otherwise; corroboration = distinct News outlets cited in the same answer sentence), Social = rerank only (all Social
   is trusted, Keshav's call); `null` when no reranker score. Shown as a chip in `UnifiedSources.jsx`. **Display (2026-10-31):** no number is shown by default. `UNIFIED_CHAT_SOURCE_SCORE_DISPLAY=support` (default): after the answer, one LLM call (`support.py`, ~3 s, 25 s cap) grades each cited source against the sentences citing it -- supported = green, partial/unsupported = yellow; a trusted News source (curated trusted feeds, SATP) is always green with a "T", its grade kept in the hover text; on any failure the answer falls back to `colour`. `colour`: green for trusted News, else relevance >= `UNIFIED_CHAT_RELEVANT_NEWS` (0.5) / `_SOCIAL` (0.1). `score`: the old number chip. `source_score.with_display` re-applies the mode to history. Anchor-relative rerank calibration was measured and rejected: fixed off-topic anchors score 0.00008, the same as on-topic posts for broad questions. Explainer: `docs/CHATBOT_SOURCE_SCORE.md`. **The unified chat and News chat read their LLM from `RAG_LLM_ENDPOINT`** (else the hardcoded `http://10.10.180.48:30004` in `rag_pipeline_updated/app_support.py`, which stopped serving on 31/10); it is now set to `http://10.10.180.241:30004`. `satp-v1` is fed by
   `backend/scripts/satp_index_sync.py` (handed to the ingestion team; nothing had indexed it from 12/08 to 27/10/2026).
   Social reranks each candidate against the subquery that found it (best score kept) and, when the rerank is complete,
   drops posts below 0.05 **that only the vector lane found** (`metrics.low_relevance_dropped`); keyword-lane hits stay
   (2026-10-31: against "recent discussions about China on X" every on-topic post scored 0.0001-0.035, so the absolute
   floor answered "no usable evidence"). A page with no usable evidence resumes one window deeper or claims no cap (it
   used to offer the same page again, so "continue" looped); a joined-subquery rerank had scored most on-topic posts
   near 0. Very short posts can still score high on token overlap ("Bla Bla Bla" 0.67 against a "BLA claims" subquery).
   **Streaming + time to first token (2026-10-27):** `POST /turns` with `stream: true` answers `text/event-stream`
   (`router._stream_turn`): `progress`, `answer_reset`, `answer_start` {ttft_ms, writer_ttft_ms}, `delta` {text}, then one
   `final` (the JSON route's body) or `error` {status, error}; `X-Accel-Buffering: no` gets it through nginx unbuffered.
   Only the final answer call streams (`complete_text(stream=True)` in `synthesis.py`), through a per-request
   `streaming.AnswerStream` the router binds before starting the turn task. Yukta's streaming is broken two ways and is
   worked around in `llm._complete_sync`/`_tap_stream`, not patched: it never puts `"stream": true` in the payload, and
   its SSE parser raises TypeError on any non-`data:` line. Every turn (streamed or not) records `timings_ms.ttft_ms`
   (request ingress -> first answer token) and `writer_ttft_ms`; history returns `timings_ms`. Both chat surfaces stream
   (`streamUnifiedTurn` + `authStream`, renders at most every 80 ms) and show the time to the first word as a bare "26s"
   beside the answer's Copy button / time, outside the bubble, in the time stamp's own style (`UnifiedAnswerTiming`). Per-source reasoning already runs only in Hybrid (`service.py`, `if context.mode == HYBRID`).
   Details: `docs/UNIFIED_CHAT_TEST_DEPLOYMENT.md`,
   `docs/UNIFIED_CHAT_ROLLOUT.md`, `.pair/unified-news-social-chatbot/`

9. **Social Summarizer Backend** (`social_summarizer_backend/`, mounted at
   `/api/social-summarizer/*`) — Report Generator + Daily Digest + Alert Sessions over scraped
   social media posts (`shaktidb_social`, 14 platforms) instead of GDELT news. Ported 2026-10-21
   from the standalone "Social Media Insights" app (`sm_summarizer`, previously its own service
   on port 8000/8085) using the exact same `routers/` + `schemas/` + `services/` shape as
   `summarizer_backend` above, not that app's original flat file layout.
   - Reuses the platform's existing `DB_HOST/PORT/USER/PASSWORD/NAME` (= `shaktidb_social`,
     already set for `socialmon_backend`), `LLM_BASE`/`LLM_MODEL`, and `SMTP_*` env vars —
     the source app's hardcoded values for all three happened to already match them exactly.
     No new required `.env` keys; `SOCIAL_SUMMARIZER_SCHEDULERS_ENABLED` (default `true` in
     code, set `false` on this checkout, mirroring `SUMMARIZER_SCHEDULERS_ENABLED`'s "exactly
     one deployment per database" caution) is the one optional toggle.
   - Two deliberate deviations from the source app: no server-side `/download_pdf` route (the
     frontend builds PDFs client-side with `jspdf`, like the News Report Generator already does)
     and no `/api/users/alert_users` hardcoded analyst list (reuses the platform's existing
     `GET /api/s2/alerts/users` roster instead, like every other "send report to" picker does).
   - Settings/sessions are scoped to the authenticated caller's platform account id
     (`Depends(require_user)`), not a client-supplied `user_id` field the way the standalone
     app trusted — rows the standalone app saved under its hardcoded `user_id=1` are now owned
     by whichever platform account happens to have id `1` (typically the bootstrap admin).
   - Alert session delete is a **hard delete** here (`sm_alert_session_runs` cascades), unlike
     the News Alert Sessions' soft delete that preserves history.
   - **Retrieval is hybrid (2026-10-29, `services/retrieval.py`)**, shared by the Report Generator, Digest and Alert
     Sessions: an LLM expands each keyword (description + <=4 aliases) -> Postgres lane on all 14 platforms (word match over
     text + `translated_*` + scraper keyword column, capped per author/day; with handles = every post of those accounts,
     no index lane) + the Social chatbot's BM25 + kNN lane over `social-posts` (10 platforms; it trailed Postgres by 6-8
     days on 29/10) -> bge-m3 cosine against "keyword: description" -> near-duplicates folded -> the 240 most similar
     screened by the LLM in batches of 30 ("is this post about the topic?") -> round-robin across platforms with soft
     per-author (3) / per-day caps. The report reads 3 x `limit` posts (20..150); above 100 it summarises in chunks first.
     The chatbot's cross-encoder is **not** used: against a bare keyword it scored "BLA claims attack on FC post" 0.003
     and "Bla bla bla" 0.84. Judge down -> literal match or cosine >= `SOCIAL_SUMMARIZER_MIN_SIMILARITY` (0.50). Switches:
     `SOCIAL_SUMMARIZER_QUERY_EXPANSION`, `SOCIAL_SUMMARIZER_LLM_JUDGE`. Search down = 503, LLM failure = 502
     (`SummaryError`), never an error string as the summary. Measured: 8-day summary 16-17 s, 90-day report 41-44 s.
   - `handle_store.py` is ~25.8k lines, almost all of it a static seed-handle data literal
     copied verbatim from the source app; its ~140 lines of actual logic (Postgres-backed with
     a local-JSON fallback, auto-synced into `sm_platform_handles`) are unchanged.

10. **Article Validation Backend** (`validation_backend/`, mounted at `/api/validation/*`) — analyst
    review of one article from the S2 cell popup (the "Validate" button on a row opens
    `src/pages/S2Grid/ValidationDrawer.jsx`). Stores the analyst's **opinion only**; it never
    changes tmc labels, `w` or any grid colour.
    - Table `article_validation` in `shaktidb_news` (`NEWS_PG_*`, same pool pattern as
      `feedback_backend/store.py`; migration `migrations/article_validation.sql`, idempotent, applied at
      startup and on first write). **One row per `(article_url, user_id)`**.
    - The drawer keeps answers locally while the analyst moves Back / Next through relevance → location →
      taxonomy → severity → review, and saves **once**, on the review step ("Save validation"), with
      `POST /api/validation/submit` (one `INSERT .. ON CONFLICT`, atomic; a resubmit overwrites the row and
      keeps the first-seen context; a not-relevant submit clears the later steps' columns). Closing with
      unsaved answers asks first.
    - `PUT /api/validation/article` (save one step, 409 `relevance_first` / `not_relevant` gating) is still
      served for API clients but the UI no longer uses it. `GET /article` (the caller's row), `POST /mine`
      (which URLs the caller has validated; the ✓ badge counts only finished reviews, `completed_step` 5 or
      not relevant), `GET /all` (admin only). Identity always comes from the token.
    - The drawer's step 4 is called **Entities**. It edits the casualty counts the **weighted-mode** score
      uses (killed / wounded / arrested / affected, each with its coefficient) and the two actor names, and
      shows a calculation table (`severityBreakdown` in `lib/validation.js`, mirrors `SEV_EXPR`). Goldstein is
      read-only context: its value, band, position on the −10..+10 scale, this event's CAMEO type and every
      event type carrying the same value (`goldsteinContext`, table `lib/goldsteinMap.js`). Quad class stays in
      the table as a recorded value but is not asked about; mentions, tone, actor/event codes are not shown.
      `lib/goldsteinMap.js` is **generated data**: CAMEO code -> Goldstein read from `tmc.m_event_map` over 45
      days to 2026-10-27 (every code had exactly one value) with names from `ref.cameo_event_code`; regenerate it
      if the pipeline's Goldstein values change.
    - The analyst gives **two** expected colours, grid (`expected_colour`) and event (`expected_event_colour`),
      shown as Green / Amber / Red. Amber is the map's yellow tier and is stored and sent as `yellow`. The
      colour the grid cell (or dot) had when the popup was opened is recorded as `grid_band_at_review`.
      The production hybrid `w` (tmc v1.3) is not in this repo, so the UI labels the score an estimate. Only
      shown when the S2 backend is v4.1 (`isV41`).
    - **Place search for "the location is wrong" (2026-10-28).** The Correct place / Country fields are comboboxes
      (`PlaceSearch.jsx`) over `GET /api/validation/places?q=` (prefix match on names and alternate names, accents and case
      ignored, "Patna, Bihar" narrows by state/country; `near`/`iso2` only order ties) and `GET /places/nearest?lat&lon`
      (checks hand-typed coordinates). Data: schema `gazetteer` in `shaktidb_news` (`places`, `place_names`, `meta`), about
      7.3 million places (15 million search keys, about 3.7 GB): the MAVEN knowledge base (GeoNames, Natural Earth, Wikidata), every
      GeoNames populated place, locality and landmark (shrines, mosques, hospitals, schools, stations, bridges ...), alternate
      names in every script, and the places the pipeline has mapped (GDELT). Loaded by `backend/validation_backend/gazetteer_load.py`
      (re-runnable, atomic swap; needs `kb.sqlite` and `geonames_allCountries.zip` from `MAVEN_Approach/refdata`).
      GeoNames data is CC BY 4.0 (attribution in `gazetteer.meta`). A pick fills place, country and lat/lon; text not in the
      list is used as typed. The saved `location_corrected` carries `place_id` and `chosen` (`search` / `manual`).
    - **Notification centre (2026-10-28).** The bell opens `AlertCenter.jsx` (top right): sessions Unseen (today), Seen (today)
      and By date (any day; chips with counts). It merges instability-analysis digests (`/api/s2/alerts41/*`, seen state in
      `alerts_v41.log_reads`) with Report Generator alerts, i.e. the News and Social alert-session runs
      (`backend/report_alerts_backend/`, `/api/report-alerts/*`, seen state in `report_alert_reads` in the news database;
      Social runs are read from the social database through `DB_*`). A Report Generator alert opens a side panel
      (`ReportViewer.jsx`) with the whole summary (citations link to the references), the references and what it watches.
      An event in an instability alert is clickable: the map switches to the event's day (S2 day), flies there, selects the
      place and highlights the event in its popup (`handleTrackEvent` in `S2Grid.jsx`).
    - Tests: `backend/tests/test_validation_backend.py`, `test_validation_places.py` (offline), `src/pages/S2Grid/lib/validation.test.js`, `lib/placeSearch.test.js`.

   - **Alert region and timing (2026-10-28).** An alert's region is whole countries UNION picked S2 cells (both types, at
     least one of the two); cells entirely inside a selected country are dropped on save (`s2grid_backend/region.py`, outlines
     `data/borders_countries.geojson`, matched by name). Alerts are created when a NEW map build is published (the poller reads
     `tmc.m_build_log` every 60 s, rules run once per build, retry after 5 min on failure), not every N minutes. Details in
     `docs/S2_TAXONOMY_API_CONTRACT.md`. Top-bar bell + top-right popup: `AlertBell.jsx`, `AlertPopup.jsx`.

### Shared Infrastructure

- **Embedding model:** BGE-M3 (1024-dim)
- **Vector search:** Client-side FAISS (`data/faiss_index/`) — Postgres ANN indexes crash this host
- **Social + SATP OpenSearch indices on the local `app-os` (2026-12-09, OpenSearch 2.19.1):** `social-posts` (the 10 platforms in `social_media_service` `PLATFORMS`; `instagram_posts` and `x_posts` are empty at the source) and `satp-v1`, hybrid like GDELT's `full-articles-v1` (BM25 on text + 1024-dim BGE-M3 kNN, fused by the app: RRF in `retrieval.py` and the SATP adapter). The vector field is **faiss hnsw fp16**, not the bundle's `on_disk` 16x, because on 2.19.1 `on_disk` 16x returns flat 0.001 kNN scores and poor recall (`full-articles-v1` too); `processing/tools/create_social_satp_indices_fp16.sh` creates them. Loader: `indexer.social_satp` via `processing/jobs/index_social_satp.sh`, scoped by `SOCIAL_TABLES` (default the app's 10 tables) and `INDEX_ONLY=social|satp`; an unknown table in the index makes an unfiltered Social search raise `DependencyError`. Checked: the app's own query builders, the Social summarizer index lane, `search_satp` with the real reranker (`bge-reranker`, jina style, no key), recall vs exact 78-79/80. Filtered vector query: by default a post-filter (over-fetched `k`; the live index is nmslib, which refuses filters). `SOCIAL_OPENSEARCH_NATIVE_KNN_FILTER=true` (set in the shadow `backend/.env`, whose OpenSearch is the local faiss `app-os`) puts the platform/date filter inside the kNN clause, so a small platform returns a full page; a 400 "does not support filters" falls back to the post-filter for the process (`docs/v2/PROPOSAL_social_filtered_knn.md`, tests in `social_media_service/modules/social/tests/test_opensearch.py`). Never turn it on against an nmslib index. Runbook: `docs/v2/RUNBOOK_monitoring_pipeline.md`.
- **Production hand-off (2026-12-10):** a new server gets the code from a git repo (`Crawler_Preprocessing`, a one-commit snapshot built by `deploy/export_repo.py`: teamrepo + the code of the sibling crawler folders under `external/`, no data, no env files) and every secret from a private plain zip made by `deploy/make_prod_zip.py` (`fortress.env` via `env_collect.py`, `nas.env`, Telegram/X/Instagram sessions; browser profiles in a second zip). Install steps, wiring, LAN services, cut-over rules and known issues: `deploy/PROD_DEPLOY.md`; helpers `deploy/preflight.sh` (read-only checks), `siblings.sh` (copies `external/*` and `processing/gtm` to `$FORTRESS_ROOT`), `fresh_db_roles.sh` (creates the `preproc` role on an empty landing DB, called by `stack.sh up wire`), and the new `stack.sh` part `dbgate`. Checked on a fresh clone in a scratch root (siblings sync/check, env_split, `bash -n`, py compile, full `DRY_RUN=1 stack.sh up`, `fresh_db_roles.sh` on a throwaway Postgres, unit tests). `DRY_RUN=1` runs no grant/role script. Ignore rules fixed for a fresh checkout: root `/lib/` is anchored (it used to hide 143 tracked source files), `*.orig*` backups ignored, `collectors/deploy/secrets/README.md` visible.
- **Full-text search:** Postgres tsvector + GIN indexes
- **LLM tiers:** 
  - Fast tier (`FAST_LLM_MODEL`) — no remaining consumer in the social-media backend (Scout/Analyst both use the main tier); still used by the news backend
  - Main tier for agents with open-ended generation
- **Session stores:** Unshared between social and news backends. Both are Postgres-backed and
  survive a restart (social: `social_media_service/migrations/000-002*.sql`; news:
  `news_backend/migrations/news_history.sql` → `news_sessions`/`news_turns`/citations)
- **API docs:** `GET /docs` (Swagger UI), `GET /redoc`, `GET /openapi.json`
- **Health check:** `GET /health` reports config readiness (Postgres, LLM, fast model)

## Development Commands

### Frontend

```bash
# Install and start dev server (Vite + proxy to backend)
npm install
npm run dev

# Build for production
npm run build

# Lint with oxlint
npm run lint

# Preview production build locally
npm run preview
```

Dev server runs on port 3000 with automatic HMR. `/api` is proxied to `VITE_API_TARGET`, which
**defaults to `http://localhost:8302` in `vite.config.js`** — on IS4T-X6-G that is
`fotress-revamp-backend`, a different project. The root `.env` does not set it, so add
`VITE_API_TARGET=http://localhost:8300` to talk to this fork's backend.

`vite dev` currently fails on IS4T-X6-G with `ENOSPC: System limit for number of file watchers
reached`, because Vite watches the whole repo root including `backend/` (which now holds `social_media/`).
Workarounds: add `server.watch.ignored` for those trees in `vite.config.js`, or build and run
`npm run preview` (preview reuses the `/api` proxy).

### Backend

Set up a Python virtual environment first:

```bash
cd backend
python -m venv .venv
source .venv/bin/activate  # Windows: Scripts\activate
pip install -r requirements.txt
pip install --no-deps -e vendor/yukta
```

Note: Yukta is committed as a bare git directory without `.gitmodules`:
```bash
git clone https://github.com/VCoder4646/yukta.git vendor/yukta  # if not present
```

**Python version:** requirements.txt pins `backports.asyncio.runner` for Python 3.10 compatibility. On 3.12, filter it out:
```bash
grep -v '^backports\.asyncio\.runner' requirements.txt | pip install -r /dev/stdin
```

Run the backend:

```bash
# Production-like (single process) — the unified app, which is what the container runs
cd backend
uvicorn unified_api:app --host 0.0.0.0 --port 8300

# Development (auto-reload)
uvicorn unified_api:app --reload --port 8300

# (app.api:app is the legacy social tree on its own — not what production runs)

# Run tests (offline, no external deps needed)
python -m pytest tests/ -v

# Health check
curl http://localhost:8300/health
```

### Docker

```bash
# Production build and run
docker compose up --build

# Run backend tests in container
docker compose exec backend python -m pytest tests/ -v

# View logs
docker compose logs -f backend
```

**`docker-compose.yml` has drifted from the live deployment — do not run `docker compose up`
for the backend until it is fixed** (found 2026-10-03):
- It declares the external volume `fotress_snsf_phoenix-data`; the running
  `fotress-snsf-phoenix` uses `fotress_snsf-fork_phoenix-data`, so compose refuses to start.
- It sets `PYTHONPATH=/app/vendor/yukta`, which **does not exist in the image**; the live
  container uses `/opt/yukta-forked-1`. Recreating from the file would break Yukta imports.
- It sets `PHOENIX_ENABLED=true`, a healthcheck and phoenix trace endpoints that the live
  container does not have.

Live layout on IS4T-X6-G (compose project `fotress_snsf-fork`): `social-media-backend`
(:8300, network alias `backend`, mounts `backend/data`), `social-media-frontend` (nginx,
host :8301 → container :80, proxies `/api` to `backend:8300`), `fotress-snsf-phoenix`
(:6018 UI, :4317 OTLP). On 2026-10-05 both containers were rebuilt from the audit-remediation
working tree, using `docker build` and `docker run` rather than compose, which has drifted (see
above). The images in use are `fotress-snsf-fork-backend:20261007f` (intake recent-window + News open-end fixes on top of `:20261007d`) and `fotress-snsf-fork-frontend:20261007e` (chat dock states, ‹ expands / › shrinks; unified chat: tolerant relevance assessment, ambiguous terms searched both ways with a `_Read as_` note), on top of `:20261007c` (report-generator real cancel + theme fixes for unstyled/one-theme controls) and `:20261007b`. `:20261007b` was built 2026-10-07 from the merge of `upstream/Dev` (PRs #52/#53) into Dev: conflicted files kept ours, plus upstream's ADS-B light theme / platform-theme sync, the `handleSyncNow` and `isCurrentlyDemoing` fixes, theme-aware S2 tiles via `/adsb-tiles/` and the top-bar AI CHAT button; upstream's merged-history/claim-session chat design and its `vendor/yukta` Dockerfile change were not taken. `:20261007a` (commit 488e455) before it. Before that: `fotress-snsf-fork-backend:20261006m` (ADS-B follow-ups etc.; `:20261006l`, `:20261006j` before it) and `fotress-snsf-fork-frontend:20261006j` (ADS-B chatbot Stages 1-3 + IST-only answers, built from commit 721d13c in a clean worktree; `:20261006e` = Stages 1-2, `:20261006b` before it) and `fotress-snsf-fork-frontend:20261006b`, built on 2026-10-06 from `Dev` after merging `upstream/Dev` (PRs #49-#51: feedback/survey suite, ADS-B FR24 metadata). Earlier tags are kept for rollback: `:20261005c` backend and `:20261006a` frontend (before the merge), and `:20261005` (the first redeploy).
the backend build passes `GITHUB_USER`/`GITHUB_TOKEN` as build args to clone `yukta-forked-1`.
The backend runs with `--env-file` set to a copy of `backend/.env` with trailing whitespace stripped
(docker does not strip it), plus the overrides `TZ=Asia/Kolkata`, `PYTHONPATH` and
`YUKTA_ROOT=/opt/yukta-forked-1`, plus tracing turned on with the values `docker-compose.yml` intends:
`PHOENIX_ENABLED=true`, `RAG_TRACE=true`, `PHOENIX_PROJECT_NAME=fortress-media-rag`,
`OTEL_SERVICE_NAME=fortress-media-backend`, and both endpoints set to
`http://fotress-snsf-phoenix:6006/v1/traces`. Traces land in Phoenix project `fortress-media-rag`
(UI at :6018). `backend/.env` itself still says `false` for both flags. The previous containers are kept stopped as
`social-media-{backend,frontend}-prev-20261005`. Their original image had been pruned, so a
filesystem export of the old backend is saved as `fotress-snsf-fork-backend:snapshot-20261005`;
it has no metadata, so run it with `-w /app` and the uvicorn command. The 2026-10-03 procedure
is in `docs/FRONTEND_AUDIT_2026-10-03.md` §11.1.

## Configuration

All backend config is environment-driven via `backend/.env` (see `backend/.env.template` for all options).

On 2026-10-03 both env files were replaced from the revamp project:
`backend/.env` ← `/data/keshav/Fotress_SNSF-revamp/env_backend` and `.env` ←
`/data/keshav/Fotress_SNSF-revamp/env_frontend`, converted from CRLF to LF. The fork-only
`YUKTA_ROOT` and `RAG_RECENCY_POLICY_ENABLED` were appended. Backups: `*.env.bak-20261003`.
This brought in `S2_PG_DSN`, `PRIMARY_POSTGRES_*`, the summarizer OpenSearch block, SMTP and
the bootstrap admin. Keshav updated both files on 2026-10-05 to add the ADS-B DB, `DB_*`,
SMTP/Twilio and the bootstrap admin. **Still unset:** `FEEDBACK_NOTIFY_EMAIL` and the
frontend's `VITE_API_TARGET`. `backend/.env`'s own `YUKTA_ROOT` is a path from another machine,
so the container overrides it. The revamp files repeat 14
keys with identical values, and the root `.env` now carries `VITE_SOCIAL_APP_PASSWORD` (see
the Social Monitoring note above).

**No production defaults.** Missing required values raise `ConfigError` at the point of use, never silently falling back.

Key tuning knobs:

| Variable | Default | Notes |
|---|---|---|
| `FAST_LLM_MODEL` | (falls back to `LLM_MODEL`) | No remaining consumer in the social-media backend (Scout/Analyst both use the main tier); still used by the news backend |
| `RESEARCHER_SCOPE_MIN_COSINE` | `0.30` | Drop search calls dissimilar from Scout's resolved_query; raising it suppresses counter-narrative angles |
| `RECENCY_HALF_LIFE_DAYS` | `10.0` | Raise to prioritize older evidence; at 10 days a 60-day-old post scores ≈0.015 |
| `MAX_PER_PLATFORM` | `25` | Candidate pool cap before reranking |
| `PER_PLATFORM_QUOTA` | `3` | Max one platform contributes to final evidence — drives cross-platform breadth |
| `RETRIEVAL_FANOUT_WORKERS` | `9` | Concurrent per-platform search branches (must stay below DB pool maxconn=16) |
| `API_DEBUG` | `false` | `true` includes full `run_stats` (plan, per-stage internals) in responses |

## Important Files and Modules

### Backend Structure

```
backend/
  app/
    api.py                         - social media endpoint + orchestrator
    config.py                      - env-driven configuration, fail-fast validation
    models/platforms.py            - platform → columns + data quirks (source of truth)
    agents/
      scout.py                      - stage 1: history resolution + routing + retrieval, one turn, 13 tools
      tool_dispatch.py              - bypasses the agent framework's sequential tool loop; concurrent dispatch
      direct_answer.py              - route=listing (and the chitchat reply text), no LLM call
      analyst.py                    - route=analysis: evidence-bounded answer + citation building (gated)
      citation_check.py             - deterministic [n]-marker validation for the Analyst's output
      orchestrator.py               - wires Scout -> route -> direct_answer/Analyst, renders evidence once
      schemas.py                    - Pydantic contracts (Begin, Subquery, Analysis, QuoteRef, Citation, FinalAnswer)
      json_utils.py                 - JSON extraction + validation + bounded retries
      evidence_format.py            - the exact numbered text the Analyst reasons over
      llm_client.py                 - main + fast model tier abstraction (fast tier now unused here)
    tools/
      platform_tools.py            - generic search + 13 platform wrappers + full content fetch
      analytics_tools.py           - volume trends, growth rate (metadata, never scored)
    retrieval/
      tsquery.py                   - OR-join keyword search (read its docstring)
      pipeline.py                  - retrieve_for_subquery + regrouping/capping
      vector_search.py             - FAISS load, partitioned by platform
      keyword_search.py            - Postgres ts_rank per-language config
      fusion.py                    - Reciprocal Rank Fusion
      evidence.py                  - fetch, diversity caps, rerank, recency blend
      embedding_client.py          - embed_texts / embed_query / rerank
      db.py                        - read-only pooled Postgres access
    ingestion/
      embed_ingest.py              - embeds new/un-embedded rows (WRITES to DB)
      build_faiss_index.py         - rebuilds data/faiss_index/ (WRITES local files)
  news_backend/                    - GDELT news pipeline (separate app, independent routing)
  summarizer_backend/              - Report Generator + Daily Digest (/api/summarizer/*)
    _vendor/                       - its own trimmed llm_client/config/retrieval copies
  social_summarizer_backend/       - same shape as summarizer_backend, over social media posts
                                     (/api/social-summarizer/*) -- ported from sm_summarizer
    services/handle_store.py       - ~25.8k lines, almost all a static seed-handle data literal
  s2grid_backend/
    service.py                     - ported query layer (was S2_Grid-main/app.py)
    main.py                        - FastAPI shell over service.ROUTES / POST_ROUTES
    config.py                      - S2_PG_DSN, S2_NEWS_DSN, S2_TAXONOMY_JSON, ALERT_SMTP_*
    s2.py                          - S2 cell math, copied verbatim
  socialmon_backend/               - collection admin (/api/socialmon/*, stripped); unused by this frontend
  feedback_backend/
    main.py, store.py, schemas.py
    migrations/app_feedback.sql
  unified_api.py                   - router dispatcher (path-based routing between apps)
  tests/                           - offline tests (no Postgres, no embedding, no LLM)
  data/faiss_index/                - .gitignored, auto-built, required on first query

backend/.env.template              - all config options + documentation
backend/requirements.txt            - frozen from Python 3.10
backend/vendor/yukta/              - Yukta agent framework (gitlink, needs manual clone)
backend/ARCHITECTURE.md            - detailed 5-stage pipeline reference + parameters
backend/README.md                  - backend setup and infra notes
```

### Frontend Structure

```
src/
  pages/                           - route-mapped page components
    S2Grid/                        - THE dashboard at /: filter rail + Leaflet map + metrics rail
    SocialMedia/                   - social RAG chatbot
    NewsMedia/                     - news RAG chatbot
    AdsBData/                      - aircraft tracking; the ported app, not a page
      AdsBData.jsx                 - mounts it, and owns the .adsb-root Tailwind fence
      adsb.css                     - scoped Tailwind entry (no preflight, pinned @source)
      app/                         - the ported application (its own nav, 6 routes, contexts)
        apiBase.js                 - /api/adsb/api - the one place the mount point is written
        routes.js                  - rebases its links onto /adsb-data
    SatelliteImagery/
    NightLightSatellite/
    PropagandaDetection/
    GenAIMaritime/
    Summarizer/                    - Report Generator + Daily Digest + Alert Sessions, News and
                                     Social both -- see SourceSwitch.jsx + Summarizer.jsx
      Summarizer.jsx                - TAB_SETS (news/social) + SourceSwitch; imports into News/
                                       and Social/ below, nothing in either imports the other
      SourceSwitch.jsx              - News Media / Social Media toggle, top right of the tab bar
      News/                         - over /api/summarizer/*
        ReportGenerator.jsx, AlertSessions.jsx, DailyDigest.jsx (disabled, unmounted),
        TaxonomyPicker.jsx, CountryPicker.jsx, apiConfig.js, digestStatus.js(+.test.js)
      Social/                       - over /api/social-summarizer/*; its own copy of
                                       ReportGenerator.module.css (SocialReportGenerator.module.css)
                                       rather than importing News/'s, so the two folders stay
                                       self-contained -- "for other developers" (2026-10-21)
        SocialReportGenerator.jsx, SocialDailyDigest.jsx, SocialAlertSessions.jsx,
        PlatformHandlePicker.jsx    - replaces Taxonomy/CountryPicker: 14-platform tabs +
                                       per-platform handle library
        socialApiConfig.js
    SocialMonitor/                 - iframe over /social-app/ (4 files)
      SocialMonitor.jsx            - TopBar + iframe + "unreachable" notice
      useSocialAppSession.js       - shared-account login, writes localStorage auth_token
      endpoints.js                 - SOCIAL_APP_PATH, upstream, VITE_SOCIAL_APP_* credentials
    Feedback/                      - feedback form only (no admin view of submissions)
    UserProfile/                   - profile, password, module requests, ADS-B alert prefs, logs
    UserManagement/                - admin: users, approvals, audit logs, ADS-B controls
    AdminUserTracking/             - admin: live sessions, navigation and chat usage (polls 5s)
    Login/                         - Login (+ self-registration) and ForgotPassword
    ModuleDashboard.jsx            - mock dashboard used by the five AppShell modules
  data/
    modules.js                     - module definitions (drives nav, colours, sub-menus)
    chatEndpoints.js               - route -> chat backend + session key
  router.jsx                       - route definitions; renders the global chat bubble
  index.css                        - global styles
  layout/                          - SideNavBar, TopBar, AppShell, FloatingChatBox, ChatbotPanel,
                                     SystemAlerts + NewsMediaNotifications (mock generators)
  auth/                            - AuthContext, ProtectedRoute, authFetch
public/
  s2/                              - country + state outlines for the S2 map
  india-states.json                - India outline, reused by the S2 map
  adsb/india_states.geojson        - 395 KB; fetched at module load by ADS-B's flightUtils.js
docs/
  FRONTEND_AUDIT_2026-10-03.md     - frontend bug + UI/UX audit (97 bugs, browser-verified subset)
```

Dead frontend code (~4,300 lines, nothing renders it): `AdsBData/app/pages/AdminPanel.jsx`,
`AdsBData/app/pages/Login.jsx`, `UserSettingsModal.jsx` + `ChangePasswordModal.jsx` (their open
handlers are passed to a `Navbar` that ignores them), `Sidebar/VipWatchPanel.jsx`,
`CustomDateRangePicker.jsx`, `Statistics.jsx`'s `AlertsManager`/`DataSection`, `FlightIcon.jsx`,
`Sparkline.jsx`, `data/flights.js`, `src/App.jsx`. See the audit's §9.6.

**Note on the S2 basemap:** the source project also shipped a 57 MB `india_boundary.geojson`.
It was not copied — `public/india-states.json` (130 KB) already carried the same shapes at a
resolution any screen can render.

## First-Run Setup

1. **Build the FAISS index** (required before any query on a fresh clone):
   ```bash
   cd backend
   python -m app.ingestion.build_faiss_index
   ```
   This issues only `SELECT`s; it writes local index files, not the database.

2. **Fill in `.env`** from `backend/.env.template` with your Postgres, LLM, and embedding endpoint credentials.

3. **Start the stack:**
   ```bash
   npm run dev        # frontend on 3000; set VITE_API_TARGET=http://localhost:8300 first
   # in another terminal:
   cd backend && uvicorn unified_api:app --reload --port 8300
   ```

## API Reference

**Base:** `http://localhost:8300` (direct) or `http://localhost:3000/api` (via frontend proxy).

### Authentication (`/api/auth`)

All `/api/*` endpoints except `/api/auth/login` and `/api/auth/register` require a bearer token; `/health`, `/docs`, `/redoc` and `/openapi.json` stay open. Accounts live in `app_users` in `shaktidb_news` — see `backend/auth/`.

- **POST /api/auth/login** — `{username, password}` (username may also be an on-file email) → `{access_token, token_type, expires_in, user, log_id}`.
- **POST /api/auth/register** — `{username, email, password, full_name, phone}` → same shape as login. Self-service account creation, always `role=user` — registering can never grant admin; promotion still requires an existing admin in User Management. `user.allowed_modules` reflects the new account's module-RBAC state (unrestricted by default — see below).
- **GET /api/auth/me** — the calling user, including `allowed_modules`. Used by the frontend to revalidate a stored token.
- **POST /api/auth/logout** — `{log_id}` (from login/register), any role. Closes out that session's row in `user_login_logs`; does not revoke the access token itself (see Key Quirks #6).
- **POST /api/auth/change-password** — `{current_password, new_password}`, self-service, any role.
- **GET /api/user/permissions** — the calling user's own per-module permission/approval status.
- **POST /api/user/request-change** — `{request_type, payload}` where `request_type` is `profile_update` | `module_access` | `adsb_alerts`; files a `user_change_requests` row pending admin approval.

Two roles only: `admin` (full access) and `user` (everything except user management). Disabling an account takes effect on the account's next request, because the token dependency re-reads the row rather than trusting the role claim.

### Module-level RBAC (`allowed_modules`)

Layered under the two roles: `app_users` can also carry `user_module_permissions` rows (one per module key, admin-approved) and `global_module_settings` (admin kill switch per module, independent of any one user). `UserStore.get_user_allowed_modules()` computes the effective list — an admin always gets every enabled module; a user with no explicit permission rows also gets every enabled module (the table only records exceptions, not a full allowlist an admin must populate up front). `allowed_modules` rides along on login/register/me responses, and both `src/router.jsx` (`RequireModuleAccess`) and `backend/socialmon_backend/dependencies.py` (`require_module_access`) enforce it — the frontend check alone is not a security boundary, so Social Monitoring's backend independently checks the same field server-side.

- **GET /api/admin/global-modules** / **POST /api/admin/global-modules** — read (any authenticated user) / write (admin only) the per-module kill switch.

### User Management (`/api/users`) — admin only

`GET /api/users` · `POST /api/users` (201) · `GET|PATCH|DELETE /api/users/{id}` · `POST /api/users/{id}/password`. An admin cannot demote, disable or delete their own account, nor the last active admin (both `409`). `PATCH` also accepts `phone`.

Accounts carry an `email` (username/full_name/email/phone/role, `app_users.email TEXT DEFAULT ''`) — a contact address, not a login credential. **Required on create** (`POST /api/users`, enforced by both the Pydantic schema and `UserStore.create`) so a new account is immediately usable as a recipient on the S2 Grid "Alert user" dropdown and the Report Generator / Daily Digest "send to" dropdowns — both read the same `GET /api/s2/alerts/users` roster, which `s2grid_backend`'s `_sync_alert_users()` mirrors from every active `app_users` row, and both dropdowns filter out any account with no email since there is nowhere to send a report without one. `PATCH /api/users/{id}` may still blank it back out (an admin removing a stale address), which is the one path an account can end up unreachable from those two dropdowns again — the column stays `DEFAULT ''` for that reason and for rows that predate this requirement.

First admin: seeded at startup from `AUTH_BOOTSTRAP_ADMIN_USERNAME` / `AUTH_BOOTSTRAP_ADMIN_PASSWORD` only when that username does not already exist. To recover a lockout, run `python -m auth.seed_admin --reset` from `backend/`.

Admin-only audit/approval surface, same router: **GET /api/admin/audit-logs** (login/logout/session-duration trail), **GET /api/admin/change-requests** (optionally `?status=`), **POST /api/admin/change-requests/{id}/approve\|reject\|toggle** — `approve` applies a `profile_update`/`module_access`/`adsb_alerts` request's payload; `toggle` flips an already-approved `adsb_alerts` request between `approved` and `disabled` without deleting its history.

### User Profile (`/user-profile`, frontend only — no dedicated `/api/profile` prefix)

Reads/writes go through the endpoints above (`/api/auth/me`, `/api/auth/change-password`, `/api/user/permissions`, `/api/user/request-change`) plus, for its ADS-B Flight Alerts tab, `backend/adsb_backend`'s own `/api/adsb/api/user/*` routes bridged through the platform token the same way as everywhere else ADS-B is embedded.

### Social Media (`/api/query`)

- **POST /api/query** — run the 5-stage pipeline
  - **Request:** `{query, session_id?, debug?}`
  - **Response:** `{success, session_id, answer, citations, elapsed_seconds, ...}` or error with stage
  - **Sessions:** `GET /api/social/sessions?limit=` (the caller's conversations: `{sessions:[{session_id,
    title, turn_count, created_at, updated_at, last_question}]}`, newest first, owner-scoped, limit
    1..200), `/api/social/sessions/{id}/history`, `DELETE /api/social/sessions/{id}`

### News (`/api/chat`)

- **POST /api/chat** — GDELT RAG pipeline
  - **Request:** `{query, session_id?, stream?}` (stream not implemented)
  - **Response:** `{session_id, turn_id, query, answer, citations, india_relevance, ...}`
  - **Sessions:** `GET /api/sessions?limit=` (the caller's conversations, same shape as Social's),
    `/api/sessions/{id}/history`, `/api/sessions/{id}/turns/{turn_id}/citations`, `DELETE /api/sessions/{id}`
  - **Recent:** `GET /api/news/recent?limit=20&country=...` — unauthenticated, unused by any
    client, and returning 502 since 2026-08-18 (see News Backend above)

### Summarizer (`/api/summarizer`)

- **GET /api/summarizer/date-bounds** — available date window
- **POST /api/summarizer/summarize** — `{keyword, date_from, date_to, limit, depth, mode}` →
  summary + sources. Slow: measured 31 s for one day and **8.6 min** for an 8-day "Limited Data"
  run on 2026-10-03; the browser waits with no timeout. **Cancellable (2026-10-07):** the body may carry
  `request_id`; `POST /api/summarizer/summarize/{request_id}/cancel` (owner-scoped, 404 when unknown) or a
  client disconnect sets a `CancelToken` (`services/cancel.py`) that `search_and_summarize` checks between
  keywords, retrieval steps, rerank batches and around the LLM call; a cancelled run returns 409/499, never a
  report. The UI's Cancel button calls it (verified live: stops ~2 s after the click)
- **POST /api/summarizer/send-report** — emails an already-generated report
- **/api/summarizer/digest/** — `filters`, `settings` (GET/PUT), `run-now`, `history`,
  `history/{id}` (DELETE). The digest is a single global configuration, not per user
- **/api/summarizer/alert-sessions** — per-user scheduled alerts (`taxonomy`, CRUD, `run-now`,
  `runs`, `runs/{id}`)

### Social Summarizer (`/api/social-summarizer`)

Same shape as Summarizer above, scraped social media posts instead of GDELT news; all under one
authenticated caller's own account (`Depends(require_user)`), no digest-disabled switch.

- **GET /api/social-summarizer/platforms** — the 14 known platform keys
- **POST /api/social-summarizer/generate-report** — `{keyword, start_date, end_date, handles,
  channels, limit, depth, mode}` → `{count, summary, events: [], all_sources, keyword,
  start_date, end_date}` — everything is in `all_sources` (flat, one entry per matched post),
  unlike the News response's separate `events`/`summary_sources` split
- **POST /api/social-summarizer/send-report** — emails an already-generated report
- **/api/social-summarizer/handles**, **/handles/{platform}**, **POST /handles/custom**,
  **DELETE /handles/custom/{id}** — the per-platform saved handle library
  (`sm_platform_handles`, auto-synced from a seed list on first use)
- **/api/social-summarizer/digest/** — `settings` (GET/PUT), `enabled` (POST), `run-now`,
  `history`, `history/{id}` (DELETE) — per caller, not global
- **/api/social-summarizer/alert-sessions** — per-caller scheduled alerts (CRUD, `run-now`,
  `{id}/history`); **hard delete**, unlike News's soft delete

### S2 Grid (`/api/s2`)

All GET unless noted. `meta`, `roots`, `codes`, `countries`, `grid`, `map`, `events`,
`location`, `series`, `news`, `alerts/users`, `alerts/rules`, `alerts/log`; POST
`alerts/rules`, `alerts/rules/delete`, `alerts/test`.

Handlers take `parse_qs`-shaped params, so repeated keys matter (`roots=13&roots=14`). Note the
rule-creation body uses `root_codes` / `event_codes`, **not** the `roots` / `codes` names the
map endpoints take as query parameters.

**Date scope of the data endpoints (taxonomy v4.1, since 2026-11-10).** `date_from` / `date_to`
(`YYYY-MM-DD`, S2/IST days) select a **From–To range**; it wins over `all`, `span` and `date`, so
precedence is `date_from/date_to` > `all` > `span` > `date`. One missing end means a single day, a
reversed pair is swapped, and a range over `MAX_RANGE_DAYS` (92) keeps its end day and loses its oldest
days. `service_v41._date_filter` resolves it for `map`, `events`, `taxa`, `countries`, `sources` and
`news`; `_window` resolves it for `series` (key `"range"`, bucket 1 h up to 7 days, then 3 h / 6 h / 12 h /
1 day at 21 / 30 / 60 / more days). Counts over a range are **distinct articles**, not the sum of daily
counts. The frontend (`lib/dateRange.js`, `lib/params.js:dateScopeParams`) sends the range in v4.1 and
no longer sends `span`; the Metrics preset buttons (Event day … 3 mo) just fill From/To.

**The thematic S2 source is retired (2026-11-12).** `config.s2_source()` always returns `v41`: `S2_SOURCE` unset means
v41, and a stale `S2_SOURCE=thematic` is served as v41 with one warning in the log (it never raises, so it cannot stop
`unified_api` from starting). The `gdelt` schemas `filtered` and `mention_cache` (thematic only) and the 16 experiment
schemas are no longer read by any served route, startup task or background thread; `tests/test_no_dropped_schema_refs.py`
proves that statically, so do not add a reader. `service.py` still holds the old thematic functions (listed in that test,
`RETIRED_THEMATIC_FUNCTIONS`); they are unreachable and can be deleted. The `gdelt` database now holds only `ref` (CAMEO labels), `alerts` (legacy alert routes and `alerts.users`), `alerts_v41`,
and the frozen `filtered_ecv2_prod` / `filtered_ecv2_prod_metrics`, which **nothing served reads any more** (2026-11-12): the
Summarizer's event dates/times come from `raw.gdelt_events` in `shaktidb_news` (identical `dateadded`, live, converted to IST
before any comparison or display), its country list from `tmc.m_geo_metrics` (+ 8 small territories with no events), and the
thematic series warmer is no longer started. The gdelt `raw` schema, the 16 experiment schemas, `filtered` and `mention_cache`
were dropped on 2026-11-12 (no dump). Only `validation_backend/gazetteer_load.py` (a manual script) still names
`filtered_ecv2_prod_metrics.geo_dim`. All Summarizer timestamps (`published_time`, dates, mention/event times) are IST (`+05:30`). The rollback of an S2 change is the previous image tag, no longer `S2_SOURCE=thematic`.

**Priority sources (taxonomy v4.1, since 2026-11-11).** Each account can save its own list of site hosts that
becomes the Source filter's starting value on every page load. Stored server-side in
`<S2_ALERTS_V41_SCHEMA>.user_source_priority (user_id PK, sources TEXT[], updated_at)` (created at startup by
`service_v41.ensure_prefs_schema()` whenever `S2_SOURCE=v41`, independent of `S2_ALERTS_V41`); read/written by
`GET|POST /api/s2/prefs/source-priority` (`POST {sources:[...]}` replaces, `[]` clears). The account comes **only
from the bearer token** (`_uid(user)`); no parameter can name another account, so one user's list is never visible
to or applied for another. Hosts are normalised exactly like the request filter (`_norm_host`, `SOURCE_SHAPE`,
cap `MAX_SOURCES`). It is a **default, not a lock**: a On/Off switch in the Source block turns it off for the session,
and `filters.prioritySources` (frontend) makes a date change fall back to the priority instead of clearing the
ticks. The data endpoints are untouched (the priority is an ordinary `sources=` filter). **Alert rules, digests and
e-mails ignore it** (rules have no source field).

### Social Monitoring (`/api/socialmon`)

The whole standalone API, prefix-stripped. **Current (v2 on Chaisvr, 08/12/2026): the Social Monitoring view calls it** — the page is the
self-hosted static build `vendor/social-monitoring-frontend` served at `/social-app/`, whose `/api` goes to this backend (the older text
here, "nothing calls it / iframe of the separate deployment", describes the pre-v2 fork). It reads `landing_social`: the central
`platform_log_entries` / `scraper_runs` (written by the crawlers' `scraper_run_logger.py`, which needs the 3 functions in
`collectors/deploy/compose/landing/social_functions.sql`) and each platform's own `*_pipeline_run` table (Truth Social's is
`truthsocial_pipeline_run`, mapped in `services/truthsocial_service.py`). Statistics date ranges are IST days
(`collected_since_sql` / `ist_start`). Runbook and rollback: `docs/v2/RUNBOOK_monitoring_pipeline.md`.

`GET /api/socialmon/api/platforms/{platform}/overview` covers eleven platforms. Two response
shapes are current — a bare pipeline array (YouTube) and `{executive, pipelines}` (most others)
— and each page handles its own; there is no shared normaliser.

### News Monitoring (`/api/newsmon`)

`backend/newsmon_backend/` (the standalone monitoring-ui backend), prefix-stripped like socialmon, so its own `/api/...` routes are
reached as `/api/newsmon/api/...` (e.g. `/api/newsmon/api/dashboard`, `/api/newsmon/api/website-scraper/sources`). **Auth:** every route
needs a platform sign-in (`auth.deps.require_user`); every POST/PATCH/DELETE and `/website-scraper/diagnostics` also need
`require_admin`. `NEWSMON_DEV_NOAUTH=1` lifts both for standalone local testing only. It monitors SATP, GDELT and Trusted Source from
the news database (**the default**: `newsmon_backend/__init__.py` builds `NEWS_DB_URL` from the platform's `NEWS_PG_*`, sets `DB_SOURCES=ts,satp,gdelt`
and `TS_SITES_STORE=db`, so the Sources tab edits `raw.trusted_source_sites`, the list the scraper reads; any of the three set in `.env` wins; the container has no
`/home/sherya/...` log folders, so this is the mode that works in Docker), **or**, if the database is not configured, log folders (`SATP_LOG_DIR`, `GDELT_LOG_DIR`, mount them in `docker-compose.yml`), plus the scraper's
API (`WEBSITE_SCRAPER_API`, `TS_API_EMAIL`, `TS_API_PASSWORD`); see `backend/newsmon_backend/env.example` and `TRUSTED_SOURCE_SETUP.md`.
The first call after a restart of `/today` takes ~20 s (a large aggregate query); the warmer then keeps it at ~20 ms. A background cache warmer starts only when one of those is configured (`NEWSMON_ENABLED=0` forces it off). Its e-mail alerts stay off
unless `ALERT_EMAIL_ENABLED=1`; they read `SMTP_*`, which this backend's `.env` also carries for other features. Tests:
`pytest backend/tests/newsmon`.

**Backfill / retry rules (2026-12-08, `db_source.py`, `workspace.py`, `narrative.py`):** a GDELT run is bucketed under the IST day of its
data window (`window_start`), not of when it ran (late windows carry `processed_late`); a failed attempt is dropped when a later attempt of
the same `(window_start, window_end)` succeeded (`supersede_gdelt_attempts`); Trusted Source counts a site once per run by its last `SITE` line
(`_final_site_results_sql`), reads PARTIAL_SUCCESS/BLOCKED, credits articles to a run up to the next run's start, and lists scheduler
`SLOT MISSED` lines (pipeline `trusted_sources_scheduler`, never counted as runs) as `missed_slots` on `/website-scraper/day`; SATP day tiles add
"Items dated this day"; SKIPPED is counted from the final pass only. Tests: `backend/tests/newsmon/test_backfill_views.py`.

### Feedback (`/api/feedback`)

- **POST /api/feedback** — `{ease_of_use, satisfaction, found_information, has_issue, issue,
  improvements}`, any authenticated account. The first three are closed sets, enforced as
  Pydantic `Literal`s *and* CHECK constraints; `issue` is required when `has_issue` is true, the
  same way. Neither `name` nor `rating` is accepted any more: the submitter comes from the token
  (it always did), and `rating` is derived from `satisfaction` (Very Satisfied = 5 … Very
  Dissatisfied = 1) so the legacy 1–5 column and its CHECK keep working. The four survey columns
  were added to `app_feedback` with `DEFAULT ''`, so rows from the older three-field form still
  read back. The current form also posts the ten chatbot-evaluation ratings, two free-text
  answers and an optional screenshot (data URL).
- **GET /api/feedback?limit=** — admin only, newest first, capped at 500. **No UI consumes it**
  (35 rows existed on 2026-10-03 with no way to read them in the app).

After the insert commits, `feedback_backend/notifier.py` best-effort emails one
fixed inbox (`FEEDBACK_NOTIFY_EMAIL` in `backend/.env`) through the same SMTP
account `s2grid_backend`'s alert mailer uses (`ALERT_SMTP_*`). Either var blank
means the send is silently skipped — the row is already saved by the time this
runs, so a dead or unconfigured mail server never turns a successful
submission into a failed request.

See `API.md` for the full reference with all endpoints and response schemas.

## Key Quirks and Known Issues

1. **No pgvector ANN indexing** — `CREATE INDEX ... USING hnsw|ivfflat` crashes this Postgres host. Retrieval uses client-side FAISS instead.

2. **Conversation memory: both stores persist** — the social store is Postgres-backed
   (`social_media_service/.../infrastructure/session_store.py`, migrations under
   `social_media_service/migrations/`), and so is the news store
   (`news_backend/services/session_store.py` over `news_backend/migrations/news_history.sql`).
   Both survive a container restart. The two are separate and unshared. (Earlier notes said
   the news store was in-memory; that is no longer true.)

3. **Session store concurrency.** The social store (live `social_media_service/`) checks
   ownership before any write; the legacy `app/` store serialised requests with `SELECT FOR
   UPDATE` plus a `(session_id, turn_id)` primary key (not re-verified for the new service).
   The news store has `PRIMARY KEY (session_id, turn_id)` and `UNIQUE (session_id, sequence)`,
   but `_next_sequence()` takes `MAX(sequence)+1` without a row lock, so two concurrent turns
   for one session can collide on that unique constraint rather than silently overwrite
   (from reading the code; not exercised at runtime). Acceptable for typical
   one-request-per-session chat.

4. **Committed credential in git history** — `app/ingestion/migrate_linkedin_gap.py` hardcodes a username/password for a different system's database. The credential is in git history, so it needs rotation and env-config migration.

5. **Frontend API proxy target** — `vite.config.js` proxies `/api` to `VITE_API_TARGET`, defaulting to **`http://localhost:8302`** (the revamp project's backend on this host). Set `VITE_API_TARGET=http://localhost:8300` for this fork's backend.

6. **No token revocation** — access tokens are stateless HS256 JWTs with no denylist, so a stolen token stays valid until it expires (`AUTH_TOKEN_TTL_SECONDS`, default 8h). Disabling an account still takes effect immediately because `auth/deps.py` re-reads the row on every request; rotating `AUTH_JWT_SECRET` invalidates every outstanding token at once.

7. **No login rate limiting** — PBKDF2 at 200k iterations makes each attempt cost ~100ms, which is a weak natural throttle and the only one there is.

8. **Unauthenticated endpoints** — `GET /api/news/recent` (unused, and broken since 2026-08-18) and `POST /api/country/coordinates` are open, as is the state-mutating `POST /admin/reload-index` on the social app. **Also open:** all of `/api/s2/*` including alert-rule create/delete (#10); ADS-B's rule update/reset via `get_optional_admin`'s synthetic admin, plus `/api/watchlist` and `/api/aircraft/registry/override` (ADS-B Backend above). News chat history/delete endpoints require a token but don't check who owns the `session_id`; Social's do, except for legacy NULL-owner sessions.

9. **The S2 grid's config is required, not optional — it is the landing page.** `S2_PG_DSN` and
   `S2_TAXONOMY_JSON` are set in `backend/.env`; without the DSN every panel on `/` reports an
   error and the alert poller stays off (`config.alerts_enabled()` returns False with no DSN).
   The DSN points at the same GDELT Postgres the standalone `S2_Grid/` project used
   (`filtered.filtered_table`, `filtered_ecv2_prod_metrics.*`, plus the `alerts`
   schema this backend creates). The raw GDELT feed (mentions, GKG titles, events) is **not** read from
   there any more (2026-11-12): `service.py` and the Summarizer read `raw.gdelt_events/gdelt_mentions/gdelt_gkg`
   in `shaktidb_news` (`S2_NEWS_DSN`, else `S2_PG_DSN` with the database swapped). `S2_TAXONOMY_JSON` points at `data/gdelt_event_codes.json` —
   a relative value is resolved against `backend/`, not the process cwd, so uvicorn, pytest and
   the container all find the same file. Without it, roots 21-39 (which exist in no CAMEO
   reference table) fall back to `ref.cameo_event_code` and show up unnamed.

10. **`/api/s2` endpoints are unauthenticated, and nothing relies on that any more.** The
    ported handlers carry no auth dependency, matching the standalone app they came from. `/`
    used to be served without a session; it is now behind `ProtectedRoute`, so the frontend no
    longer needs the API to be open. The routes are read-only apart from `alerts/*`, which can
    create and delete alert rules, so an anonymous caller can still create and delete alert rules.
    Adding `Depends(require_user)` in `s2grid_backend/main.py` (the frontend's `s2Get`/`s2Post`
    would then need to send the bearer token) or gating just `alerts/*` closes it.

11. **Import-time config is now forbidden in child backends.** `unified_api` imports all six at
    process start, so a module that validates credentials at import would take the whole
    platform down — and would break the offline test suite, which imports `unified_api` with no
    `.env` at all. `socialmon_backend/database.py` (lazy engine) and
    `services/auth_service.py` (lazy JWT secret) were changed for this; keep new code the same
    way.

12. **Social monitoring has two user stores.** Its own `users` table plus the platform's
    `app_users`. `socialmon_backend/dependencies.py` tries the platform's token first so
    analysts sign in once, then falls back to its own scheme. Roles happen to use the same
    `admin` / `user` strings in both.

13. **A failed platform-user lookup is a 503, never a 401 — and the auth pool queues.** These
    two go together, and the second is why the first matters. `auth/user_store.py` keeps a
    4-connection pool, and psycopg2's `ThreadedConnectionPool.getconn()` *raises* the moment
    all four are checked out rather than waiting. Because `_platform_user` treated any lookup
    failure as "this token isn't ours", that PoolError fell through to socialmon's own scheme
    and reached the browser as **401 Not authenticated with a perfectly valid token** — first
    seen when the Social Monitoring dashboard opened, which fans out ten platform overviews at
    once and had two of them fail. Two fixes: `_acquire()` now waits up to 5s for a
    connection instead of raising, `minconn` matches `maxconn` so a released connection is
    kept rather than closed and re-dialled, and `_platform_user` raises 503 for a genuine
    lookup failure. Measured: 40 concurrent authenticated requests went from 8 successes and
    32 spurious 401s to 40/40. Keep the distinction — "cannot verify" must never be reported
    as "not authenticated". **The frontend doesn't honour it yet:** `AuthContext.jsx` signs the
    user out on *any* `/api/auth/me` failure, including a network error or that 503 (verified
    in a browser 2026-10-03).

14. **Dates and time zones (rule since 2026-10-09).** Every displayed date is `dd/mm/yyyy`, every
    time 24-hour with its zone label (`09/10/2026 14:05 IST`), via `src/lib/dateFormat.js` only --
    never `toLocaleString`. The zone is the **user's choice per module** (clock button at the bottom
    of the nav rail; `src/lib/timezone.jsx`, localStorage `module_tz:<user id>`, **default UTC, except IST for the
    Report Generator (`summarizer`) and S2 Grid (`instability`)** -- `defaultTzFor()` in `src/lib/dateFormat.js`; only a pick
    that differs from the module's default is stored).
    Changing it remounts the page so memoised/drawn timestamps update. It is display-only: alert
    sessions and the daily digest keep the zone they were set in and are shown converted
    ("18:30 UTC (set as 00:00 IST)"); a new alert session is created in IST (not the viewer's display zone).
    **S2 days are IST days (2026-10-18):** the S2 read connections run with `TimeZone=S2_DAY_TZ` (default
    Asia/Kolkata; `s2grid_backend/config.py:s2_day_tz`), so the date picker, the `DATEADDED` anchor, spans and the tier
    alerts' "today" all cut at IST midnight. `hour_bucket` is hourly in UTC, so the bucket that straddles IST midnight
    (18:00 UTC) belongs to the earlier IST day. The Report Generator reads its date strings as IST days
    (`SUMMARIZER_DAY_TZ`), so its "today" is an IST day whatever zone is displayed. ADS-B still queries UTC days.
    Native `<input type="date|datetime-local|time">` is replaced by `src/components/DateInput.jsx`
    (dd/mm/yyyy text + the browser calendar, same value/onChange contract). Emails (S2 alerts,
    report, digest, alert sessions, ADS-B alerts, feedback) use the same format; CSV/Excel exports
    stay ISO; chatbot answers are not converted yet. Audit: `docs/DATE_TIME_FORMAT_AUDIT_2026-10-09.md`.
    Still true: about 20 date pickers compute "today" with `toISOString()` (UTC), so between 00:00
    and 05:30 IST they default to yesterday; ADS-B time-travel builds its window in local time
    against a UTC timeline (−5h30 for IST users).

15. **Mock data in production UI.** The five AppShell modules (Social Media, News Media, Night
    Light, Propaganda, Maritime) render hardcoded stats and detections, and `SystemAlerts` /
    `NewsMediaNotifications` invent "critical" alerts and headlines on a timer. Several status
    badges ("AI ONLINE", "Pipeline Active", ADS-B "Data Health" freshness) are hardcoded too.

## Debugging

**Backend health and status:**
```bash
curl http://localhost:8300/health
curl http://localhost:8300/docs       # Swagger UI
```

**Container networking issues** (Docker Desktop on Windows NATs through WSL2):
```bash
docker compose exec backend python -c "
import socket
for h,p in [('10.10.116.215',13366), ('192.168.200.22',11450)]:
  try: socket.create_connection((h,p), 5); print(h,p,'OK')
  except Exception as e: print(h,p,'FAIL', e)
"
```

**Re-run ingestion after new data lands:**
```bash
cd backend
python -m app.ingestion.embed_ingest        # embeds new rows (WRITES)
python -m app.ingestion.build_faiss_index   # rebuilds index (WRITES)
```

**View full pipeline details:**
Set `API_DEBUG=true` in `.env` to include `run_stats` (plan, per-stage internals) in every response.
