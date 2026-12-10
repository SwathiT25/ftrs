# Notification bell: Instability Analysis alerts and Report Generator alerts

Status: design proposal, nothing built. Written 2026-10-27 from the code and the live databases (read-only).

## 1. What was asked
A bell icon on the **right side** of Instability Analysis. It shows the alerts a user or admin has set, in **Instability Analysis** and in
the **Report Generator** (Alert Sessions). It should **pop up and show when an alert was created**, and it should show what is new
**when that person logs in**. It should be accessible and friendly to use.

## 2. What exists today
| Area | Today | Gap |
|---|---|---|
| Instability bell | A bell in the **left** panel header (`S2LeftPanel.jsx`). Badge = number of v4.1 `digest` log rows newer than a **browser-local** cursor (`localStorage s2.alerts41.lastSeen.<userId>`), polled every 30 s while the tab is visible and the panel is closed (`useAlerts` in `S2Grid.jsx`). | Read state is per browser, not per user. No pop-up. Not on the right. Instability only. |
| Instability alerts data | `alerts_v41.log` (gdelt DB, 29 rows): `rule_id, rule_name, triggered_at, n_events, top_band, items, email_status, owner_id`. Rules (`alerts_v41.rules`, 2 rows) carry `created_at`, `owner_id`, `owner_name`. API: `/api/s2/alerts41/log`, `/unread-count` (owner scoped; admin sees all with `scope`). | Fine as a source. |
| Report Generator alerts | **Alert Sessions** (`alert_sessions`, `alert_session_runs` in shaktidb_news): 62 sessions, 1,328 runs, 121 runs in the last 7 days. Run = `run_at, status (sent/partial/failed/no_results), article_count, summary, error`. Owner = `created_by`. Social twin: `sm_alert_sessions` / `sm_alert_session_runs` (shaktidb_social): 4 sessions, 32 runs. | Results are visible only inside the Alert Sessions tab and by email. No cross-session "recent runs" endpoint, no notification surface. |
| Login | `user_login_logs` (`login_at`, `logout_at`; 2,023 rows, 42 users) and JWT sessions (8 h). | The server can tell "since the previous login"; nothing uses it. |
| Layout | `TopBar.jsx` is shared by every module and has a **right-hand status area** (AI chat, theme toggle, user chip, logout). | Natural home for a bell. |
| Privacy | Alert sessions and S2 alerts are private to the creator; admins can opt in to see everyone's (`all_users`, `scope`). | Keep exactly this rule. |

## 3. Recommended design

### 3.1 What the user sees
- **Bell in the TopBar right area**, next to the theme toggle. Badge shows the unread count (`99+` cap). It appears on Instability Analysis and the Summarizer (module list is a one-line config).
- **Click opens a notification panel** (dialog under the bell, full-width sheet on phones):
  - header "Notifications", `Mark all read`, filter chips **All · Instability · Report alerts**;
  - groups **New** and **Earlier** (last 30 days);
  - each row: source icon **and** text label, one-line title, one-line detail, **created time** (`dd/mm/yyyy HH:MM IST` plus "5 min ago"), unread dot with hidden "unread" text;
  - click goes to the thing: Instability opens the alert in the S2 alert panel (and pans to its cell); a Report alert opens that run in Alert Sessions.
- **Three kinds of notification**
  1. *Alert fired / result ready* (Instability digest; Alert Session run with `sent`, `partial`, `no_results`, or **failed** which stays until dismissed).
  2. *Alert created* ("Alert 'X' created 14:05 · next check 18:00 · emails to a@b"): shown as a toast right after saving and kept in the list.
  3. *System notice* (the existing "feed stalled" notice).
- **Pop-ups (toasts):** one at a time, batched ("2 new alert results · View"), auto-dismiss after 8 s but paused on hover or keyboard focus; failures and "created" confirmations do not auto-dismiss until read. A toast is shown once per notification per login session.
- **At login:** one "Welcome back: 5 new alerts since 26/10/2026 18:40" toast with a View button, and the badge already set. The panel is **not** forced open.
- **Admin:** sees their own by default; a "Mine / Everyone's" switch (same rule as today) shows others' items with the owner's name.

