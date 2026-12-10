# Fake News & Propaganda module

Route `/fake-news-propaganda/*`, source in `src/pages/FakeNewsPropaganda/`. It replaces the old Propaganda Detection placeholder
(`/propaganda-detection` now redirects here) and keeps that module's permission key, `propaganda-detection`, so an account's existing
module access carries over unchanged.

## What it does

| Tab | What it is for |
|---|---|
| Check a claim | Paste a claim, post or headline. Finds fact-checks that cover the same claim and trusted-news coverage, by meaning (BM25 + bge-m3 + re-ranker), with a spread/amplification card for the text |
| Live feed | Recent social posts (many platforms, with translations) and trusted-news articles, with model flags (propaganda wording, claims worth checking) and a "Reviewed by N" badge |
| Fact-checks | Searchable library of the fact-check database |
| Review | The labelling tool: mark claims and propaganda techniques, give a verdict, judge the matches. Labels go to `human_labels` in Postgres |
| Team (admins) | Every reviewer's labels, validated counts, active time and recent labels. There is no label download and no practice mode in the platform: labels go to Postgres only |

## How it is put together

```
browser ── /api/factcheck/* ──► Vite dev proxy / nginx ──(prefix removed, Origin cleared)──► Evidence Desk service  (separate; 192.168.200.23:8767)
   │                                                                                              │  Node API + BM25, Python search service (bge-m3,
   │  platform bearer token (same session as every other module)                                  │  re-ranker, propaganda encoder), SQLite caches,
   └───────────────────────────────────────────────────────────────────────────────────────────── │  labels -> Postgres human_labels
                                                                                                    └─ checks every token with this platform's /api/auth/me
```

- **The pages** are the Evidence Desk pages, copied and adapted only where they touch the platform: `api.js` (calls go through the
  platform's `authFetch` to `/api/factcheck`), `auth.jsx` and `reviewer.jsx` (answer the pages' sign-in and reviewer hooks from the
  platform session), `base.js` (the module's address for links) and `fcd.css`.
- **The service is not part of `unified_api`.** It needs several GB of models and vectors and its own data stores, so it runs on its own
  host. The platform only proxies to it. Its routes start at `/api`; the `/api/factcheck` prefix is removed by the proxy
  (`vite.config.js` for development, `nginx.conf` for production; keep the two upstream addresses in step).
- **One login.** The service keeps no accounts and never reads the user table: every request carries the platform bearer
  token and the service validates it with this platform's `/api/auth/me` (cached for about a minute, so a disabled account loses access
  within that time; if the platform cannot be reached, people already signed in keep working for 10 minutes).
- **The reviewer is the login username**, lower-cased. The service ignores any name the browser sends. Nobody is asked for a name.
- **Admins** (`role: admin`) get the Team tab (who is reviewing and how much). The platform offers no label download and no practice mode; every
  label saved goes to Postgres.
- **Active time** is counted by a heartbeat (`/api/factcheck/auth/heartbeat`) once a minute while the tab is visible and the person has
  used the page in the last two minutes, plus any minute in which they open or save a review.

## Styling

Every rule in `fcd.css` is scoped under `.fcd`, which is also the module's scroll container (the platform's main area does not scroll).
Colours come from the platform's theme tokens (`--bg-card`, `--text-primary`, `--blue-electric`, ...), so light and dark follow the
platform theme with nothing of its own. The two class names Fortress styles globally and the module also used (`.badge`, `.hero`) are
renamed `fcd-badge` and `fcd-hero`; keyframes are prefixed `fcd-`. When adding a class, check it against the global stylesheets first.

## Running it locally

```bash
npm install
npm run dev        # the module proxies /api/factcheck to VITE_FACTCHECK_UPSTREAM
```

