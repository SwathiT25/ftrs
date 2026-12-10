# Frontend Audit — Bugs and UI/UX Review

**Repo:** `Fotress_SNSF-fork` · **Branch:** `Dev` @ `5a733b0` · **Date:** 2026-10-03
**Scope:** everything under `src/` — 140 files, 41,784 lines (JS/JSX/CSS), plus `index.html`, `vite.config.js` and `package.json` where they affect the UI.

---

## 1. Summary

| | Count |
|---|---|
| Bugs found | **97** (11 high, 55 medium, 31 low). §3 holds the first pass (48); §9 adds 49 from the line-by-line ADS-B pass and the browser runs |
| Security-relevant frontend issues | 11 (included in the bug count), plus 4 backend issues found while tracing (§3.4, §9.4) |
| UI/UX findings | 40+, grouped into 9 themes (§5), plus ADS-B specifics (§9.5) |
| Confirmed in a real browser | **27 bugs**: 11 with a mocked session (§10.2), 7 as the real test account (§10.5), and 9 more with real S2/Summarizer data after the env update (§10.6) |
| `oxlint` | **2 errors** (rules-of-hooks), 12 `exhaustive-deps`, 112 unused-vars, 4 other |
| Dead code | **~4,300 lines** in files or components that never render (§9.6); **21 of 28** runtime npm deps are never imported |
| Production build | **Passes** after `npm install --legacy-peer-deps`: 1,538 modules in 9 s. Entry chunk is **1.32 MB (372 kB gzip)**, and jsPDF (593 kB) is preloaded on every page, login included (§10.1) |
| `npm audit` | 8 vulnerabilities: 1 critical (`maplibre-gl`, which is never imported), 4 high (incl. `vite`, `react-router`), 2 moderate, 1 low; all have fixes |

### Top 12 to fix first

| # | Issue | Why it matters |
|---|---|---|
| H1 | Chat **"New chat" does not start a new session.** The old session id stays in localStorage and goes out with the next message. *Reproduced in the browser* | Analysts think they have a clean context and they don't. The LLM keeps answering against the previous conversation |
| H2 | **Chat sessions leak between accounts** on a shared browser. Session ids are per-browser, not per-user, are not cleared on logout, and the backend never checks who owns a session | User B sees User A's chat history and carries on A's conversation |
| AH1 | **ADS-B treats many foreign aircraft as Indian, and suppresses their border alerts.** UK hex blocks `40`–`43`, the `60` block, Turkmenistan Airlines (`TUA`), any callsign starting `AI`, and in the map colouring any flight to or from India all count as "Indian". The border-violation colouring and anomaly list then drop them | A UK-registered, Turkmen or India-bound foreign aircraft breaching the border is not shown red, and its boundary anomalies are hidden |
| AH4 | **The ADS-B "request password change" sends and stores the new password in plaintext**, and the change-request list endpoints return it | Plaintext passwords sit in `user_change_requests` and are shown to whoever lists the requests |
| H3 | **ADS-B time-travel queries the wrong time window.** The timeline is UTC; the fetch builds its window in browser-local time. *Reproduced against the real backend: timeline 12:41 UTC → request window 06:56–07:26Z* | For every IST user, historical playback shows aircraft from 5h30m earlier than the time on screen |
| AH2 | **ADS-B invents border distance and "Inside Airspace / DOMESTIC"** from a lat/lon rectangle whenever the backend has no value, without saying so | An aircraft over Lahore, Kathmandu or Dhaka is reported as inside Indian airspace and domestic |
| AH5 | **ADS-B plots fabricated aircraft on the live map**: missing border-incident coordinates default to Delhi IGI; clicking an alert with no position draws a "military" aircraft at the centre of India at 30,000 ft / 450 kt; case-study demos are injected into the live map unlabelled | The operational map shows aircraft that are not there |
| AH3 | **The ADS-B critical banner never fires for squawk 7500 (hijack) or 7600 (radio failure)**, only 7700, because of an upper/lower-case status mismatch | The most serious transponder codes get no banner |
| H5 | **Daily Digest drops the saved event-code filters** on load. *Reproduced in the browser, even with the filters endpoint answering instantly*. The next Save widens the digest | The scheduled email covers far more than configured, and nothing says so |
| H4 | **Fabricated alerts, news and statistics** on 5 module pages; random "critical" alerts every 18 s. *Reproduced: 2 → 3 CRITICAL within 19 s* | Made-up "critical" alerts erode trust in the real ones |
| H6 | **The Social Monitoring auto-login design puts a shared password in the public JS bundle.** It is unconfigured today, so the page always shows "unreachable" | Once configured, anyone who can load `/assets/*.js` gets the credential |
| M17 | Any failure of `/api/auth/me` signs the user out, including a network blip or a 503. *Reproduced with the real account* | A transient backend hiccup at page load throws analysts back to the login screen. This contradicts CLAUDE.md quirk #13 |

Also urgent, on the backend: `adsb_backend`'s `get_optional_admin` (`main_v3.py:3043`) **returns a synthetic admin whenever authentication fails**, so every ADS-B rule update/reset endpoint behind it is effectively unauthenticated (§9.4).

---

## 2. Method

- **Read line by line:** `router.jsx`, `main.jsx`, all of `auth/`, `layout/`, `data/`, `lib/`, `components/`, `S2Grid/` (all 14 files), `Summarizer/` (all), `Login/`, `SocialMonitor/`, `Feedback/`, `UserProfile/`, the core of `UserManagement/` and `AdminUserTracking/`, and the ADS-B app shell (`App.jsx`, `apiBase.js`, `routes.js`, `FlightContext.jsx`, `AircraftLayer.jsx`, `lib/api.js`, the relevant parts of `RuleBuilder.jsx`, `Chatbot.jsx`, `TimeBar.jsx` and `FlightCard.jsx`).
- **Second pass, line by line:** the rest of the ADS-B app: `FlightContext` (all), `WorldMap`, `Map/index`, `Dashboard`, `flightUtils`, the Sidebar and its panels, `DetailPanel` and all five tabs, `TimeBar`, `Navbar`, `SidebarNav`, `ThemeContext`, `StatusBar`, `Chat` and `Chatbot`, `Statistics` (all of its rendered sections), `RuleBuilder` (logic and render), `UserPreferencesWindow`, ADS-B `UserProfile`, the modals, and `lib/api.js`. **Not read in full:** files that never render (`AdminPanel`, ADS-B `Login`, `CustomDateRangePicker`, `Sparkline`; §9.6) and static content (`ruleDocs.js`, case-study copy).
- **Verified against the backend** wherever the frontend's behaviour depends on it: alert-log limit, `tiers` semantics, chat-history ownership, the ADS-B rules/forgot-password/change-request routes, `unified_api`'s bare-path aliases, `get_optional_admin`.
- **Build and browser:** `npm install --legacy-peer-deps`, a production build, and `vite preview` (`vite dev` cannot start on this host; §11) proxied to the fork backend on `:8300`. Headless Chrome (puppeteer-core) ran two passes: signed out against the real backend, and with a mocked admin session where every `/api` call was answered in-browser, so nothing was written to the shared database. Results are in §10.
- **Tools:** `npx oxlint`, `npm audit`, a WCAG contrast calculation on the theme tokens, and grep metrics for accessibility hygiene.
- **Tags:** **Confirmed** means traced end to end in code or flagged by lint. **Plausible** means the code path is wrong but whether it shows depends on runtime data or backend behaviour.

---

## 3. Bugs

### 3.1 High

