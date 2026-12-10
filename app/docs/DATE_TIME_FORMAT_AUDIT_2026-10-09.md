# Date/time format audit: dd/mm/yyyy, 24-hour, IST (2026-10-09)

> **Status (2026-10-09): implemented.** Keshav's decisions: the time zone is a per-user, per-module
> display choice (default UTC) and alerts keep the zone they were set in; dates are dd/mm/yyyy
> everywhere, including the date pickers; alert/report/digest emails are in scope; chatbot answers
> are out of scope for now; CSV/Excel exports stay ISO. Day boundaries (S2, ADS-B) are unchanged.
> See CLAUDE.md quirk 14 for how it works. The tables below are the pre-change audit.

**Target, everywhere a user reads a date or time:**

| Kind | Format | Example |
| --- | --- | --- |
| Date | `dd/mm/yyyy` | `09/10/2026` |
| Date + time | `dd/mm/yyyy HH:mm IST` | `09/10/2026 14:05 IST` |
| Where seconds are shown today | `dd/mm/yyyy HH:mm:ss IST` | `09/10/2026 14:05:32 IST` |
| Time only (clocks, chat bubbles) | `HH:mm IST` / `HH:mm:ss IST` | `14:05 IST` |

Always computed with `timeZone: 'Asia/Kolkata'`, never the browser's own zone or UTC.

**Scope of the audit.** Every date/time call site in `src/` (163 matches over 52 files, of which ~40 are number
formatting and were excluded), the 41 native date pickers, and backend code that writes dates into text the UI
shows. Values sent to the API (`toISOString().slice(0, 10)`, query windows) are **not** display and need no
change, except where noted under "day boundaries" below.

**Result: nothing in the app fully meets the target today.** The closest are the top-bar clock and the shared
`formatIST` helper, which are IST but use month names, and the helper is also 12-hour.

## 1. Shared helpers: fix these first (one change covers many screens)

| File | Today | Problem | Used by |
| --- | --- | --- | --- |
| `src/formatIST.js` `formatIST` | `9 Oct 2026, 02:05 pm IST` | month name, **12-hour** | S2 Grid (event list, bell, metrics panel, news), Report Generator (articles, sources, PDF header), Daily Digest history, Alert Sessions |
| `src/lib/platformDateHelpers.js` `formatIST` | `9 Oct 2026, 2:05 pm IST` (`dateStyle: medium`) | duplicate of the above, same problems | nothing (unused; the pages importing this file use only `todayIST` / `dateDaysAgoIST`); delete |
| `src/pages/Feedback/api.js` `formatGivenAt` | `2026-10-09 14:05` | ISO order, **browser time zone**, no IST label | ManageFeedback, AppSurveyList, CustomerReview, FeedbackForm |
| `src/data/chatEndpoints.js` `formatHistoryTime` | browser locale + zone | locale-dependent (mm/dd on en-US browsers) | chat history cards (floating chat) |

**Proposal:** one module, `src/lib/dateFormat.js`, exporting `formatDate`, `formatDateTime` (optional seconds) and
`formatTime`, all built on `Intl.DateTimeFormat('en-GB', { timeZone: 'Asia/Kolkata', hour12: false, ... })` and
appending ` IST`. Every item below then becomes a one-line swap.

## 2. Browser locale and browser time zone (`toLocaleString()` with no arguments)

These show whatever the viewer's machine is set to: `10/9/2026, 2:05:32 PM` on a US-locale browser, any zone.

| File | Lines | What it shows |
| --- | --- | --- |
| `pages/AdminUserTracking/RosterTable.jsx` | 3 | session login/last-seen |
| `pages/AdminUserTracking/ActiveSessionsPanel.jsx` | 3 | active session times |
| `pages/AdminUserTracking/HistoryFeed.jsx` | 3 | navigation history |
| `pages/AdminUserTracking/ChatActivityFeed.jsx` | 3 | chat activity |
| `pages/AdminUserTracking/ChatUsageSummary.jsx` | 7 | chat usage |
| `pages/AdminUserTracking/ModuleActivityFeed.jsx` | 3 | module activity |
| `pages/AdminUserTracking/UserDetailView.jsx` | 10 | per-user timeline |
| `pages/AdminUserTracking/ConcurrencyAlert.jsx` | 24 | "last seen" (time only) |
| `pages/Feedback/FeedbackAuditLog.jsx` | 9 | audit log |
| `pages/UserManagement/UserManagement.jsx` | 1418 | audit / request timestamps |
| `pages/UserProfile/UserProfile.jsx` | 977 | login history |
| `pages/AdsBData/app/pages/UserProfile.jsx` | 703, 1092 | ADS-B requests, alert history |
| `pages/AdsBData/app/components/UserSettingsModal.jsx` | 432, 624 | (dead code per CLAUDE.md, fix anyway or delete) |
| `pages/AdsBData/app/pages/UserPreferencesWindow.jsx` | 1119, 1739 | created / verified dates (date only) |
| `pages/AdsBData/app/pages/Statistics.jsx` | 818 | alert history (time only) |
| `pages/Summarizer/ReportGenerator.jsx` | 70 (`formatDate`) | `Oct 9, 2026` in browser locale |

## 3. Fixed locale but wrong shape, zone or clock