### 3.2 Accessibility and friendliness (built in, not added later)
- Bell is a real `<button>` with `aria-haspopup="dialog"`, `aria-expanded`, and an accessible name that includes the count ("Notifications, 3 unread").
- Panel: `role="dialog"` with a label, focus moves in on open, **Esc closes**, focus returns to the bell, Tab order is logical.
- Toasts use a polite live region (`role="status"`); failures use `role="alert"`. Nothing relies on colour alone (band names Green/Amber/Red are text, icons differ).
- Respects `prefers-reduced-motion`; targets at least 24 px; visible focus ring; works in both themes with the existing colour tokens.
- Dates follow the repo rule: `dd/mm/yyyy`, 24-hour, with the zone label (`src/lib/dateFormat.js`, module time zone: IST for Instability).
- No sound, no modal that blocks work, no repeated pop-ups after a refresh.

### 3.3 How it is built
**Recommended: aggregate on read, with read state on the server** (no change to the alert schedulers).
- New backend package `notifications_backend/` mounted at `/api/notifications/*` in `unified_api.py` (same pattern as `validation_backend`):
  - `GET /api/notifications?limit=&before=&source=&scope=mine|all` merged, newest first;
  - `GET /api/notifications/unread-count`;
  - `POST /api/notifications/read` (`{upto}` or `{all:true}`);
  - `GET /api/notifications/login-summary` (counts since the previous `user_login_logs` row; remembers it was shown so a refresh or another tab does not repeat it).
- **Source adapters**, each returning `{key, source, kind, title, body, severity, created_at, owner_id, link}` and failing independently (the response says which source was unavailable):
  - S2 v4.1: `alerts_v41.log` (fired) + `alerts_v41.rules.created_at` (created);
  - News Alert Sessions: `alert_session_runs` joined to `alert_sessions.created_by` (fired) + `alert_sessions.created_at` (created);
  - Social Alert Sessions: the `sm_` twins (phase 2).
  Creation times already exist in those tables, so **no change to the create endpoints** is needed for the first version.
- **Read state:** one small table `user_notification_state (user_id, last_seen_at, per-source cursors jsonb, last_login_notified_log_id)` in shaktidb_news next to `app_users`. It follows the user across browsers and devices, unlike the current `localStorage` cursor.
- **Frontend:** `src/layout/NotificationBell.jsx` (+ panel, toast host, hook `useNotifications`) rendered from `TopBar.jsx`; poll every 30-60 s only while the tab is visible and the panel is closed (the pattern in `useAlerts`), plus a refresh on tab focus. Pure helpers (grouping, "since" text, toast batching) are unit-tested like `lib/*.test.js`.
- The existing left-panel bell keeps managing alert rules; its badge reads the same unread count so the two never disagree.

**Not recommended for v1:** a producer-written outbox table with push (SSE/WebSocket). It touches the schedulers across three databases and gains little, because alerts fire hourly or every 6-24 hours.

### 3.4 Cost and risk
- Volumes are small (hundreds of rows), so unread counts are cheap; add a 15 s server cache per user.
- Cross-database reads: S2 alerts are in the `gdelt` DB, sessions in `shaktidb_news`, Social in `shaktidb_social`. Adapters isolate failures.
- Privacy is enforced server-side from the token, never from a client-supplied user id.
- Time-zone and "created" semantics are the main product risk: confirm with the answers below.

## 4. Phases
1. **MVP:** `/api/notifications` with S2 + News Alert Sessions, read state table, bell + panel + toasts + login summary, tests, accessibility checks.
2. Social Alert Sessions, admin "Everyone's" polish, deep links to the exact run or cell, per-source mute.
3. Optional push (SSE) and an email-failure badge.

## 5. Decisions needed
1. Where the bell shows: Instability Analysis only, Instability + Summarizer, or every module.
2. What "created" means: an alert fired / result created (recommended), the alert itself being created, or both (recommended: both).
3. Login behaviour: toast + badge (recommended) or auto-open the panel.
4. Admin view: own only, or own plus an "Everyone's" switch (recommended, as today).