| ID | Where | Bug | Failure scenario | Fix | Tag |
|---|---|---|---|---|---|
| H1 | [chatEndpoints.js:122](../src/data/chatEndpoints.js#L122), [FloatingChatBox.jsx:194](../src/layout/FloatingChatBox.jsx#L194), [:333](../src/layout/FloatingChatBox.jsx#L333) | `persistSessionId(key, null)` returns early on a falsy id, so "New chat" never removes `session_id_<KEY>`. `handleSend` then reads the id back out of storage | Click New chat and ask a new question. The request carries the old `session_id`, and the backend answers with the previous turns as context | Make `persistSessionId` call `removeItem` when the id is null, or add a `clearSessionId()` | Confirmed (browser) |
| H2 | [chatEndpoints.js:110-128](../src/data/chatEndpoints.js#L110-L128), [AuthContext.jsx:23-52](../src/auth/AuthContext.jsx#L23-L52); backend `news_backend/routers/chat.py:457`, `social_media_service/modules/social/infrastructure/session_store.py:157-170` | Session keys are global per browser (`session_id_SOCIALBOT` / `session_id_AIPARTNER`), and `logout()` doesn't clear them. **News** history/delete check no ownership. *Corrected after review:* the live **Social** service (`social_media_service/`, not the legacy `app/api.py` first cited here) is owner-scoped, but legacy NULL-owner sessions are readable by anyone and claimed by the first writer | A shares a workstation with B. A logs out and B logs in. B continues A's News conversation and can read its history; a Social session works only if it predates ownership (NULL owner) | Frontend: key session ids by `user.id` and clear them in `logout()`. Backend: add an owner to News sessions (migration, needs approval) and decide the policy for NULL-owner Social rows | Confirmed (code; corrected) |
| H3 | [FlightContext.jsx:238](../src/pages/AdsBData/app/context/FlightContext.jsx#L238) vs [TimeBar.jsx:252-260](../src/pages/AdsBData/app/components/TimeBar.jsx#L252-L260) | `viewDate` is UTC midnight and `viewMinutes` are UTC minutes (TimeBar labels them "UTC"). `fetchHistorical` builds `new Date(y, m, d, 0, minutes)` in **local** time | An IST analyst scrubs to 12:00 UTC. The query window is centred on 12:00 IST = 06:30 UTC, so every frame of historical playback is 5h30m off | Build the centre with `Date.UTC(...)` | Confirmed |
| H4 | [SystemAlerts.jsx:12-21](../src/layout/SystemAlerts.jsx#L12-L21), [NewsMediaNotifications.jsx:10-23](../src/layout/NewsMediaNotifications.jsx#L10-L23), [ModuleDashboard.jsx](../src/pages/ModuleDashboard.jsx), [modules.js](../src/data/modules.js) (`MOCK_ALERTS`, `MOCK_NEWS`, `stats`) | Every `AppShell` page (Social Media, News Media, Night Light, Propaganda, GenAI Maritime) shows hardcoded "Events Today 14,823", fake detections, fake pipeline health, and **randomly generated critical alerts** every 18 s and news every 12 s | An analyst sees "⚑ CRITICAL · PROP · High-confidence propaganda content flagged — 47 articles" that never happened | Remove the mocks, or label them "DEMO" behind a flag; wire real counts where an endpoint exists | Confirmed (browser) |
| H5 | [DailyDigest.jsx:79-120](../src/pages/Summarizer/DailyDigest.jsx#L79-L120), [:128-136](../src/pages/Summarizer/DailyDigest.jsx#L128-L136) | The pruning effect removes any event code whose root isn't in `filterOptions.events`. If `/digest/settings` resolves before `/digest/filters` (or filters fails), `events` is still `[]` and every saved event code is pruned | Open Daily Digest, change only the send time, click Save. The digest now runs with no event-code filter and emails everything under the ticked roots | Prune only once `filterOptions` has loaded; keep codes when the filters call fails | Confirmed (browser; happens even when both requests answer instantly) |
| H6 | [SocialMonitor/endpoints.js:37-40](../src/pages/SocialMonitor/endpoints.js#L37-L40), [useSocialAppSession.js](../src/pages/SocialMonitor/useSocialAppSession.js), [vite.config.js:90-96](../vite.config.js#L90-L96) | Auto-login posts `VITE_SOCIAL_APP_EMAIL/PASSWORD`, and Vite inlines `VITE_*` into the bundle, which is served to unauthenticated visitors. The dev proxy also strips CSP and `X-Frame-Options` from the upstream. Today `.env` has no password, so the page always lands on "unreachable" | Set the password, build, and anyone can read it out of `/assets/index-*.js` | Do the token exchange server-side (a backend endpoint that mints the upstream token for an authenticated admin), or finish the in-tree port CLAUDE.md describes | Confirmed (design) |

### 3.2 Medium

| ID | Where | Bug | Failure scenario / impact | Tag |
|---|---|---|---|---|
| M1 | [S2Grid.jsx:637, 836](../src/pages/S2Grid/S2Grid.jsx#L836) | The bell's unread count is `log.length - seenCount`. The log is only fetched while the panel is open (`enabled: panelOpen`), the backend caps it at 50 (`service.py:3381`), and `seenCount` lives in memory | Shows 50 unread on every page load. After "mark seen" it shows 0 for good once 50 entries exist, because the length never changes again. No alert ever reaches you while the panel is closed | Confirmed |
| M2 | [S2Grid.jsx:300, 331, 558](../src/pages/S2Grid/S2Grid.jsx#L558) | `cellScopeParams(selection.cell, mapData?.level)` uses the **current** map level, not the level the cell was clicked at | Click a level-6 cell, then zoom in. Series, events and news re-query with that cell's token but `clevel=8`, so the scope is wrong or empty | Plausible |
| M3 | [useS2Data.js:25-55](../src/pages/S2Grid/useS2Data.js) | When `enabled` turns false or the URL goes null, the old `data` stays, and `loading` can stay `true` forever: the cleanup sets `cancelled`, so `finally` never clears it | Tick root 14, then untick it. The event-code list still shows root 14's codes, and they can be ticked. Clearing a selection mid-fetch can also leave a permanent "loading…" | Confirmed |
| M4 | [GoldsteinThresholdBar.jsx:28-29](../src/pages/S2Grid/GoldsteinThresholdBar.jsx#L28-L29) (also the Weighted and Aggregation bars) → [S2Grid.jsx:214-256](../src/pages/S2Grid/S2Grid.jsx#L214-L256) | Each slider tick changes `filters`. Only the map URL is debounced; `meta`, `series` and the `events` list re-query on every tick | Dragging a threshold fires dozens of aborted heavy SQL queries | Confirmed |
| M5 | [AircraftLayer.jsx:455-466](../src/pages/AdsBData/app/components/Map/AircraftLayer.jsx#L455-L466) | An existing marker's icon and tooltip are rebuilt only when selection or watchlist status changes. The icon encodes heading (`createAircraftIcon`, line 200) | Every aircraft keeps the heading it had when first drawn, and the hover tooltip shows the first-seen altitude and speed forever | Confirmed |
| M6 | [FlightContext.jsx:130-232](../src/pages/AdsBData/app/context/FlightContext.jsx#L130-L232) | `fetchLive` reads `selectedId` and `isLive` but its deps are `[pushPath, setBounds]` (lint confirms), so they are always `null`/`true` | The "keep the selected aircraft when it drops out of the live feed" branch never runs. The selected aircraft disappears from the map | Confirmed |
| M7 | [FlightContext.jsx:236-265, 360-390](../src/pages/AdsBData/app/context/FlightContext.jsx#L360-L390) | Playback advances every 300–600 ms and each step fires `getHistorical` with no abort or sequence guard | On a slow backend, responses land out of order and the map jumps backwards. The request rate equals the tick rate | Confirmed |
| M8 | [FloatingChatBox.jsx:380-395](../src/layout/FloatingChatBox.jsx#L380-L395), [useDraggableBubble.js:65-97](../src/layout/useDraggableBubble.js#L65-L97) | The launcher opens only from `pointerdown`/`pointerup`. There is no `onClick`, so Enter or Space on the focused button does nothing | Keyboard and screen-reader users cannot open the chat | Confirmed (browser: Enter and Space both leave it closed) |
| M9 | [FloatingChatBox.jsx:348](../src/layout/FloatingChatBox.jsx#L348) | `if (key === chatKey)` compares two values captured by the same closure, so it is always true | Ask in Social, switch to News before the reply lands. The News mode's `sessionId` state becomes the Social id, and History then calls `/api/sessions/<social-id>/history` | Confirmed |
| M10 | [router.jsx:52](../src/router.jsx#L52) vs [SideNavBar.jsx:131](../src/layout/SideNavBar.jsx#L131) | The router treats `allowed_modules: []` as unrestricted; the nav treats it as "nothing allowed" | A user whose every module is disabled or kill-switched sees no ADS-B, Satellite or Summarizer in the nav but can open all of them by URL. The gate fails open | Plausible (needs the backend to return `[]`) |
| M11 | [router.jsx:169-228](../src/router.jsx#L169-L228) | There is no `*` route inside `AppLayout` | Any mistyped or stale URL renders the nav rail beside an empty page, with no 404 and no way back | Confirmed (browser) |
| M12 | [Summarizer.jsx:32, 49](../src/pages/Summarizer/Summarizer.jsx#L32) | Tabs mount and unmount their components | Start a "Complete Data" report (1–2 min), glance at Daily Digest, come back: the report and the in-flight result are gone. There is no cancel either | Confirmed |
| M13 | [ReportGenerator.jsx:164](../src/pages/Summarizer/ReportGenerator.jsx#L164) | The PDF writes the LLM's **raw markdown** (`**`, `##`, `#3`) through jsPDF Helvetica | Exported PDFs are full of markdown syntax. Hindi, Urdu or Chinese headlines come out as garbage glyphs | Confirmed |
| M14 | [RuleBuilder.jsx:612](../src/pages/AdsBData/app/pages/RuleBuilder.jsx#L612) | `api.rules.resetAll` doesn't exist, so it falls back to a raw `fetch` with no auth header and no `res.ok` check | The "All system rules reset to defaults successfully!" banner appears even when the server rejected the call | Confirmed |
| M15 | [FlightCard.jsx:23-25](../src/pages/AdsBData/app/components/Sidebar/FlightCard.jsx#L23-L25) | `useTheme()`/`useFlight()` sit after an early `return null` (oxlint error) | If a mounted card's `flight` goes null, React throws "Rendered fewer hooks than expected" and the sidebar crashes | Confirmed (lint) |
| M16 | `toISOString().slice(0,10)` at ~20 sites: [AdminUserTracking.jsx:57,59,201](../src/pages/AdminUserTracking/AdminUserTracking.jsx#L57), [UserDetailView.jsx:10,14](../src/pages/AdminUserTracking/UserDetailView.jsx#L10), [ChatUsageSummary.jsx:12,16](../src/pages/AdminUserTracking/ChatUsageSummary.jsx#L12), [UserManagement.jsx:1150-1166](../src/pages/UserManagement/UserManagement.jsx#L1150), [flightUtils.js:18](../src/pages/AdsBData/app/lib/flightUtils.js#L18), ADS-B UserProfile/Prefs/DetailPanel tabs | "Today" is computed in UTC | From 00:00 to 05:30 IST, "today" means yesterday, `max=` blocks picking the actual date, and the "Today" preset filters the wrong day | Confirmed |
| M17 | [AuthContext.jsx:76-81](../src/auth/AuthContext.jsx#L76-L81) | Every failure of `/api/auth/me` calls `logout()`, including network errors and 503s | One unreachable request at page load signs everyone out. This contradicts CLAUDE.md quirk #13 ("cannot verify ≠ not authenticated") | Confirmed |
| M18 | [SatelliteImagery.jsx:4](../src/pages/SatelliteImagery/SatelliteImagery.jsx#L4) | Hardcoded `http://192.168.200.26:8096/` iframe with no sandbox and no auth | Blocked as mixed content when the platform is served over HTTPS. Breaks in any other deployment. Bypasses platform auth | Confirmed |
| M19 | [S2LeftPanel.jsx:221-223](../src/pages/S2Grid/S2LeftPanel.jsx#L221-L223) | The legend prints `meta.tiers` (risk-space 0–1) even in Goldstein mode, where the slider just above is in −10..+10 units | Under Goldstein, the legend reads "Normal < 0.4" directly under "Red < −2 / Green > 2" | Confirmed |
| M20 | [FlightContext.jsx:58-71, 176](../src/pages/AdsBData/app/context/FlightContext.jsx#L176) | Toasts are pushed from inside a `setFlights` updater (a side effect; runs twice under StrictMode). The auto-dismiss timer restarts whenever `toasts` changes and the list is never capped | During a burst of border events (one per 5 s poll), the 6 s timer never fires and toasts pile up | Confirmed |
| M21 | [S2Map.jsx:207](../src/pages/S2Grid/S2Map.jsx#L207) | `attributionControl: false` while loading `tile.openstreetmap.org` tiles | Breaks the OSM licence (attribution is mandatory), and OSM's tile policy forbids heavy production use | Confirmed |
| M22 | [S2Map.jsx:512, 593](../src/pages/S2Grid/S2Map.jsx#L593), [charts.js:258-260](../src/pages/S2Grid/charts.js#L258-L260), [AircraftLayer.jsx:150-175](../src/pages/AdsBData/app/components/Map/AircraftLayer.jsx#L150) | Third-party strings (GDELT place names, ADS-B callsigns and registry fields) are interpolated into `innerHTML` and tooltip HTML unescaped. `escapeHtml` exists in S2Map but isn't used for these | Stored HTML injection from an external feed. GDELT names are low-risk but untrusted; callsigns are radio-broadcast | Confirmed (risk low–med) |
| M23 | [FloatingChatBox.jsx:233-243, 549-556](../src/layout/FloatingChatBox.jsx#L549-L556) | The copy says "Click a turn to resume the conversation from here", but every turn replays the whole session | Clicking turn 2 of 10 restores all 10. Misleading | Confirmed |
| M24 | [UserManagement.jsx:292](../src/pages/UserManagement/UserManagement.jsx#L292) | Admin password reset is a `window.prompt`: plaintext on screen, no confirm field, no policy check (`passwordValidator` exists) | Shoulder-surfable. A typo locks the user out | Confirmed |
| M25 | [ForgotPassword.jsx:127](../src/pages/Login/ForgotPassword.jsx#L127) | "No account found with that email" enumerates accounts. The copy also says accounts are admin-created, while the login page offers self-registration | Account enumeration, and contradictory guidance | Confirmed |
| M26 | [Login.jsx:31-49](../src/pages/Login/Login.jsx#L31-L49), [ForgotPassword.jsx:62](../src/pages/Login/ForgotPassword.jsx#L62), [UserManagement.jsx:404](../src/pages/UserManagement/UserManagement.jsx#L404) | The shared password policy (`src/lib/passwordValidator.js`) applies only on the profile page. Register, reset and admin-create check nothing, or only length ≥ 8 | Users learn the rules from a backend error after submitting, if the backend enforces them at all | Confirmed |
| M27 | [apiBase.js:38-44](../src/pages/AdsBData/app/apiBase.js#L38-L44) | `adsbAuthHeaders()` falls back to the `auth_token`, `token` and `access_token` localStorage keys. `auth_token` is the Social-Monitor **shared account** token | When the platform token is absent, ADS-B calls go out under a different system's shared identity | Confirmed |
| M28 | [Feedback.jsx:11](../src/pages/Feedback/Feedback.jsx#L11) | The page picker offers 4 options and omits Instability Analysis (the landing page), Report Generator and Social Monitoring. No admin submissions table exists anywhere in `src/`, though CLAUDE.md says admins see one | Feedback about the most-used page can't be tagged. Submitted feedback can't be read in the UI | Confirmed |
| M29 | S2 rule "delete" ([S2LeftPanel.jsx:588](../src/pages/S2Grid/S2LeftPanel.jsx#L588)), digest history "×" ([DailyDigest.jsx:403-411](../src/pages/Summarizer/DailyDigest.jsx#L403)) | Destructive actions with no confirmation. The S2 endpoints are also unauthenticated, so there is no attribution | One misclick deletes someone else's live alert rule | Confirmed |
| M30 | [AdminUserTracking.jsx:14, 70-110](../src/pages/AdminUserTracking/AdminUserTracking.jsx#L70-L110) | 7 endpoints every 5 s via `Promise.all`, all or nothing. Keeps polling in a hidden tab and while the per-user drill-down is open | One failing endpoint blanks every panel's freshness; that's about 84 req/min per open admin tab | Confirmed |

### 3.3 Low

| ID | Where | Bug |
|---|---|---|
| L1 | [TopBar.jsx:43](../src/layout/TopBar.jsx#L43), [RightMenu.jsx:30,38](../src/layout/RightMenu.jsx#L30), [ModuleDashboard.jsx:32](../src/pages/ModuleDashboard.jsx#L32) | `MOD-0{id}` would render "MOD-010" for module 10. **Latent:** no screen currently shows module 10 through these components (checked in the browser) |
| L2 | [FloatingChatBox.jsx:27-32](../src/layout/FloatingChatBox.jsx#L27-L32) | `GREETING.time` is computed once at module load, so the greeting is stamped with the bundle-load time |
| L3 | [FloatingChatBox.jsx:183-188](../src/layout/FloatingChatBox.jsx#L183-L188) | A global Escape listener closes the drawer even when focus is in another widget, and while History is open |
| L4 | [FloatingChatBox.jsx:648](../src/layout/FloatingChatBox.jsx#L648), [ChatbotPanel.jsx:311](../src/layout/ChatbotPanel.jsx#L311) | Enter sends during IME composition (`isComposing` not checked), so Hindi and other IME input sends half-typed text |
| L5 | [FloatingChatBox.jsx:339-353](../src/layout/FloatingChatBox.jsx#L339-L353) | `data.detail` can be an object, giving "[object Object]". Unknown shapes fall back to `JSON.stringify(data)` in the chat. Every error is labelled "Connection Error: Failed to reach backend API" |
| L6 | [useChatGeometry.js:53](../src/layout/useChatGeometry.js#L53), [useDraggableBubble.js:45](../src/layout/useDraggableBubble.js#L45) | The stored rectangle and position aren't clamped on load. Saved on a big monitor and opened on a laptop, the drawer or bubble is off-screen until a resize event. **Promoted to medium (§10):** reproduced; a bubble saved at 2500,1300 stays there on a 1366×768 screen, so the chat is unreachable until the window is resized |
| L7 | [ChatbotPanel.jsx:130-171](../src/layout/ChatbotPanel.jsx#L130-L171) | Drag is mouse-only (no touch), the window listeners aren't removed if unmounted mid-drag, and the position isn't re-clamped on resize |
| L8 | [S2LeftPanel.jsx:73](../src/pages/S2Grid/S2LeftPanel.jsx#L73) | `set()` spreads the `filters` closure instead of a functional update, so a concurrent `setFilters(prev=>…)` (e.g. the meta-date default) can be overwritten |
| L9 | [S2LeftPanel.jsx:333](../src/pages/S2Grid/S2LeftPanel.jsx#L333), [S2MetricsPanel.jsx:293, 330](../src/pages/S2Grid/S2MetricsPanel.jsx#L293) | Event timestamps are raw UTC slices (sometimes labelled "UTC") while alert and article times beside them are IST |
| L10 | [S2MetricsPanel.jsx:88](../src/pages/S2Grid/S2MetricsPanel.jsx#L88) | The scope label says "everything on the selected day" even when the span is 1–3 months or "All dates" is ticked |
| L11 | [eventUrl.js](../src/pages/S2Grid/eventUrl.js) | Events with no URL get a Google-search fallback keyed on place+description, so distinct events at the same place with the same description are deduped into one row. The search link is also presented as "URL #n" as if it were a source |
| L12 | [S2Map.jsx:402-472](../src/pages/S2Grid/S2Map.jsx#L402-L472) | Any redraw (pan or filter) clears the selected-cell highlight while the panels still show that selection. Clicking empty map doesn't clear the selection |
| L13 | [ReportGenerator.jsx:104-106](../src/pages/Summarizer/ReportGenerator.jsx#L104-L106) | `#(\d+)` also linkifies hashtags ("#2024Elections") and URL fragments inside markdown links |
| L14 | [ReportGenerator.jsx:614](../src/pages/Summarizer/ReportGenerator.jsx#L614) | The summary renders without `remark-gfm`, so tables render as pipes, unlike the chat |
| L15 | [DailyDigest.jsx:209](../src/pages/Summarizer/DailyDigest.jsx#L209) | `if (!loaded) return null` gives a blank tab while settings load. The filter lists say "Loading…" forever if the filters call failed |
| L16 | [AlertSessions.jsx:110-119](../src/pages/Summarizer/AlertSessions.jsx#L110-L119) | An expanded Run History doesn't refresh after "Run now". The run rows are clickable `div`s with no keyboard support |
| L17 | [UserProfile.jsx:151-158](../src/pages/UserProfile/UserProfile.jsx#L151-L158) | When the `/me` refresh lands it resets the name and email the user is typing. `refreshUser` is destructured from `useAuth` but doesn't exist |
| L18 | [MarkdownMessage.jsx:18](../src/components/ui/MarkdownMessage.jsx#L18) | Comment references the deleted `src/pages/Home/AIPartnerPanel.jsx` |

### 3.4 Backend issues noticed while tracing (out of frontend scope, worth a ticket)

- `adsb_backend` `/api/rules/reset*` use `Depends(get_optional_admin)`, so unauthenticated resets may be possible. `/api/watchlist` and `/api/aircraft/registry/override` have no auth dependency at all.
- `adsb_backend` `/api/auth/forgot-password` returns different messages for known and unknown emails, which enumerates accounts.
- Social and news chat history and turn-delete endpoints take any `session_id` from any authenticated user (see H2).

---

## 4. Security summary (frontend)

| Item | Ref |
|---|---|
| Cross-account chat-session leakage on shared browsers | H2 |
| Shared credential shipped in the bundle (Social Monitoring auto-login); proxy strips CSP/XFO | H6 |
| Fail-open module RBAC when `allowed_modules` is `[]` | M10 |
| Unescaped third-party data in `innerHTML`/tooltips | M22 |
| ADS-B requests fall back to another system's shared token | M27 |
| Account enumeration on forgot-password | M25 |
| Plaintext password entry via `window.prompt` | M24 |
| Bearer token in `localStorage` (XSS → full session theft), with no revocation (CLAUDE.md quirk #6). M22 is the XSS vector that makes this matter | — |
| Unauthenticated satellite iframe over plain HTTP to an internal IP | M18 |

---

## 5. UI/UX analysis

### 5.1 Information architecture and navigation

1. **Five modules can't be reached from the UI.** The left rail ([SideNavBar.jsx](../src/layout/SideNavBar.jsx)) links to S2, ADS-B, Satellite, Report Generator, Social Monitoring, Feedback, Profile and the admin pages. `/social-media`, `/news-media`, `/night-light-satellite`, `/propaganda-detection` and `/genai-maritime` appear nowhere in it. They can only be reached from `RightMenu`, which itself only renders on those same pages. In practice they are reachable by URL only.
2. **Four navigation systems** sit side by side: the platform icon rail, `RightMenu` + `LeftSubMenu` (AppShell pages), ADS-B's own navbar + collapsible sidebar, and Summarizer's tab bar. Each looks and behaves differently. **Recommendation:** one rail with text labels (expandable), and per-module secondary navigation in one consistent place, the top tabs.
3. **Names drift for the same thing:**

   | Rail label | Page title | `modules.js` name |
   |---|---|---|
   | News Media Dashboard | Event Summarizer / Report Generator | Report Generator |
   | ADS-B Flight Tracking | (ADS-B navbar) | ADS-B Data |
   | Instability Analysis | Instability Analysis | S2 / "S2 grid" in copy |

   The product brand also varies: "INTEL-OPS" (chat, title tag), "OSINT Intelligence Platform" (TopBar/login), "Fortress". Pick one per concept.
4. **The rail is icon-only and its labels exist only as hover tooltips.** There are no tooltips on keyboard focus and none on touch. Icons are PNGs (two misspelt filenames: `sattilte.png`, `dashbaord2.png`) that can't follow the theme colour.
5. **`LeftSubMenu` items do nothing.** On ModuleDashboard pages, clicking "Face Similarity Search", "Bot Detection" and the rest highlights the item but the content never changes.
6. **Three profile/settings surfaces:** platform `/user-profile`, ADS-B `/adsb-data/profile`, and ADS-B's `UserSettingsModal`, with overlapping alert-preference forms. Consolidate them into the platform profile.

### 5.2 Truthfulness of the interface

- Hardcoded "AI ONLINE", "Pipeline Active", "AI/ML Online" and the five pulsing "Common Services" are decoration presented as status ([LeftSubMenu.jsx:46-56](../src/layout/LeftSubMenu.jsx#L46-L56), [RightMenu.jsx:61-68](../src/layout/RightMenu.jsx#L61-L68), [ChatbotPanel.jsx:203-206](../src/layout/ChatbotPanel.jsx#L203-L206)). Either bind them to `GET /health` or remove them.
- Mock module dashboards and alerts (H4). In an analyst tool, *no data* is better than *plausible fake data*.
- The chat headers show raw endpoints ("MULTI-DOMAIN AI ANALYST · /api/query", "CONNECTED TO /api/chat"). That's implementation detail. Show the source name ("Social media corpus · last indexed 14:05 IST") instead.

### 5.3 Consistency (visual and behavioural)

- **Four styling systems:** global `index.css` (1,948 lines), CSS Modules, fenced Tailwind (ADS-B), and heavy inline `style={{…}}` (router, Login, ChatbotPanel, ModuleDashboard). Spacing, radii and type scales differ per page.
- **Two theme systems.** The platform theme is applied only when `TopBar` mounts ([TopBar.jsx:16-20](../src/layout/TopBar.jsx#L16-L20)), so Login and ADS-B ignore it, and `index.html` hardcodes `data-theme="dark"`, causing a flash. ADS-B has its own `ThemeContext`. Apply the stored theme in `main.jsx` before render.
- **Three timezone conventions** on screen at once: IST (`formatIST`), UTC (S2 event rows, ADS-B), and browser-local (TopBar clock, chat timestamps, admin tracking, PDFs). Pick IST as the display default with an explicit label, and offer UTC as a toggle where operations need it (ADS-B).
- **Three chat UIs** with different features: `FloatingChatBox` (history, copy, delete, new chat, draggable/resizable), `ChatbotPanel` (none of those), and ADS-B `Chatbot` (streaming). Extract one chat component and give it streaming, stop, copy, history and citations everywhere.
- **Duplicated logic:** `parseEmailList` ×4, `looksLikeEmail` ×3, `passwordValidator` ×2, `todayIso`/`isoDaysAgo` ×3. Move them to `src/lib/`.

### 5.4 Feedback, dialogs, loading and errors

- **About 20 native `alert`/`confirm`/`prompt` calls** (S2 test-rule result and the mixed-level confirm, User Management prompts, ADS-B RuleBuilder and AdminPanel). They block the UI, can't be styled, can't validate, and some browsers suppress them. Replace them with one modal/toast component.
- **Destructive actions are inconsistent:** some confirm (AlertSessions delete, user delete), some don't (S2 rule delete, digest history delete). Use confirm-or-undo uniformly; prefer an undo toast for low-stakes deletes.
- **Long operations need progress and cancel:** a Report Generator "Complete Data" run takes 1–2 min with only a static message. Add elapsed time and a Cancel (AbortController), and persist the last result (M12).
- **Silent failures:** several loads only `console.error` (digest analyst roster, taxonomy, flight prefs, module permissions), so the UI shows "loading analysts…" forever. Every fetch needs a visible error state with Retry.
- **Success banners persist** until the next action in DailyDigest and AlertSessions. Auto-dismiss them, as UserManagement already does.
- **Daily Digest "Send Test Now" uses the *saved* settings,** not the form on screen. Either disable it while the form has unsaved changes or label it "Send test (saved settings)". Also make it clear that the digest is **one global configuration** that any user overwrites.
- **Timezone fields are free text** (Daily Digest, Alert Sessions). Use a select of IANA zones defaulting to Asia/Kolkata.

### 5.5 Accessibility (measured)

| Check | Result |
|---|---|
| `outline: none` / `outline-none` | **145** occurrences vs **3** `:focus-visible` rules. Many replace the outline with a border or shadow focus style, and in the browser the nav rail and login inputs did show visible focus. Treat this as a per-component audit item, not a blanket failure |
| Text at 7–9 px | **~420** occurrences (146 CSS/inline + 276 Tailwind `text-[7-9px]`). Below any legibility guideline on a dashboard read for hours |
| `--text-dim` contrast | **1.75 : 1** dark (`#2E3979` on `#0A112B`), **2.56 : 1** light (`#94a3b8` on `#fff`). WCAG AA needs 4.5 : 1. Used in 15 places |
| `--text-muted` / `--text-secondary` | 6.24 : 1 and 8.64 : 1 dark, both fine |
| Chat launcher | Not keyboard-operable (M8) |
| Dialog semantics | The chat drawer has `role="dialog"` but no focus move, focus trap or `aria-modal` |
| Password reveal toggle | `tabIndex={-1}`, so keyboard users can't reach it |
| Live regions | 12 total. Async results (report generated, alert saved, chat reply) aren't announced |
| Clickable non-buttons | S2 rule cards, AlertSessions run rows, the TopBar logo and more: `div onClick` with no role or key handler |

### 5.6 Responsiveness

`index.css` has **zero** media queries. The only responsive rules in the repo are 2 in `S2Grid.module.css`. The fixed icon rail plus S2's two rails, or ADS-B's sidebar + map + detail panel, need roughly 1,280 px. Below that, panels overlap or clip. Even if mobile is out of scope, laptop widths (1,366 px with a docked chat drawer at 50 %) should be designed for. Make the side rails collapse to overlays under about 1,400 px, and have the chat drawer push content rather than cover it.

### 5.7 Performance and network etiquette

| Page | Background traffic |
|---|---|
| ADS-B dashboard | live fleet every **5 s**, selected aircraft every **2.5 s**, alerts every 10 s, geofences every 10 s, watchlist every 15 s. **None pause on a hidden tab** |
| Admin tracking | 7 requests every 5 s (M30) |
| Every AppShell page | 2 mock timers (12 s, 18 s) + a 1 s TopBar clock re-render |
| All pages | 60 s activity heartbeat |

Add a shared `usePolling(fn, ms, {pauseWhenHidden: true})` hook. Also:
- `index.html` loads **five Google Font families** (Plus Jakarta Sans, Inter, Outfit, JetBrains Mono, Orbitron) from `fonts.googleapis.com`. That's an external dependency and a usage leak for what is meant to work offline (S2 is designed to be "fully offline, borders only"). `@fontsource/inter` is already installed but unused. Self-host one sans and one mono.
- **21 unused runtime dependencies** (all of MUI and its pickers and data grid, emotion, react-query, axios, react-hook-form, zod, recharts, maplibre-gl, cobe, date-fns, dayjs, `pg`, `http-proxy`, prop-types, @fontsource/inter, @hookform/resolvers). `pg` and `http-proxy` in a browser package are leftovers of the deleted `proxy.cjs`. `react-simple-maps` (the reason for `--legacy-peer-deps`) is gone from `package.json` already. Pruning these shrinks install time and the attack surface. Check `manualChunks` in `vite.config.js:151` afterwards.

### 5.8 Page-level recommendations

**Instability Analysis (S2, the landing page)**
- The filter rail is one long scroll: Country → Roots → Codes → Date → 6 toggles → 2 mode switches → thresholds → legend → event list. Split it into collapsible sections, with "What am I looking at" (date + span) pinned at the top and the event list in its own tab or drawer.
- **Date and span are two controls in two rails.** The calendar is on the left and the "Event day / 1 wk … 3 mo" span on the right, yet together they define the map window. Put them together.
- The alert builder lives inside the bell popover. Make it a first-class "Alerts" panel with a list, a builder and a log, and fix the badge (M1).
- Keep the selection highlighted across redraws, let a click on empty map clear the selection, and show a "Selected: …" chip on the map (L12).
- Use **one count vocabulary**: the badge says "N events", the line below says "N distinct URLs", the tooltip says "X events → N distinct URLs".
- Legend under Goldstein mode (M19). Add a short "how colour is decided" explainer for mean versus aggregation.
- Debounce the threshold sliders (M4) and show a small "updating…" on the map while it re-queries.

**Chat (floating + module panels)**
- Fix New chat (H1) and make History actually resume from the chosen turn (M23).
- Add a stop button, retry on error, streaming (ADS-B already streams), and citations as a collapsible source list under each answer rather than inline links only.
- Separate errors from answers visually. A red system row isn't an "AI" bubble.
- Explain the Social/News switch with one line of helper text naming the corpus and its freshness.

**Report Generator / Daily Digest / Alert Sessions**
- Persist the last report per user (sessionStorage at minimum), show elapsed time, add Cancel, and export a properly formatted PDF (render markdown to PDF blocks; embed a Unicode font) (M12, M13).
- Daily Digest: it is a single global config edited by anyone. Either make it per user, as Alert Sessions already is, or show "Last edited by X at T". Fix the event-code drop (H5).
- Alert Sessions: when you click Edit, scroll to the edit panel or open it inline. Show tri-state (indeterminate) checkboxes in the taxonomy tree so ticking a domain visibly covers its topics.

**ADS-B**
- Add a UTC/IST toggle in the TimeBar, and fix H3 before anything else in this module.
- Rotate icons with heading and refresh tooltips on each poll (M5).
- Cap the toasts at 3 with a "+N more" (M20).
- Delete or re-route `AdminPanel.jsx`, which isn't routed (`/admin` redirects to the platform page).

**Admin (User Management, Live Tracking)**
- Replace the prompts with modal forms: password with policy and confirm, email with validation (M24).
- Add search, sort and pagination to the user tables. Ownership and approval queues need filters.
- Live tracking: pause when hidden, and use `Promise.allSettled` so one failing endpoint doesn't freeze all panels (M30).

**Login / Register / Forgot password**
- Apply the password policy with a live checklist (M26). Make the phone prefix selectable, or at least optional for non-Indian numbers.
- Reconcile the copy: either self-registration exists, so drop "Accounts are created by an administrator", or remove the Register link.
- Use `navigate(destination)` instead of `window.location.href` to avoid a full reload, and preserve `search` and `hash` in the `from` state.

**Feedback**
- Add the missing page options (Instability Analysis, Report Generator, Social Monitoring, Chat), a progress indicator (14 questions), and restore or build the admin submissions view (M28).

### 5.9 Empty and first-run states

- No 404 page (M11).
- Social Monitoring's "down" screen shows internal infrastructure (upstream IP, nginx/vite file names) to every admin. Show those details only to admins, collapsed behind "Technical details".
- The S2 "pan or zoom the map to query" status appears before the first viewport report even though the map queries automatically. Show a skeleton instead.

---

## 6. Code health

| Item | Detail |
|---|---|
| Dead files (nothing imports them) | See §9.6 for the complete list (~4,300 lines), found in the second pass |
| Dead branches | RuleBuilder's raw-fetch fallbacks for custom rules (the `api.rules.*Custom` methods exist, so the fallbacks never run). *Correction:* the first version of this report said those fallbacks used the wrong prefix. They don't; `unified_api.py:482-497` aliases bare `/api/rules`, `/api/airports`, `/api/watchlist` and similar paths to the ADS-B backend. `chatKeyForPath` route logic, since the bubble only renders on `/`. SideNavBar's "Sign in" button, since every route is protected now |
| Unused imports/vars | 112 (`oxlint`). The largest offenders are AdminPanel, HistoryTab, AnomaliesTab, ADS-B UserProfile and AircraftLayer |
| Hook-dependency warnings | 12. Real bugs among them: M6 (FlightContext `fetchLive`); also `WorldMap.jsx:230` (`isDark`), `:593` and `FlightContext.jsx:491` (`sidebarMode`), `FlightContext.jsx:759` |
| Ported `lazy`/`Suspense` | ADS-B `App.jsx` imports `lazy` but every page is imported statically, so the Suspense boundaries never trigger and the module isn't code-split |
| Hardcoded hosts | `192.168.200.26:8096` (satellite), `10.10.180.241:8091` (ADS-B dark/light tiles, plain http), `10.10.180.68:8082` (social-app default) |
| Build | Passes after `npm install --legacy-peer-deps` (§1, §11). Entry chunk 1.32 MB; an empty `vendor-charts` chunk is emitted because `recharts` is never imported |

---

## 7. Documentation drift (CLAUDE.md vs this fork)

| CLAUDE.md says | Code says |
|---|---|
| Social Monitoring is ported in-tree (TypeScript + MUI, `app/`, ~245 files, `RequireAdmin`, not `adminOnly`) | `src/pages/SocialMonitor/` is the **iframe** version (4 files, `adminOnly`, shared-account auto-login). [router.jsx:196-206](../src/router.jsx#L196-L206) says so in a comment |
| `/` (S2 Grid) stays open without a session, by design | `/` is wrapped in `<ProtectedRoute>` ([router.jsx:180](../src/router.jsx#L180)). The comments directly above it and in SideNavBar still say it's open |
| Feedback: admins see a submissions table on the same page | No `GET /api/feedback` consumer exists in `src/` |
| MUI, x-data-grid, react-query, axios, RHF and zod "used only by `SocialMonitor/app/`" | That directory doesn't exist here. All of those deps are unused |
| `modules.js`: Social Monitoring covers "ten platforms" | CLAUDE.md says eleven |

**Resolved in the docs (2026-10-03):** `CLAUDE.md` was updated for every row above, plus the
uvicorn entry point (`unified_api:app`, not `app.api:app`), the 8302 proxy default, the compose
drift, the env source, both session stores being Postgres-backed (CLAUDE.md had said news was
in-memory), and the unauthenticated-endpoint list. `README.md`, `backend/README.md`, `API.md`,
`ENDPOINT_QUICK_REFERENCE.md`, `WORKFLOW_AND_ENDPOINTS.md`, `VISUAL_WORKFLOWS.md`,
`endpoints_workflow.md`, `backend/NEWS_RAG_PIPELINE_REPORT.md` and
`USER_GUIDE_RULE_BUILDER_AND_WATCHLIST.md` were corrected or given a dated status note.
The code itself is unchanged.

---

## 8. Suggested order of work

**Quick fixes (≤ 1 day total, low risk)**
H1, AH3 (case-insensitive status check), M8, M9, M11 (404 route), M14, M15, M17 (log out only on 401), M19, M21 (turn attribution on), L2, L4, L6, AM6 (consume `?hex=` once), AM9 (fence or clean up the ADS-B theme), AM12's time label, AM19, AM21, AM27 (surface the S2 meta error), plus deleting the dead files (§9.6).

**Next sprint**
AH1 (one shared, correct `isIndianAircraft()` using the ICAO 800000–83FFFF block, and boundary-alert suppression moved server-side), AH2 (show "unknown" instead of inventing a distance), AH4 (backend + frontend: never put a password in a change request), AH5 (no synthetic positions; label demo data), H2 (frontend half: per-user session keys + clear on logout), H3, H5, AM1–AM5, AM7, AM8, AM10–AM18, AM22–AM26, M1, M2, M3, M4, M5, M6, M7, M12, M16 (one shared `todayIST()` helper), M20, M22 (escape everything that goes into HTML strings), M24–M28, the shared `usePolling` with hidden-tab pause, and replacing native dialogs.

**Product decisions needed (Keshav's call)**
- H4: remove the mock module pages, or keep them labelled as demos?
- H6: finish the in-tree Social Monitoring port, or add a server-side token exchange?
- Is the Daily Digest global or per user?
- Navigation consolidation (§5.1) and the timezone convention (§5.3).
- Responsive target (minimum supported width).
- Prune the 21 unused dependencies. This is a dependency change, so it needs a go-ahead.

---

## 9. ADS-B second pass: findings from the line-by-line read

IDs here use an `A` prefix (`AH` = high, `AM` = medium, `AL` = low) so they don't collide with §3. All are **Confirmed** by tracing the code unless marked otherwise; items also reproduced in the browser are marked *(browser)*.

### 9.1 High

| ID | Where | Bug | Failure scenario / impact |
|---|---|---|---|
| AH1 | [flightUtils.js:176](../src/pages/AdsBData/app/lib/flightUtils.js#L176), [AnomaliesTab.jsx:81-94](../src/pages/AdsBData/app/components/DetailPanel/tabs/AnomaliesTab.jsx#L81-L94), [OverviewTab.jsx:140-145](../src/pages/AdsBData/app/components/DetailPanel/tabs/OverviewTab.jsx#L140-L145), [Sidebar/index.jsx:191-194](../src/pages/AdsBData/app/components/Sidebar/index.jsx#L191-L194), [BorderWatchPanel.jsx:82-95](../src/pages/AdsBData/app/components/Sidebar/BorderWatchPanel.jsx#L82-L95) | Five different, inconsistent "is this aircraft Indian?" checks. The `getFlightColor` and Anomalies versions treat ICAO hex prefixes `40`–`43` (**United Kingdom**, 400000–43FFFF) and `60` (Armenia/Azerbaijan/Georgia and others) as Indian, plus callsign prefix `TUA` (**Turkmenistan Airlines**) and bare `AI` (also matches e.g. Arkia's `AIZ`). `getFlightColor` additionally counts any aircraft whose **origin or destination is India**. The Border list excludes `41xxxx` (UK) as "Indian" while not excluding India's real `80`–`83` block | A UK-registered or Turkmen aircraft, or a foreign aircraft bound for India, loses its red boundary colour. Its boundary-violation anomalies are filtered out of the Anomalies tab in the browser, and Overview labels it "NO (Domestic / Indian Target)". Policy that hides security alerts should live server-side in one function |
| AH2 | [OverviewTab.jsx:79-126](../src/pages/AdsBData/app/components/DetailPanel/tabs/OverviewTab.jsx#L79-L126) | When the backend has no `border_proximity_km`, the tab computes one from a lat 8–37 / lon 68–97 rectangle: anything inside is "0 km (Inside Airspace)" and zone "NONE (DOMESTIC)", anything outside gets a degree-distance and a BREACH/INNER/MIDDLE/OUTER zone. "Nearest border with" is also invented from longitude bands. Nothing marks these as estimates | An aircraft over Lahore, Kathmandu, Dhaka or western Myanmar is reported as inside Indian airspace and domestic |
| AH3 | [DetailPanel/index.jsx:248-254](../src/pages/AdsBData/app/components/DetailPanel/index.jsx#L248-L254) vs [flightUtils.js:98-105](../src/pages/AdsBData/app/lib/flightUtils.js#L98-L105) | The critical banner checks `status === 'CRITICAL' \|\| 'ANOMALY'` (upper case). `getFlightStatus` returns lower-case `'anomaly'`, and the explicit squawk check is 7700 only | An aircraft squawking 7500 (hijack) or 7600 (radio failure) is marked `anomaly`, but the panel shows no banner |
| AH4 | ADS-B [UserProfile.jsx:272-280](../src/pages/AdsBData/app/pages/UserProfile.jsx#L272-L280) → `backend/adsb_backend/main_v3.py:6549`, list endpoints at `:6559` and `:6584` | "Request Account Password Change" sends `{new_password}` as `requested_data`. The backend stores it verbatim as JSON in `user_change_requests` and returns it from both the user's and the admin's request lists | Plaintext passwords at rest and in admin UIs. Password resets should go through the hashed `password_reset_requests` path the backend already has |
| AH5 | [BorderWatchPanel.jsx:53-60](../src/pages/AdsBData/app/components/Sidebar/BorderWatchPanel.jsx#L53-L60), [Navbar.jsx:196-214](../src/pages/AdsBData/app/components/Navbar.jsx#L196-L214), [SidebarCaseStudyView.jsx:36-66](../src/pages/AdsBData/app/components/Sidebar/SidebarCaseStudyView.jsx#L36-L66) | Synthetic data is put on the operational map. Border incidents with no position are placed at **Delhi IGI (28.5683, 77.0900)**, typed "military", and labelled "Military Airframe". Clicking a notification with no position selects a made-up aircraft at the **centre of India, 30,000 ft, 450 kt, squawk 7000, type military, anomaly GEOFENCE_VIOLATION**. Case-study demos inject hand-written aircraft into the live map with no demo label | Analysts see aircraft, positions and classifications that do not exist |

### 9.2 Medium

| ID | Where | Bug | Impact |
|---|---|---|---|
| AM1 | [FlightContext.jsx:76](../src/pages/AdsBData/app/context/FlightContext.jsx#L76), [TimeBar.jsx:457](../src/pages/AdsBData/app/components/TimeBar.jsx#L457) | `viewMinutes` is set at mount and on Go-Live only; nothing advances it while live | *(browser)* The LIVE timeline label stayed at "11:57:00 UTC" 70 s after load. Stepping back from live jumps relative to page-load time |
| AM2 | [FlightContext.jsx:755-785](../src/pages/AdsBData/app/context/FlightContext.jsx#L755-L785) | The predictions effect depends on `flights`, which changes every 2.5–5 s | Predictions are re-fetched continuously while an aircraft is selected, and the Prediction tab flickers "GENERATING…" |
| AM3 | [FlightContext.jsx:645-752](../src/pages/AdsBData/app/context/FlightContext.jsx#L645-L752) | `selectFlight` doesn't reset `selectedPathDate` or `activeFlightDates` | Switching from aircraft A to B loads B's path for A's date and shows A's date list |
| AM4 | [HistoryTab.jsx:82](../src/pages/AdsBData/app/components/DetailPanel/tabs/HistoryTab.jsx#L82) → [FlightContext.jsx:698](../src/pages/AdsBData/app/context/FlightContext.jsx#L698) | The "Custom" chip calls `onSelect('CUSTOM')`, which becomes the context path date | `getPath(hex, 'CUSTOM')` is sent to the backend, so the map trail is empty or errors |
| AM5 | [HistoryTab.jsx:427-475](../src/pages/AdsBData/app/components/DetailPanel/tabs/HistoryTab.jsx#L427-L475), [AnomaliesTab.jsx:66-108](../src/pages/AdsBData/app/components/DetailPanel/tabs/AnomaliesTab.jsx#L66-L108) | Fetches have no cancellation | Switch aircraft quickly and A's telemetry or anomalies can land under B's header |
| AM6 | [Dashboard.jsx:14-20](../src/pages/AdsBData/app/pages/Dashboard.jsx#L14-L20) | The `?hex=` deep-link effect depends on `selectFlight`, which is recreated whenever `flights` changes | While `?hex=` is in the URL, the selection snaps back to that aircraft every live poll, so the analyst can't deselect or pick another |
| AM7 | [RuleBuilder.jsx:187-192, 568](../src/pages/AdsBData/app/pages/RuleBuilder.jsx#L187-L192) | Saving a rule dispatches `geofencesUpdated`; RuleBuilder's own listener then calls `fetchAllRules()` | Unsaved edits to every *other* rule are silently overwritten with server state |
| AM8 | [VerifyAircraftModal.jsx:55-75](../src/pages/AdsBData/app/components/VerifyAircraftModal.jsx#L55-L75), [OverviewTab.jsx:446-465](../src/pages/AdsBData/app/components/DetailPanel/tabs/OverviewTab.jsx#L446-L465) | The modal's reset effect depends on `flight`, a new object every 2.5 s poll. Unknown category defaults to **Military**. On success, `onVerified` mutates the `flight` prop in place | The operator's edits are wiped every 2.5 s while live. Saving an untouched unknown aircraft classifies it Military. The UI doesn't re-render the correction until the next poll overwrites it |
| AM9 | [ThemeContext.jsx:8-11](../src/pages/AdsBData/app/context/ThemeContext.jsx#L8-L11) | Sets `document.body.style.backgroundColor` and toggles `html.dark` with no cleanup, and doesn't persist the choice | *(browser)* After visiting ADS-B, `/feedback` keeps `body` at rgb(17,17,17) with `html.dark`, breaking the Tailwind/CSS fence CLAUDE.md describes |
| AM10 | [Navbar.jsx:95-163](../src/pages/AdsBData/app/components/Navbar.jsx#L95-L163), [:67](../src/pages/AdsBData/app/components/Navbar.jsx#L67) | Any unread alert detected after mount is re-toasted on **every 10 s poll** until marked read. "Mute Chime" controls nothing (no audio exists anywhere in `src/`). `read_alert_keys` grows forever and is shared across accounts on one browser. Side effects run inside a `setState` updater | Toast spam, a dead control, and read state leaking between users |
| AM11 | [Sidebar/index.jsx:372-378, 392-398](../src/pages/AdsBData/app/components/Sidebar/index.jsx#L372-L378) | The History date pickers call `setViewTime(new Date(y, m-1, d))`, which is local midnight, while the timeline is UTC | For IST users, picking 2 Oct sets the timeline to 1 Oct 18:30 UTC, displayed as "Oct 01" |
| AM12 | [TimeBar.jsx:145-160, 300](../src/pages/AdsBData/app/components/TimeBar.jsx#L145-L160), [:9](../src/pages/AdsBData/app/components/TimeBar.jsx#L9) | Dragging the scrubber commits every 60 ms, and each commit is a historical fetch (with M7's ordering problem). Scrubbed minutes are fractional and `formatTime` doesn't floor them | A request storm while dragging, and a header like "12:07.583333:35 UTC" |
| AM13 | [TimeBar.jsx:57-69, 272-279](../src/pages/AdsBData/app/components/TimeBar.jsx#L57-L69) | Border-zone strips are positioned against a single 1,439-minute day, even in multi-day range mode. "Zoom timeline 1–8×" only changes tick density, not the visible range | Strips sit in the wrong place in range mode, and the zoom control doesn't zoom |
| AM14 | [PredictionTab.jsx:36-50, 89](../src/pages/AdsBData/app/components/DetailPanel/tabs/PredictionTab.jsx#L36-L50) | "Prediction accuracy / displacement error" is the distance from the +5/10/15-minute forecast to the **current** position, which is how far the aircraft will move. If no +5 prediction exists, the horizon pills don't render at all | A cruising aircraft shows "~200 km error" at +15 min. Analysts can't reach the 10/15-minute forecasts |
| AM15 | [Chatbot.jsx:316](../src/pages/AdsBData/app/components/Chatbot.jsx#L316), [Chat.jsx:71-76](../src/pages/AdsBData/app/pages/Chat.jsx#L71-L76) | `finalConversation` rebuilds the assistant message without its `error` flag, so error text is auto-saved as an answer. Session delete failures are swallowed and the row is removed anyway | Saved ADS-B chats contain "Connection error: …" as if the model said it, and deleted sessions reappear on reload |
| AM16 | ADS-B [UserProfile.jsx:83-125, 137](../src/pages/AdsBData/app/pages/UserProfile.jsx#L83-L125), [:1050](../src/pages/AdsBData/app/pages/UserProfile.jsx#L1050) | The 30 s refresh resets the full-name field and the alert checkboxes, and (through a stale closure) re-fetches logs with the initial filters. The "view aircraft" link goes to `/?hex=…` | Edits are reverted mid-typing, applied log filters silently stop applying, and the link opens the S2 dashboard instead of ADS-B |
| AM17 | [Statistics.jsx:879-880](../src/pages/AdsBData/app/pages/Statistics.jsx#L879-L880), [:1357-1361](../src/pages/AdsBData/app/pages/Statistics.jsx#L1357) | Date-only inputs become UTC midnight for both ends, so the end date is excluded. Row click calls `setIsLive`, which the context doesn't export | Filtering 2 Oct → 2 Oct returns nothing; a range always loses its last day |
| AM18 | [Statistics.jsx:1470-1481, 1513, 1570, 1891, 1931](../src/pages/AdsBData/app/pages/Statistics.jsx#L1470) | Data Health shows hardcoded "Today: Syncing" with a pulsing "Active" badge. "Last ingested" falls back to **the current time**, record count falls back to **145,000**, and the log viewer prints "[INFO] … initialized at *now*". "Sync Now" only repeats the GET | A pipeline that stopped yesterday looks healthy and fresh |
| AM19 | [PolTab.jsx:42-52](../src/pages/AdsBData/app/components/DetailPanel/tabs/PolTab.jsx#L42-L52) | `setPolCorridor` is written but `polCorridor` is read nowhere | The Pattern-of-Life corridor overlay is never drawn |
| AM20 | [Dashboard.jsx:124-126](../src/pages/AdsBData/app/pages/Dashboard.jsx#L124-L126) vs [WorldMap.jsx:713](../src/pages/AdsBData/app/components/Map/WorldMap.jsx#L713) and [Map/index.jsx:335-340](../src/pages/AdsBData/app/components/Map/index.jsx#L335-L340) | The detail panel is fixed to the right edge (420 px, z 2000) above the map's top-right controls (MAP/SAT, Draw Geofence, Airports) and the bottom-right colour legend | With an aircraft selected, those controls and the legend are covered |
| AM21 | [AircraftLayer.jsx:436-446](../src/pages/AdsBData/app/components/Map/AircraftLayer.jsx#L436-L446), [Map/index.jsx:146-149, 366-388](../src/pages/AdsBData/app/components/Map/index.jsx#L146-L149) | Two hover tooltips per aircraft: Leaflet's and a React one built from the `fl` captured at marker creation. The React tooltip compares `type === 'Military'` while types are lower-case | Overlapping tooltips with stale numbers, and the MIL/UAV badge never shows |
| AM22 | [FlightContext.jsx:880](../src/pages/AdsBData/app/context/FlightContext.jsx#L880), [UserPreferencesWindow.jsx:486, 532](../src/pages/AdsBData/app/pages/UserPreferencesWindow.jsx#L486), [VerifyAircraftModal.jsx:99](../src/pages/AdsBData/app/components/VerifyAircraftModal.jsx#L99) | `added_by` / `verified_by` are hardcoded strings ('Dashboard User', 'Admin/User', 'Admin/Analyst', 'Operator') | No audit trail of who watchlisted or "verified" an aircraft. The backend should stamp the identity from the token |
| AM23 | [FlightContext.jsx:813-837](../src/pages/AdsBData/app/context/FlightContext.jsx#L813-L837), [WorldMap.jsx:513-539](../src/pages/AdsBData/app/components/Map/WorldMap.jsx#L513-L539) | Watchlist matching accepts hex **or** callsign. There are two independent watchlist caches (context: on toggle; map: every 15 s) | Watchlisting one aircraft stars every aircraft that later flies the same airline flight number. The sidebar star and map highlight disagree for up to 15 s |
| AM24 | [WorldMap.jsx:634-666, 838](../src/pages/AdsBData/app/components/Map/WorldMap.jsx#L634-L666) | To pin a selected flight's origin/destination airport, it downloads **every airport in the world** (zoom 12, whole-globe bbox) once per missing ICAO. Pins only render when the Airports toggle is on | A heavy payload for a highlight users rarely see |
| AM25 | [WorldMap.jsx:452-511](../src/pages/AdsBData/app/components/Map/WorldMap.jsx#L452-L511), [RuleBuilder.jsx:92-140](../src/pages/AdsBData/app/pages/RuleBuilder.jsx#L92-L140) | Geofences are added by read-modify-writing the whole GEO-001 rule client-side, from two places. Drawing is available to every user although Rule Builder is admin-only | Two editors overwrite each other's geofences; non-admins can change an alerting rule (and the backend accepts it, §9.4) |
| AM26 | [UserPreferencesWindow.jsx:575-578, 715, 596-623, 197-252](../src/pages/AdsBData/app/pages/UserPreferencesWindow.jsx#L575-L578) | "Edit" calls `window.scrollTo` but the page scrolls inside an overflow container. Search fires a POST on every keystroke with no debounce or ordering. Delete/toggle failures are silent. The date filter compares a local "today" to UTC dates | Edit appears to do nothing; results flicker and can come back out of order; failed deletes look successful |
| AM27 | [S2Grid.jsx:214-223](../src/pages/S2Grid/S2Grid.jsx#L214-L223) | The `meta` request's error is discarded, and every other S2 query waits on `meta.date_max` | *(browser)* With the backend returning 500, the landing page shows "loading data window…" and "loading…" forever with no error message |
| AM28 | [flightUtils.js:384](../src/pages/AdsBData/app/lib/flightUtils.js#L384), [WorldMap.jsx:548-551, 815](../src/pages/AdsBData/app/components/Map/WorldMap.jsx#L548-L551) | A top-level `fetch` of the 395 KB India geojson runs when the module loads, and the module is in the main bundle. ADS-B tiles come from `http://10.10.180.241:8091` (plain HTTP, internal IP) and ArcGIS, with attribution turned off | *(browser)* The login page downloads the geojson. Tiles are blocked as mixed content under HTTPS, and ArcGIS/OSM terms require attribution |
| AM29 | [UserProfile.jsx:135-149](../src/pages/UserProfile/UserProfile.jsx#L135-L149) | When `/api/adsb/api/user/alert-preferences` fails, the error only goes to `console.error`. The ADS-B Flight Alerts tab renders every box unchecked and keeps "Request alert preference changes" enabled | *(browser, real account)* With the ADS-B backend returning 500, one click would submit an empty preference set and overwrite the user's real subscriptions |
| AM30 | [SocialMonitor.jsx:37-52](../src/pages/SocialMonitor/SocialMonitor.jsx#L37-L52) | Every sign-in failure is presented as "Social Monitoring unreachable", with the upstream IP and config file names | *(browser, real account)* The upstream at `10.10.180.68:8082` actually answered "Incorrect email or password": it is reachable, the shared credentials are just unset |

### 9.3 Low

| ID | Where | Bug |
|---|---|---|
| AL1 | [StatusBar.jsx:35](../src/pages/AdsBData/app/components/StatusBar.jsx#L35), [Sidebar/index.jsx:553](../src/pages/AdsBData/app/components/Sidebar/index.jsx#L553) | The status-bar clock only updates when flights change; "ADSB FEED ACTIVE" pulses green even on error |
| AL2 | [Sidebar/index.jsx:208-213](../src/pages/AdsBData/app/components/Sidebar/index.jsx#L208-L213) | The border pre-filter reads `f.lat`/`f.lon`, which `mapRowToFlight` never sets, so it never applies |
| AL3 | [Sidebar/index.jsx:440-445](../src/pages/AdsBData/app/components/Sidebar/index.jsx#L440-L445) | A checkbox nested inside a `<button>` (invalid interactive nesting) with a no-op `onChange` |
| AL4 | [Statistics.jsx:987](../src/pages/AdsBData/app/pages/Statistics.jsx#L987) | The "UK → Europe" quick chip filters UK → **France** |
| AL5 | [HistoryTab.jsx:351-391](../src/pages/AdsBData/app/components/DetailPanel/tabs/HistoryTab.jsx#L351-L391), [Statistics.jsx:918-938](../src/pages/AdsBData/app/pages/Statistics.jsx#L918-L938) | CSV exports don't escape quotes, write `null`/`undefined` literally, and the button says "Excel" for a CSV |
| AL6 | [HistoryTab.jsx:674](../src/pages/AdsBData/app/components/DetailPanel/tabs/HistoryTab.jsx#L674) | The footer always says "120-MIN WINDOW", whatever range was queried |
| AL7 | [DetailPanel/index.jsx:504-513](../src/pages/AdsBData/app/components/DetailPanel/index.jsx#L504-L513) | Debug "⟷ 420px" width readout shipped in the UI; footer labels are `#374151` on `#060814` (about 2:1 contrast); "SIG L" is UTC with no label |
| AL8 | [FlightCard.jsx:110-120](../src/pages/AdsBData/app/components/Sidebar/FlightCard.jsx#L110-L120) | ALT/SPD chips have no units |
| AL9 | [CaseStudiesPanel.jsx:11](../src/pages/AdsBData/app/components/CaseStudies/CaseStudiesPanel.jsx#L11) | Case 1's hex `40E9445B` is 8 digits (ICAO hex is 6) and sits in the UK block, so AH1 colours it "Indian" |
| AL10 | [Navbar.jsx:436 vs 509](../src/pages/AdsBData/app/components/Navbar.jsx#L509) | The notification drawer shows UTC; the toast for the same alert shows browser-local time |
| AL11 | [Map/index.jsx:386](../src/pages/AdsBData/app/components/Map/index.jsx#L386) | The full-map "FETCHING FLIGHTS" overlay appears on every playback step (every 300–600 ms) |
| AL12 | [UserPreferencesWindow.jsx](../src/pages/AdsBData/app/pages/UserPreferencesWindow.jsx), [Sidebar/index.jsx:488-496](../src/pages/AdsBData/app/components/Sidebar/index.jsx#L488-L496) | Every flight card re-renders on each 2.5 s poll (no virtualisation), and the whole context value is a new object each render, so every consumer re-renders |
| AL14 | [DailyDigest.jsx:291](../src/pages/Summarizer/DailyDigest.jsx#L291), [ReportGenerator.jsx:578](../src/pages/Summarizer/ReportGenerator.jsx#L578) | A failed analyst-roster fetch is indistinguishable from loading: the select says "loading analysts…" forever *(browser: `/api/s2/alerts/users` → 500)* |
| AL13 | [Statistics.jsx:678, 706, 726](../src/pages/AdsBData/app/pages/Statistics.jsx#L678) | Placeholders in the (unrendered) gateway form contain a personal Gmail address and what look like real Twilio SID/phone fragments. Remove them from source |

### 9.4 Backend issues found while tracing (out of frontend scope)

| Severity | Where | Issue |
|---|---|---|
| **Critical** | `adsb_backend/main_v3.py:3043` | `get_optional_admin` catches any auth failure and returns `{"role": "admin", "full_name": "System Admin"}`. `PUT /api/rules/{code}` (`:3684`), `POST /api/rules/reset` (`:3697`) and `/api/rules/reset/{code}` (`:3708`) depend on it, so anyone who can reach the API can rewrite or reset every alert rule |
| High | `adsb_backend/main_v3.py:6549`, `:6559`, `:6584` | Plaintext passwords in `user_change_requests` (AH4) |
| Medium | `adsb_backend/main_v3.py:7053`, `:7452` | `/api/watchlist` and `/api/aircraft/registry/override` take no auth dependency |
| — | carried from §3.4 | Chat-history ownership, forgot-password enumeration |

### 9.5 ADS-B UX observations

- **Two navigation rails side by side.** The platform's icon rail and ADS-B's own collapsible rail render next to each other (screenshot `09-adsb-dashboard.png`). Merge the ADS-B sections into the platform's secondary navigation.
- **Colour language conflicts.** The map legend uses red = alert, amber = military/UAV, green = civilian. The sidebar category chips use red = military, purple = UAV, amber = other. The same aircraft is "amber" in one place and "red" in the other.
- **Map defaults hide most traffic.** Category filters start with only Military and UAV ticked, so civilian and unknown aircraft are hidden on first load while the counters still count them. Say "showing 37 of 412" on the map itself, not only in the sidebar.
- **Overclaiming copy.** Examples: "CLASSIFIED FOREIGN MILITARY MISSION" on every foreign-military border toast; "iTransformer … compiled 96 historical checkpoints"; "✓ STARTTLS Active". Copy should state what the data supports.
- **Light theme is half-implemented.** Most ADS-B components hardcode dark hex colours, so the sun/moon toggle produces mixed light and dark panels.

### 9.6 Dead code (complete list)

| File / component | Lines | Why it's dead |
|---|---|---|
| `pages/AdminPanel.jsx` | 1,722 | Not routed (`/admin` redirects to the platform page) |
| `components/UserSettingsModal.jsx` + `ChangePasswordModal.jsx` | 865 | `App.jsx` passes the open handlers to `Navbar`, which ignores them, so neither modal can open |
| `pages/Statistics.jsx` → `AlertsManager`, `DataSection` and helpers | ~520 | Defined but never rendered. `AlertsManager` would also reset its form every 10 s and round-trip SMTP/Twilio secrets |
| `components/Sidebar/VipWatchPanel.jsx` | 419 | Imported by the Sidebar, never rendered |
| `pages/Login.jsx` (ADS-B) | 398 | Not imported |
| `components/CustomDateRangePicker.jsx` | 239 | Imported in four files, rendered in none |
| `components/Map/FlightIcon.jsx`, `ui/Sparkline.jsx`, `data/flights.js`, `src/App.jsx`, `src/App.css` | ~150 | Not imported |
| **Total** | **~4,300** | |

---

## 10. Browser verification

Production build served by `vite preview` on `127.0.0.1:3917`, `/api` proxied to the fork backend on `:8300`, driven by headless Chrome. Screenshots and raw results are in the session scratchpad (`browser/out/`). "Mocked session" means `/api/*` was answered inside the browser, so nothing reached the shared database.

### 10.1 What a signed-out visitor downloads

| Check | Result |
|---|---|
| `/` signed out | Redirects to `/login` (expected: §7 notes `/` is now protected) |
| Requests on the login page | 19 in total, including **5 to Google Fonts** (fonts.googleapis.com ×2, fonts.gstatic.com ×3), the **395 KB `india_states.geojson`** (AM28) and the preloaded **593 kB jsPDF chunk** |
| Console / page errors | None |
| Login at 375 px | No horizontal overflow |
| Login keyboard order | The password show/hide toggle is skipped (`tabIndex=-1`); inputs show a focus shadow |

### 10.2 Reproduced bugs

| ID | Scenario | Observed |
|---|---|---|
| H1 | Send, click New chat, send again | Second request carried `session_id: "SESSION-A"` from the first conversation |
| M8 | Focus the chat launcher, press Enter, then Space | Drawer stayed closed both times |
| L6 → medium | Bubble position saved as 2500,1300; open on 1366×768 | Launcher rendered at 2500,1300, off-screen and unreachable |
| H4 | Open `/social-media`, wait 19 s | Alerts 8 → 9, badge "2 CRITICAL" → "3 CRITICAL"; static "14,823 events today" |
| H5 | Settings with event codes 141,145 under root 14 | Both codes listed, **0 checked**, with the filters endpoint delayed 1.5 s **and** answering instantly |
| M11 | Open `/this-route-does-not-exist` | Nav rail beside an empty page; no 404 |
| AM1 | Open ADS-B live, wait 70 s | Timeline label unchanged ("11:57:00 UTC") |
| AM9 | `/feedback` → `/adsb-data` → back to `/feedback` | `body` background rgb(17,17,17) and `html.dark` persist outside ADS-B |
| AM27 | Landing page against the real backend | `GET /api/s2/meta` → 500; UI shows "loading data window…" indefinitely, no error |
| AM28 | Signed-out login page | ADS-B geojson downloaded |
| §5.1 | Social Media page navigation | The rail has no entry for Social Media / News Media; the page itself shows three navigation systems at once |

### 10.3 Measured

- **Idle ADS-B dashboard:** 40 API requests in 70 s with nothing selected (about 34/min per open tab).
- **S2 page at 1366 and 1024 px:** no horizontal overflow (rails shrink rather than overflow).

### 10.4 Not covered in the browser

*(Updated after §10.6: S2 and the Summarizer now have real data, and M1–M4, M12, M13 and L12 are confirmed there.)* ADS-B still has no database, so M5, AM2–AM8, AM20, AM21 and AH1–AH3 on real aircraft remain code-confirmed only. Each is confirmed in code; running them needs a non-production backend with those three data sources configured. H2's backend half (cross-account history access) needs a second test account.

### 10.5 Authenticated run as the test account (`audit_test`, role admin)

Against the live fork backend on `:8300`, logged in through the UI. Activity was read-only, with these exceptions: about 6 logins/sign-outs and **4 social-chat messages** (two per run, because the first run crashed mid-way). Those created audit, activity and chat rows for `audit_test`. Nothing was sent by email, and no users, rules, watchlists or settings were changed.

| ID | Scenario | Observed |
|---|---|---|
| — | Open `/feedback` signed out, log in | Redirected to `/login`, then back to `/feedback`; login 200 |
| H1 | Real chat: ask, click New chat, ask again | Second `POST /api/query` carried `session_id: 508ad81d-…` from the first conversation. The first answer took 17 s and rendered with working `[n]` citation links |
| H2 (frontend half) | Chat, then Sign out from the rail | Token cleared; **`session_id_SOCIALBOT` still in localStorage** after logout. The next account on this browser continues that session. Separately, `GET /api/sessions/x/history` and `/api/social/sessions/x/history` return 200 for an arbitrary id |
| M17 | `/api/auth/me` aborted once (connection reset) | Signed out and redirected to `/login` |
| H3 | ADS-B live, press "Step 1 minute backward" in IST | Timeline 12:41 UTC → `window_start=06:56Z, window_end=07:26Z`, centred on 07:11Z: off by exactly −5h30 |
| M16 | Browser clock 02:00 IST on 4 Oct, open Live User Tracking | Export "To" defaults to **2026-10-03** with `max=2026-10-03`; 4 Oct can't be picked |
| M28 | `/feedback` as admin (35 rows exist in `app_feedback`) | No table, and no `GET /api/feedback` request: the submissions can't be read anywhere in the UI |
| M30 | Live User Tracking idle for 30 s | 42 requests (7 endpoints × 6 polls), i.e. about 84/min per admin tab |
| L15 | Daily Digest with filters 502 | Error banner shown, but the Country/Root lists still say "Loading…" |
| AM29 | Profile → ADS-B Flight Alerts with ADS-B 500 | All boxes unchecked, submit enabled, no error |
| AM30 | `/social-monitor` | "Social Monitoring unreachable / Incorrect email or password", plus the upstream IP |
| AL14 | Daily Digest roster with `/api/s2/alerts/users` 500 | "loading analysts…" indefinitely |
| — | ADS-B with every endpoint 500 | "CONNECTION ERROR / Internal Server Error" overlay; it keeps polling a dead backend at 14 requests / 30 s with no backoff |
| — | User Management | 42 rows render; 5 background ADS-B calls fail with 500 (console errors only) |

### 10.6 Real-data run after the backend env update (S2, Digest, Social Monitoring)

After `backend/.env` and `.env` were replaced from `Fotress_SNSF-revamp` and the backend container was recreated (§11.1), S2, the Summarizer filters and Social Monitoring answered with real data. Same account, read-only, plus Report Generator runs (nothing emailed).

| ID | Scenario | Observed |
|---|---|---|
| — | Landing page | `meta` → 2,295,153 events (2026-08-04 → 2026-10-03); map 869 events / 344 locations in 1,244 ms; 160 root-code rows; no page errors |
| M3 | Tick root 13, wait, untick | Its 6 event codes stay listed and tickable after the root is unticked |
| M4 | Move the Goldstein/weighted slider 10 steps by keyboard | **10 `meta` + 10 `series` requests** (the map is debounced, 1 request) |
| M2 | Click cell `3f7` at level 4 (panel: "2 EVENTS"), zoom in twice | Scope requests go out as `ctoken=3f7&clevel=5`, then `clevel=6`. The panel drops to **"0 EVENTS · no events matched"** and every metric tile shows 0, for the same cell |
| L12 | Same | After the redraw no cell carries the white selection outline, while the panels still say "S2 cell 3f7" |
| M1 | Load, then open the bell, then reload | No badge until the panel is opened; then exactly **"50"** (the backend cap; 8 rules exist); after a reload the badge is gone again |
| H6 | Rebuild with the new `.env` | The Social Monitoring shared password appears verbatim in a built `assets/*.js` file |
| — | `/social-monitor` with credentials configured | Auto-login succeeds and the embedded dashboard renders (10 platforms, 13 pipelines) |
| M27 / §4 | Sign out of the platform after visiting Social Monitoring | The shared account's `auth_token` stays in localStorage. ADS-B's `adsbAuthHeaders()` falls back to it once `intel_ops_token` is gone |
| — | Daily Digest | Filters load (250 countries, 26 roots). There is no saved digest on this deployment, so H5 couldn't be replayed on real settings (it is reproduced with mocks in §10.2) |
| M13 | Single-day report ("Kashmir", 2 Oct): 31 s, 20 sources, then Download PDF | The PDF text contains **14 raw markdown markers** (e.g. `**SITUATION REPORT: KASHMIR REGION**`, `**DATE:**`) and **13 literal `#n` references**; "Generated:" uses browser-local format |
| M12 | Same report, switch to Daily Digest and back | Report, 20 source cards and the typed keyword are gone (0 sources, empty keyword) |
| — | Same report, Send To | The analyst roster loads (39 options) now that `/api/s2/alerts/users` answers |
| perf | Report Generator, keyword "Kashmir", 26 Sep → 3 Oct, "Limited Data" (labelled fast) | `POST /api/summarizer/summarize` took **513.7 s (8.6 min)**. The UI shows a static "Searching the database…" with no progress, elapsed time or cancel. OpenSearch is reachable from the container (TCP OK), and its per-query timeout is 120 s |

---

## 11. Deployment and configuration findings

| Finding | Detail | Suggested action |
|---|---|---|
| `GET /api/news/recent` is dead | Unused (no caller in `src/`, 0 requests in the production nginx log). It queries `gdelt-chunks` at `http://10.10.180.48:9200`, hardcoded in `backend/rag_pipeline_updated/app_support.py:110-111`. That address is this host's `gdelt-opensearch-lan-proxy` (nginx, project `/data/keshav/GDELT`), whose upstream `gdelt-opensearch` container no longer exists ("Host is unreachable"), so it answers 502. Last success 2026-08-17 12:41 UTC, failing since 2026-08-18 10:30 UTC. Its data mount `/media/gdelt-opensearch` (owner `apogean`, 1.6 TB used) is still present | Remove the endpoint (unauthenticated and unused), or restore `gdelt-opensearch` if something else needs that cluster |
| The fork's running backend has three data sources unconfigured | ADS-B: every endpoint 500s (`pool.acquire()` on an uninitialised pool, `main_v3.py:3729`). Summarizer filters: 502 `PRIMARY_POSTGRES_HOST is not set`. Summarizer date bounds come back `null`. `/api/news/recent`: 502 | Configure the ADS-B DB (`ADSB_DATABASE_URL` / `FORTRESS_PG_*`) and `PRIMARY_POSTGRES_HOST` in that container's `backend/.env` |
| The fork's running backend can't serve the landing page | Container `social-media-backend` (image `fotress_snsf-fork-backend:latest`, port 8300) has no `S2_PG_DSN`; every `/api/s2/*` returns 500 (`ConfigError: S2_PG_DSN is not set`) | Add the DSN to that container's `backend/.env` and fix AM27 so the failure is visible |
| Dev proxy points at another project by default | `vite.config.js:175` defaults `/api` to `http://localhost:8302`. On this host that's `fotress-revamp-backend`, a different project. `.env` doesn't set `VITE_API_TARGET`; CLAUDE.md says the default is 8300 | Set `VITE_API_TARGET` in `.env` and align the default with CLAUDE.md |
| `vite dev` crashes on this host | `ENOSPC: System limit for number of file watchers reached`: Vite watches the repo root, including `backend/` and `social_media/` | Add `server.watch.ignored: ['**/backend/**', '**/social_media/**', '**/dist/**']` to `vite.config.js` (preferred over raising the shared host's inotify limit) |
| `node_modules` was out of sync | `@tailwindcss/vite` was missing until `npm install --legacy-peer-deps` was run in this session (`package-lock.json` unchanged) | Run `npm ci --legacy-peer-deps` in CI/Docker builds |
| Dependency vulnerabilities | `npm audit`: `maplibre-gl` (critical, unused), `vite`, `react-router`/`react-router-dom`, `nanoid` (high), `esbuild`, `postcss` (moderate), `dompurify` (low) | Prune unused deps (§5.7) and upgrade the rest; needs a go-ahead since it's a dependency change |

### 11.1 Env update and backend recreate (done 2026-10-03, 18:49 IST)

| Step | Detail |
|---|---|
| Env files | `.env` ← `Fotress_SNSF-revamp/env_frontend`, `backend/.env` ← `Fotress_SNSF-revamp/env_backend`. Converted from CRLF to LF, trailing whitespace stripped. The fork-only keys `YUKTA_ROOT` and `RAG_RECENCY_POLICY_ENABLED` were appended. Backups: `.env.bak-20261003`, `backend/.env.bak-20261003` (both git-ignored) |
| Real value changes | Backend: 34 new keys (S2, `PRIMARY_POSTGRES_*`, summarizer OpenSearch, SMTP, bootstrap admin, `FORTRESS_DB_PASSWORD`, …), `RERANK_URL` port 11450 → 11451, `GITHUB_TOKEN`. Frontend: 5 new keys incl. `VITE_SOCIAL_APP_EMAIL/PASSWORD` (makes H6 live). `AUTH_JWT_SECRET` is unchanged |
| Why not `docker compose up` | The committed `docker-compose.yml` has drifted from the live deployment. (1) It names the external volume `fotress_snsf_phoenix-data`; the live phoenix uses `fotress_snsf-fork_phoenix-data`, so compose refuses to run. (2) It sets `PYTHONPATH=/app/vendor/yukta`, which **does not exist in the image**; the live container uses `/opt/yukta-forked-1`. (3) It sets `PHOENIX_ENABLED=true`, a healthcheck and different trace endpoints, none of which the live container had. Recreating from the file would have broken Yukta imports |
| What was done | The old container was renamed `social-media-backend-old-20261003` and **stopped (kept for rollback)**. A clone was started from the same image with the same name, network (`fotress_snsf-fork_social-media-net`, alias `backend`), port 8300, `backend/data` mount, restart policy, command and compose labels. Its env is the new `backend/.env` (14 duplicate keys de-duplicated; all had identical values) plus the four overrides the live container carried: `TZ`, `PYTHONPATH=/opt/yukta-forked-1`, `PHOENIX_ENDPOINT`, `RAG_TRACE_ENDPOINT` |
| Verified after | `/health` OK; Yukta loads from `/opt/yukta-forked-1`; `/api/s2/*` 200 with real data; `social-media-frontend` still reaches it through nginx (`/api/s2/meta` 200 on :8301) |
| Still unconfigured | ADS-B (needs `FORTRESS_PG_HOST/USER/DBNAME` or `ADSB_DATABASE_URL`); Social Monitoring backend (`DB_USER`/`DB_PASSWORD`); `FEEDBACK_NOTIFY_EMAIL`; `/api/news/recent` still 502 ("OpenSearch recent-news query failed") |
| New startup warning | `auth/user_store.py:260` now tries to ingest ADS-B users from `fortress_ntxx_db` at the default `localhost:5433` (because `FORTRESS_DB_PASSWORD` is set) and logs a connection-refused warning. Harmless; it goes away once the `FORTRESS_PG_*` keys are set |
| Rollback | `docker stop social-media-backend && docker rename social-media-backend social-media-backend-new && docker rename social-media-backend-old-20261003 social-media-backend && docker start social-media-backend`, then restore the `.bak-20261003` files |
| Follow-up | Fix `docker-compose.yml` to match the deployment (volume name, `PYTHONPATH`) before anyone next runs `docker compose up`. Otherwise the next deploy breaks the backend |