| File | Lines | Today | Problem |
| --- | --- | --- | --- |
| `layout/TopBar.jsx` | 89-90 | `14:05:32` / `09 OCT 2026 IST` | date uses month name |
| `pages/AdminUserTracking/AdminUserTracking.jsx` | 176, 179 | `2:05:32 pm IST` | `en-IN` defaults to **12-hour** |
| `pages/UserManagement/UserManagement.jsx` | 19 (`formatDate`) | `Oct 09, 2026, 02:05 PM` | `en-US`, 12-hour, browser zone |
| `pages/Translator/PostsFeed/PostCard.jsx` | 3-11 | `9 Oct 2026, 02:05 pm` | `hour12: true`, month name |
| `pages/AdsBData/app/pages/Statistics.jsx` | 1541 | `09/10/2026, 14:05:32` | right shape, **browser zone**, no IST label |
| `layout/ChatbotPanel.jsx` | 40, 134, 158, 198, 281, 295 | `14:05:32` | browser zone, no label |
| `layout/FloatingChatBox.jsx` | 59 | `14:05` | browser zone, no label |

## 4. ADS-B: deliberately UTC today (needs a decision, not just a reformat)

The ADS-B app is UTC end to end (CLAUDE.md quirk 14). Its labels can be reformatted to IST easily, but the
**time-travel timeline and the day pickers define their windows in UTC days and UTC minutes-of-day**
(`TimeBar.jsx`, `FlightContext.jsx` `getUTCHours`/`toISOString().slice(0, 10)`, `flightUtils.getHistoricalQueryWindow`).
Showing IST labels on a UTC timeline would put "00:00" at 05:30 IST. Doing it properly means moving the
timeline/day boundaries to IST too.

| File | Lines | Today |
| --- | --- | --- |
| `components/StatusBar.jsx` | 16 | live clock `14:05:32 UTC` |
| `components/Navbar.jsx` | 454, 531 | alert list `2026-10-09 08:35 UTC`, toasts `08:35:32 UTC` |
| `components/DetailPanel/tabs/OverviewTab.jsx` | 92, 341, 343 | zone entry/exit `08:35:32` (UTC, unlabelled) |
| `lib/flightUtils.js` | 306 | map tooltip "last seen" (UTC, unlabelled) |
| `components/DetailPanel/tabs/HistoryTab.jsx` | 53 | day labels `09 Oct` (UTC) |
| `components/DetailPanel/tabs/AnomaliesTab.jsx` | 112 | day labels `09 Oct` (UTC) |
| `components/TimeBar.jsx` | 9-19, 102-112, 289 | `Oct 09, 2026`, hour ticks in UTC |
| `context/FlightContext.jsx` | 43, 101, 417-455 | UTC day / minute arithmetic (query windows) |
| `pages/AdminPanel.jsx` | 529, 920, 1113, 1553 | dead code (CLAUDE.md §dead frontend code) |

## 5. S2 Grid (Instability Analysis): UTC days

| File | Lines | Today | Note |
| --- | --- | --- | --- |
| `pages/S2Grid/charts.js` | 74-76 | axis `Oct 9 14h` (UTC) | reformat + convert to IST |
| `pages/S2Grid/S2LeftPanel.jsx` | 91 | header `2026-06-27 → 2026-10-09` | raw ISO dates from the API |
| `pages/S2Grid/S2MetricsPanel.jsx` | 334 | "Event day" raw ISO | |
| `pages/S2Grid/S2Grid.jsx` | 413 | picked date (UTC day) | the date filter is a **UTC calendar day** on the backend (`s2grid_backend`); showing it as an IST day changes which events it covers. Same decision as ADS-B |

## 6. Native date pickers (41 inputs in 25 files)

`<input type="date">` / `datetime-local` render in the **browser's** locale: a US-locale browser shows
`mm/dd/yyyy`, and no attribute changes that. Every page with a date filter is affected: AdminUserTracking,
ADS-B (History, Anomalies, BorderWatch, Sidebar, TimeBar, Statistics, UserProfile), Feedback (6 files),
S2 Grid, Summarizer (Report Generator, Daily Digest, Alert Sessions), Translator, User Management, User Profile.

`CustomDateRangePicker.jsx` (ADS-B, currently unused) is a hand-built picker; the fix is one shared
`dd/mm/yyyy` picker component (text input + calendar) used everywhere instead of the native input.

## 7. Dates written by the backend and shown in the UI

| Where | File | Today |
| --- | --- | --- |
| ADS-B chatbot answers | `adsb_backend/chat_harness/tools.py:145`, `nl2sql/__init__.py:81` | `2026-10-05 21:19:26 IST` |
| ADS-B chatbot (Yukta path) | model-written text | whatever the model writes; needs a prompt rule |
| Unified News/Social chat "as of" | `unified_chat/intake.py:68, 78` | `Friday, 09 October 2026` (model context; check if it reaches answers) |
| S2 alert emails | `s2grid_backend/service.py:2845` | `09 Oct 2026, 14:05 IST` |
| Report / digest emails | `summarizer_backend/services/emailer.py:45` | `09 Oct 2026, 14:05 IST` |
| ADS-B alert emails / messages | `adsb_backend/main_v3.py:4974, 5455` | `09 Oct 2026, 14:05:32` (no zone) |
| Feedback notifier and Excel export | `feedback_backend/notifier.py:86-87`, `excel_feedback.py:354` | `2026-10-09 14:05` |

CSV/Excel exports (`Statistics.jsx` CSV, feedback Excel) are machine-readable; recommend keeping ISO there unless
you want them changed too.

## Decisions needed

1. **ADS-B and S2 day boundaries.** Reformat labels only (an IST label on a UTC day), or move the timeline,
   day pickers and the S2 date filter to IST days (correct, but touches query logic in frontend and backend)?
2. **Native date pickers.** Replace all 41 with one shared dd/mm/yyyy picker component?
3. **Backend-written text** (chatbot answers, alert/report emails): in scope?
4. **Exports** (CSV/Excel): keep ISO?