`VITE_FACTCHECK_UPSTREAM` defaults to `http://192.168.200.23:8767` (the service's address on the internal network). Set it in the root
`.env` or the shell to point at another instance. The service is not run locally: it needs the models, the vector files and database
access that live on its host. Sign in with a platform account; the module appears in the left rail for accounts allowed
`propaganda-detection`.

## Before this goes to production

1. The Fortress host must be able to reach the service. Its address is **not hard-coded**: the frontend image reads
   `FACTCHECK_UPSTREAM` when the container starts (default `http://192.168.200.23:8767`; `nginx.conf` is installed as an nginx
   template, `Dockerfile.frontend`). Point a deployment elsewhere with `docker run -e FACTCHECK_UPSTREAM=http://host:port ...`;
   no rebuild. Development uses `VITE_FACTCHECK_UPSTREAM` the same way.
2. **Rate limits are per signed-in user in the service** (per client address only for requests without a sign-in), so people behind the
   same proxy do not share one allowance.
3. **Module permission is enforced by Fortress's nginx before a request reaches the service.** Every `/api/factcheck/` request is
   first checked with `auth_request` against this platform's `GET /api/auth/module-access/propaganda-detection`
   (`news_backend/routers/auth.py`): 204 lets it through, 401 (not signed in) and 403 (no access to the module) are returned to the
   browser and the service never sees the request. Admins are always allowed, same rule as the frontend. The development proxy in
   `vite.config.js` does not run this check. Setting `EDUI_AUTH_MODULE=propaganda-detection` on the service as well is optional
   defence in depth (it would also cover anyone calling the service's own address directly).
4. The standalone Evidence Desk page on the service's own address should be switched off (or left behind its own sign-in) once this
   module is live, so there is one front end.

## Chat: "Apply fact-check" switch

A switch in the input bar of both chat surfaces (`src/layout/FloatingChatBox.jsx`, `src/layout/ChatbotPanel.jsx`), shown only to people who may use this module (`propaganda-detection`). Off by default; the choice is kept per person in the browser. Turning it on shows a warning that responses may be delayed.

While it is on, each chatbot answer is shown first and a card fills in under it: the answer is split into its separate claims and **each claim is fact-checked on its own**. The card shows an overall summary, figures (claims checked, published fact-checks and organisations, trusted outlets, claims with no close match) and a rating bar, then one block per claim with its fact-checks (rating, organisation, date, original link), the trusted outlets that reported it (green verified seal), a timeline of when each was published against the date of the source the answer cited for that claim, and a per-claim **Open in Check a claim** button (it pastes that claim, not the question, where the loosely related results that the card leaves out can be seen and the wording or date changed). The card reports what was found, never whether a claim is true.

- Code: `src/layout/factcheck/` (`useFactCheckSwitch.js`, `FactCheckSwitch.jsx`, `FactCheckCard.jsx`, `ClaimTimeline.jsx`, `VerifiedBadge.jsx`, `restoreFactChecks.js`, `factcheck.css`); `api.chatCheck*` in this module's `api.js`; `CheckPage` opens the review panel when it is reached with `state.review`.
- Service (Evidence Desk): the card calls, in order, `POST /api/chat-check/claims {question, text}` (split the answer), `POST /api/chat-check/claim {key, index, sourceDates}` once per claim (three at a time), then `POST /api/chat-check/summary {key}`. `POST /api/chat-check/lookup {items}` returns finished fact-checks for answers already in a conversation. Code: `backend/src/claims.js`, `chatcheck.js`, `brief.js`. `POST /api/check/brief` (one check of the whole text) is kept but the chat no longer uses it.
- Claims: split by the Gemma server the chatbot uses (`EDUI_BRIEF_URL`, `EDUI_BRIEF_MODEL`; no key; 30 s limit) into at most 6 self-contained, checkable sentences, each with the citation ids (N-016, S-003) the answer gave it. If the model is unavailable or returns nothing usable, a rule-based splitter picks the checkable sentences instead. Lead-ins, opinions and "no data" sentences are skipped.
- Claim dates: the earliest `published_at` of the sources the answer cited for the claim (the chat sends them as `sourceDates`); it anchors the check and marks the timeline. No cited source with a date means no date, and the card says so.
- Only close matches ("Close", "Very close") are listed; weaker ones are counted and left out.
- Main claim: the first claim is a short general one built from the question and the answer together (what a fact-checker would title it), because long detailed claims often match published fact-checks only weakly. It is also checked as the question was asked, and shown tagged "Main claim". It is left out when the answer states no specific checkable event.
- Saved with the conversation: when a card finishes, the chat saves it to the platform database (`PUT /api/unified-chat/factchecks`, table `chat_factchecks`, code in `backend/chat_factchecks/`), one row per person, conversation and answer, for every chat mode (unified, News, Social). Reopening a conversation from History looks the cards up (`POST /api/unified-chat/factchecks/lookup`); deleting a conversation deletes its cards (the three delete-session endpoints call `chat_factchecks.store.delete_session`; deleting a single turn leaves its card until the conversation is deleted). The table is created automatically the first time a card is saved or looked up (`backend/chat_factchecks/migrations/001_chat_factchecks.sql`, idempotent; nothing to apply by hand). If the database cannot be reached the endpoints answer 503, the card works as usual and is simply not remembered. The Evidence Desk's own `data/chatcheck.sqlite` only holds the cards while they are being built.
- Summary text: written by the same Gemma server from the per-claim figures only. If it is unavailable, slow (12 s) or states a verdict, a fixed-format summary is used instead.
- Rate limits in the service are counted per signed-in person, not per address, because behind the proxy every request shares one address.
