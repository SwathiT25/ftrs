# How SICD (GeoInt / Fortress) people sign in through SNSF: the complete guide

*State described: 19-10-2026. Written from the code on disk and checked against the running stack on `<server-ip>`. Contains no passwords, tokens or connection strings; ask the owner for secrets and never put them in this file or in git.*

**Contents**
1. The idea
2. What a person experiences
3. The parts and where they run
4. The sign-in, step by step (cookie flow)
5. The sign-in when the browser will not keep a cookie (cross-site http frame)
6. What SICD checks before letting someone in
7. How SICD stays in step with SNSF
8. The database (SNSF/Sakthi and SICD's own)
9. The keys and secrets GeoInt itself needs
10. Settings: what to declare, and where
11. Network: subnets, ports, routes
12. Deploying and checking (SICD, SNSF, pre-flight)
13. What must line up, and the limits
14. Security properties
15. What is done, and what needs improving
16. Troubleshooting runbook
17. Related changes made in the same work
18. Glossary

---

## 1. The idea

People sign in **once, in SNSF**. When they open **Satellite Imagery** in SNSF, SICD (GeoInt) opens inside it and signs them in **as the same person**. They never type a second password to get in, and SICD never stores their SNSF password. The one exception: before an administrator turns an **automatic scan** on, SICD asks for the password again; SICD passes it to SNSF to check, once, and keeps nothing.

- **SNSF decides who the person is.** It checks the password and says "this is account 43, active".
- **SICD decides what that person may do**: approved or not, which role, which regions.
- **It is single sign-on (SSO)**, built as a hand-written authorization-code flow with PKCE (a one-time code that SICD's server confirms directly with SNSF's server). It is not OpenID Connect or SAML, and it is not a shared cookie or a shared key.

---

## 2. What a person experiences

1. Sign in to SNSF as usual.
2. Open **Satellite Imagery**. SICD appears inside SNSF and signs them in automatically (about a second).
3. **First time ever:** SICD creates their account. Depending on the policy they are approved straight away (with the default role), or they see "Your SNSF account is recognised. An administrator must approve your access before you can enter." An administrator then approves them in SICD and gives a role and regions.
4. **Signing out of SNSF** ends their SICD session within about 30 seconds.
5. If SICD is opened directly (not inside SNSF), it shows a "used inside SNSF" page with a health panel (no link to SNSF), not a password form. An operator can use `?local=1` for the break-glass local login.
6. If sign-in fails they see "Could not sign you in" with a **Try again** button.

---

## 3. The parts and where they run

| Part | Where | Role |
|---|---|---|
| SICD backend | container `geoint-fortress-backend` (port 8765 inside Docker) | Access engine: sign-in, sessions, roles, regions, audit |
| SICD frontend | `geoint-fortress-frontend`, published on **8096** | UI and nginx proxy |
| SICD Phoenix | `geoint-fortress-phoenix` (UI on `127.0.0.1:6096`) | Tracing |
| SNSF (this host) | `snsf-frontend` **9002**, `snsf-backend` 9003, `snsf-phoenix` 9004/9005 | Identity provider |
| SNSF (other servers) | `<server-ip>:8301`, `<server-ip>:8301` | The same product on its own server |
| DuckDB | `<prod-repo>/data/db/geoint_master.duckdb` (about 2.9 GB) | SICD's data and its access tables |
| Sakthi PostgreSQL | `shaktidb_news` | SNSF's `app_users` and SICD's `satellite_users` |

SICD project name `geoint_fortress`, network `geoint-fortress-net` (`172.16.250.0/24`). SNSF project `fotress_snsf-fork` (`10.93.0.0/24`), started with `docker-compose-kavin.yml` from `/data/keerthana/Kavin/Fotress_SNSF-Dev`.

---

## 4. The sign-in, step by step (cookie flow)

Used when GeoInt is opened directly, or framed by an SNSF on the same site.

**What SNSF provides** (`backend/news_backend/routers/sso.py`, prefix `/api/auth/sso`; the routes exist only when `SNSF_SSO_GEOINT_URL` is set, otherwise they answer 404):

| Endpoint | Caller | What it does |
|---|---|---|
| (page) `/sso/authorize` = `src/pages/Sso/SsoAuthorize.jsx` | the browser, inside SNSF's signed-in session | Reads `client_id`, `redirect_uri`, `state`, `code_challenge` from the URL, calls `/code`, redirects to GeoInt. It cannot choose where the code goes |
| `POST /code` | that page, with the person's bearer token | Checks the sign-in is still open; `client_id` is `geoint`; `redirect_uri` is GeoInt's origin plus `/<prefix>/access/sso/callback`. Stores `{user, challenge, redirect_uri, sign-in id}` **in memory for 60 s** (max 5000). Returns the redirect with `code` and `state` |
| `POST /redeem` | GeoInt's backend (server to server) | Pops the code (one use), same `redirect_uri`, `SHA-256(code_verifier) == challenge`, re-reads the account (must be active), checks the sign-in is still open. Returns `{user, session.id}`. Needs `X-SSO-Client-Secret` only when a secret is configured. 30 failures a minute trips a brake |
| `POST /sessions/check` | GeoInt's backend | Given sign-in ids, returns which have ended |
| `GET /users` | GeoInt (only with a shared secret) | Account list for sync (not needed when Sakthi is read directly) |

**What GeoInt provides** (`access/routes.py`, under `/fortress/access`, all public routes in `access/policy.py`):

| Endpoint | What it does |
|---|---|
| `GET /sso/start?snsf=<origin>[&bind=<hash>]` | Checks the origin is on the trusted list, builds the attempt, 302 to SNSF |
| `GET /sso/callback?code&state` | Cookie flow: finishes the sign-in and redirects into the app. Cookie-less flow: hands `code` and `state` to the page |
| `POST /sso/complete` | Cookie-less flow only: finishes with the page's secret and returns the session token |

**The sequence**
```
Browser (SNSF page)        GeoInt (framed)              SNSF backend             Sakthi / DuckDB
   | open Satellite Imagery   |                              |                        |
   |--- iframe GeoInt/?sso_as=<id>&theme=.. ---------------->|                        |
   |                          | GET /session -> not signed in |                        |
   |                          | GET /sso/start?snsf=<framing SNSF origin>              |
   |                          |  trusted-list check; make state + PKCE verifier        |
   |                          |  verifier+state -> signed HttpOnly cookie (10 min)     |
   |<-- 302 SNSF /sso/authorize?client_id=geoint&redirect_uri=..&state=..&code_challenge=..
   |--- SNSF page (signed in) POST /api/auth/sso/code ------>|                        |
   |                          |                              | one-use code, 60 s      |
   |<-- redirect GeoInt /sso/callback?code=..&state=.. -------|                        |
   |--- GET /sso/callback --->| compare state with cookie     |                        |
   |                          | POST /api/auth/sso/redeem (code, verifier, redirect_uri)
   |                          |----------------------------->| check PKCE, re-read user|
   |                          |<-- {user, session.id} -------|                        |
   |                          | find/create person by SNSF account id ---------------->|
   |                          | policy, approval, status                               |
   |                          | create session; record (session, SNSF sign-in id)      |
   |<-- 303 + Set-Cookie (HttpOnly session) ------------------|                        |
```

**Why the code is safe.** GeoInt makes a random **verifier** and sends SNSF only its hash (the **challenge**). SNSF ties the code to that hash. To redeem, GeoInt must present the original verifier; SNSF hashes it and compares. Someone who copies the code from a URL does not have the verifier. A code lasts 60 seconds, works once, and only with the same `redirect_uri`.

---

## 5. The sign-in when the browser will not keep a cookie

Over plain http, when SNSF and GeoInt are on **different sites** (for example SNSF `<server-ip>:8301` and GeoInt `<server-ip>:8096`), the browser refuses to keep GeoInt's cookie inside the frame. The one-time-code exchange is identical; only where GeoInt keeps its state changes.

1. The page makes a random **secret** in its own `sessionStorage` and starts with `/sso/start?snsf=...&bind=<SHA-256 of the secret>`. (crypto.subtle is not available on plain http, so a small SHA-256 is built in: `frame-session.ts`.)
2. The server builds a **signed 10-minute `state`**: `b.<nonce>.<expiry>.<index in trusted list>.<tag>`, where `tag` is an HMAC with the pepper. The **PKCE verifier is derived**: `HMAC(pepper, nonce|expiry|origin|bind hash)`. Nothing is stored on the server.
3. SNSF returns the code. The callback hands `code` and `state` to the page in the URL fragment (`#sso_cb=...`).
4. The page posts `code`, `state` and the **secret** to `POST /sso/complete`. The server checks the tag and expiry, rebuilds the verifier from the secret and redeems with SNSF. Someone who saw only the callback URL cannot finish it.
5. The reply carries the **session token**. The page keeps it in `sessionStorage` and sends it as `X-GeoInt-Session` on every same-origin request: the fetch guard (`fetch-guard.ts`), the access client (`client.ts`), and the map's own data and tile requests (`map-controller.ts` and the GeoLens plugin). The server accepts that header only when SNSF sign-in is on (`middleware.py`) and checks it exactly like a cookie session (idle and absolute limits, revocation).

**Limits of this mode:** direct browser loads (`<img>`, downloads, `window.open`) carry no header (GeoInt fetches its own pictures and downloads with the header for you); the token is readable by script in that frame (unlike an `HttpOnly` cookie). HTTPS plus `GEOINT_COOKIE_CROSS_SITE=true` would remove the need for it.

---

## 6. What SICD checks before letting someone in (`_sso_complete`)

| Check | Result |
|---|---|
| Is the SNSF on the trusted list? | If not, refused (`snsf_not_trusted`) |
| Is the code valid, unused, unexpired, with the right verifier? | If not, refused (`bad_code`, `state_mismatch`) |
| Is the SNSF account active? | If not, refused (`inactive`) |
| Find or create the person **by SNSF account id** (never e-mail) | A pre-registered username binds once, within `bind_until`. A newcomer starts `pending` / `invited` |
| Role policy: `GEOINT_SSO_ROLE_MAP` and `GEOINT_SSO_AUTO_APPROVE_ROLE` | May approve a newcomer with a role. An administrator's decision is never overridden; a declined person never gets in |
| Approval | `pending` waits for an administrator, `denied` is refused |
| Status in SICD | `disabled` and `deleted` are refused. If SICD and Sakthi disagree, the more restrictive one wins |
| Two-step sign-in | Removed from the product: nobody is asked for a second step |
| Session | Created, linked to the SNSF sign-in id, outcome audited |

Audit actions written: `auth.sso.login` (with `outcome` and `details.reason`), `auth.sso.provision`, `auth.sso.bind`, `auth.sso.policy`, `auth.sso.session_ended`, `auth.sso.sync_disable`, `auth.sso.sync_enable`.

---

## 7. How SICD stays in step with SNSF

| What | How often | Effect |
|---|---|---|
| Sign-out check (`sso_revalidate`) | every 30 s (`GEOINT_SSO_SESSION_CHECK_SECONDS`) | For each trusted SNSF, asks which sign-ins ended and revokes the matching SICD sessions. Sessions from different SNSFs are tracked separately (`snsf_sessions.snsf_jti` is `<origin>\|<id>` for any SNSF other than the main one). **If an SNSF is unreachable, nobody is signed out** |
| Account sync (`sso_sync_users`) | every 10 min by default (`GEOINT_SSO_SYNC_MINUTES`) | Brings **every SNSF account** into SICD and gives policy roles; refreshes names; disables people who were disabled or deleted in SNSF; re-enables those re-enabled there, unless an administrator disabled them in SICD |
| Reconcile (`sso_reconcile`) | with the sync | Copies people only known to DuckDB into Sakthi, mirrors profile columns, and makes SICD follow Sakthi when Sakthi says disabled or denied |

An SNSF that is down at sign-in time gives "SNSF could not be reached to check your sign-in". Existing sessions are kept.

---

## 8. The database

SNSF owns **identity**. SICD owns **access**.

### 8.1 Sakthi PostgreSQL (`shaktidb_news`): table `satellite_users` (`access/sakthi/satellite_users.sql`)

One row per SICD person who signs in with SNSF, linked to SNSF's `app_users`. Username, password, e-mail, SNSF role and the active flag stay in `app_users` and are read through the link.

| Column | Meaning |
|---|---|
| `user_id` (PK, text) | SICD's person id (same as `users.user_id` in DuckDB) |
| `snsf_user_id` (bigint, **unique, not null**, FK to `app_users(id)`, update/delete cascade) | The SNSF account. If SNSF deletes the account, this row goes too |
| `customer_id`, `full_name` | Mirrored from SICD |
| `status` | `invited`, `active`, `disabled`, `deleted` |
| `approval` | `pending`, `approved`, `denied` |
| `origin`, `approved_by`, `approved_at` | How the row arose; who approved (`policy:sso` means the role policy) |
| `snsf_active`, `last_login_at`, `last_seen_at` | Activity |
| `password_changed_at`, `must_change_password`, `auth_provider`, `external_id`, `attributes_json`, `grants_version`, `locked_until`, `created_at`, `updated_at`, `deleted_at` | Copies of SICD's own user columns |

SICD reaches it with a restricted role (`geoint_sat`, DSN in `GEOINT_SAT_DB_DSN`) that can touch only this table. Nothing else in Sakthi is changed. Without the DSN, the same link data lives in DuckDB `snsf_links`.

### 8.2 SICD's own database (DuckDB `geoint_master.duckdb`; migrations `access/migrations/0001`-`0004`)

| Table | What it holds |
|---|---|
| `users` | SICD's person row: `user_id`, `customer_id`, `email`, `full_name`, `status`, `auth_provider` (`snsf`), `external_id` (SNSF account id), `attributes_json`, `grants_version`, `locked_until`, `last_login_at`, timestamps, `deleted_at`. Roles, regions, sessions and audit all point to this id |
| `sessions` | `session_hash`, `user_id`, `csrf_token`, `auth_time`, `mfa_verified_at`, `step_up_until`, `restricted`, `grants_version`, `ip`, `user_agent`, `created_at`, `last_seen_at`, `expires_at`, `revoked_at`, `revoked_reason` |
| `snsf_sessions` | `session_hash`, `snsf_user_id`, `snsf_jti`, `created_at`: which SNSF sign-in each session came from (no foreign key and no secondary index, on purpose) |
| `snsf_links` | The same link data as `satellite_users`, used only when Sakthi is not configured |
| `roles`, `permissions`, `role_permissions`, `user_roles`, `role_grant_requests` | What people may do |
| `region_groups`, `region_group_members`, `user_region_grants`, `user_group_grants` | Which regions they see |
| `login_attempts`, `one_time_tokens` | Throttling, tokens |
| `password_history` | Local-account security (not used by SNSF people). The tables `mfa_totp`, `mfa_recovery_codes` and `login_challenges` still exist from older versions but are empty and unused |
| `audit_log`, `audit_head`, `audit_anchor` | Hash-chained, tamper-evident audit trail |
| `service_accounts`, `alert_reads`, `kv` | Service tokens, alert read state, small settings |

### 8.3 How the two fit
```
SNSF app_users (identity)  <-- snsf_user_id -->  satellite_users (Sakthi: approval, status)
                                                       |  same user_id
                         SICD users, sessions, roles, regions, audit (DuckDB)
```

### 8.4 One database, one writer
DuckDB allows one writing process per file. The live file is `geoint/data/db/geoint_master.duckdb`. `Fotress_SICD-Dev/data/db` (1.2 GB) is an **older, different** copy.

---

## 9. The key GeoInt itself needs

SNSF proves **who** the person is, but GeoInt still runs its **own session**. That needs one secret that lives only in GeoInt's `.env` (never in the database, never in git, never in chat).

| Key | What it is | What it does | If it is missing or changed |
|---|---|---|---|
| `ACCESS_PEPPER` (32+ characters) | A secret mixed into hashing and signing | Signs the SNSF sign-in attempt (`geoint_sso_tx`) and the cookie-less `state` tag, derives the PKCE verifier, hashes login-attempt identifiers (no raw IPs, names or e-mails stored), and peppers local break-glass password hashes (HMAC then scrypt) | GeoInt refuses to start. If changed: local password hashes stop verifying and in-flight sign-ins fail |

- **SNSF people have no GeoInt password.** The pepper's password role applies only to local break-glass accounts. Its signing and hashing roles run on every SNSF sign-in.
- **The keys travel with the database.** A copied or restored database needs the **same** value on the new server. Reuse them for a migration, a restore, or several copies of the same database. Generate **new** ones for a brand-new database, a separate environment, or after exposure.
- **Generate** it with `python3 -c "import secrets;print(secrets.token_hex(32))"`; keep a copy apart from the database backups.
- **Rotate** without breaking anyone: new value in `ACCESS_PEPPER`, old value in `ACCESS_PEPPER_PREVIOUS`; remove the old ones once everything has been re-saved. `*_FILE` variants suit Docker secrets.
- `GEOINT_ACCESS_MODE=enforce` makes both required.
- **Optional shared key** (`GEOINT_SSO_CLIENT_SECRET` in GeoInt, `SNSF_SSO_GEOINT_SECRET` in SNSF's backend env, same 32+ character value): not set today. Redemption then relies on PKCE alone.
- Also keep out of git and chat: the Sakthi DSN, SMTP, Planet, NAS and GitHub credentials. Several were pasted in chat and should be rotated, and the GitHub token printed in a build log should be treated as leaked.

---

## 10. Settings: what to declare, and where

### GeoInt `.env` (git-ignored; template `.env.example`), then `docker compose up -d`

| Variable | Meaning | Value here |
|---|---|---|
| `GEOINT_SSO_MODE` | `production` (SNSF only), `development` (SNSF username/password form), `off` | `production` |
| `GEOINT_SSO_SNSF_URL` | Optional: the first address of `GEOINT_SSO_SNSF_URLS` is the main SNSF (used when the framing SNSF is unknown; also the "Open SNSF" target) | not set (the first trusted address, `http://<server-ip>:9002`, is used) |
| `GEOINT_SSO_SNSF_URLS` | **Trusted list**: every SNSF allowed to sign people in (space or comma separated, `scheme://host:port`, no path) | `http://<server-ip>:9002 http://<server-ip>:8301 http://<server-ip>:8301` |
| `GEOINT_EMBED_ORIGINS` | Derived from the trusted list: who may frame GeoInt (CSP `frame-ancestors`, postMessage origins) | automatic |
| `GEOINT_SAT_DB_DSN` | Sakthi connection (restricted role) | set (not shown) |
| `GEOINT_SSO_ROLE_MAP` | SNSF username to GeoInt role | `developer_testing=platform_admin,admin=customer_admin` |
| `GEOINT_SSO_AUTO_APPROVE_ROLE` | Default role for people no administrator decided about | `watchstander` |
| `GEOINT_SSO_SYNC_MINUTES`, `GEOINT_SSO_SESSION_CHECK_SECONDS` | Sync and sign-out check intervals | 10, 30 |
| `GEOINT_SSO_CLIENT_SECRET` | Optional shared secret | empty |
| `GEOINT_COOKIE_CROSS_SITE` | `true` only for HTTPS cross-site frames | not used |
| `ACCESS_PEPPER` | Section 9 | set (not shown) |
| `GEOINT_HOST`, `GEOINT_UI_PORT` | This server's address and the published port. The link address (`FORTRESS_PUBLIC_BASE_URL`, used for alert and invite e-mails) is built as `http://<GEOINT_HOST>:<GEOINT_UI_PORT>` when it is not set. Sign-in itself reads GeoInt's address from the request, so it needs neither | `<server-ip>`, `8096` |
| `COMPOSE_PROJECT_NAME`, `GEOINT_NETWORK_NAME`, `GEOINT_SUBNET` | Isolation of the stack | `geoint_fortress`, `geoint-fortress-net`, `172.16.250.0/24` |

**Why an origin (scheme + host + port) is declared at all.** It is the only unit browsers use to decide who may frame whom, and it fixes where the sign-in code is sent and whose server GeoInt asks to confirm it. It must match exactly: a different port is a different SNSF.

### SNSF
| Setting | Where | Value |
|---|---|---|
| GeoInt's address (baked into the frontend at build time; the compose file copies it to `SNSF_SSO_GEOINT_URL` for the backend) | `Fotress_SNSF-Dev/.env`: `VITE_SATELLITE_IMAGERY_URL` | `http://<server-ip>:8096/` |
| Ports, container names, subnet | `.env`: `SNSF_FRONTEND_PORT` 9002, `SNSF_BACKEND_PORT` 9003, `SNSF_PHOENIX_PORT` 9004, `SNSF_PHOENIX_OTLP_PORT` 9005, `SNSF_*_CONTAINER`, `SNSF_SUBNET` | read by `docker-compose-kavin.yml` |
| Project name | `.env`: `COMPOSE_PROJECT_NAME` | `fotress_snsf-fork` |
| Optional shared key | SNSF backend env: `SNSF_SSO_GEOINT_SECRET` | not set; the compose file has no line passing it |
| Extra allowed return addresses | `SNSF_SSO_GEOINT_REDIRECT_URIS` | not set |

No SNSF change is needed beyond these. SNSF's SSO code (provider routes, authorize page, the frame) was added on 13-10-2026 in the commit "GeoInt single sign-on: provider endpoints, authorize page, theme hand-over, deploy settings".

---

## 11. Network: subnets, ports, routes

**`GEOINT_SUBNET`** is the private address range of GeoInt's Docker network. Docker creates a virtual switch (a bridge) on the host and gives each container an address from the block. Here: subnet `172.16.250.0/24`, bridge/gateway `172.16.250.1`, phoenix `.2`, backend `.3`, frontend `.4`. The containers find each other by name (`backend:8765`); people reach only the published ports (8096, and 6096 on localhost).

**Why it is pinned.** The host's routing table sends traffic by address range. If Docker picks a block that overlaps the real LAN, the host thinks those addresses are on the bridge. Docker's next free block on this host is `192.168.192.0/20`, which covers `192.168.200.x` (the other SNSF servers' LAN, including aryabhata at `<server-ip>`). With it, packets from aryabhata arrive but the replies go into the bridge; connections time out and traceroute dies after the gateway. This has happened on this host. A fixed subnet outside Docker's pool order prevents it.

- `172.16.250.0/24` was chosen because Docker's automatic `/16` pools start at `172.17` and the `192.168.x.0/20` pools are used up, and nothing on this host uses it. **I could not verify** that nothing on the wider LAN uses `172.16.250.x` (user machines are on `172.16.220.x`). Ask the network owner, or move it with `GEOINT_SUBNET` to a range confirmed free (`10.93.0.0/24` is used by SNSF).
- Other stacks pin theirs too: SNSF `10.93.0.0/24`.
- **Check any time:** `ip route get <server-ip>` must say `via 10.10.116.1 dev eno2`. If it says `dev br-...`, a Docker network overlaps: `docker network ls -q | xargs docker network inspect -f '{{.Name}} {{range .IPAM.Config}}{{.Subnet}} {{end}}' | grep 192.168.19`.
- **Permanent fix:** set `default-address-pools` in `/etc/docker/daemon.json` to a range your LAN does not use (needs a Docker restart that touches every stack on the host, so coordinate).
- Ping between the two subnets is blocked by the network, which is normal. Test with TCP.

**Ports used here:** GeoInt 8096 (UI), 6096 (Phoenix, localhost); SNSF 9002 (site), 9003 (API), 9004 (Phoenix UI), 9005 (OTLP). Ports 8300, 8301, 6018 and 4317 are held by another team's `topicmodel-*` stack, which is why the SNSF compose file takes its ports from `.env`.

---

## 12. Deploying and checking

### 12.1 One command: `docker compose up -d --build`

There are no host scripts. `docker compose up -d --build` starts three containers: `backend`, `frontend` and `phoenix`. The checks run inside the backend:

| When | What | What it does |
|---|---|---|
| Backend start | pre-flight gate | Read-only. A missing database or an empty weights folder is a **warning** (it copies nothing). It checks the keys, the address, the trusted SNSFs, that GeoInt's Docker network does not overlap the machines named in `.env`, the database, weights, NAS shares, disk, the Sakthi login and the backup status. A FAIL stops the backend with a plain message (`docker compose logs backend`) |
| After the frontend is healthy | end-to-end test | For every trusted SNSF it checks GeoInt starts a sign-in, reaches its sign-in API, that SNSF's page answers, that it may frame GeoInt, and **that the GeoInt address baked into that SNSF equals this GeoInt's address**. A failure prints the exact line to change under "To do by hand". Report only |
| Once, on demand | `docker compose run --rm sakthi-setup` | Creates the restricted login and the `satellite_users` link table in the Sakthi database; needed only when the gate says the table is missing |

Read the results: `docker compose logs backend` (the gate first) and `data/logs/backend/verify.log` (the end-to-end test). `GEOINT_PREFLIGHT` and `GEOINT_VERIFY` (`enforce` | `warn` | `off`) relax them (`enforce` for the test only means it reports failures; it never stops anything).

**First deploy on a new server**
1. Mount the NAS shares on the host (by hand: `sudo mount -t cifs //server/share /mnt/point -o username=...,vers=3.0,ro`, or `/etc/fstab`).
2. `cp .env.example .env && chmod 600 .env`, fill it in, and for a **new** database add the keys once:
   `printf 'ACCESS_PEPPER=%s\n' "$(openssl rand -hex 32)" >> .env`
   (A copied database needs its **original** keys instead.)
3. Copy the database and the model weights over yourself (nothing in `docker compose` does it), for example from the source server:
   ```
   mkdir -p data/db services/satellite_imagery_service/geoint/weights
   scp <user>@<server-ip>:<prod-repo>/data/db/geoint_master.duckdb data/db/ &
   scp -r <user>@<server-ip>:<prod-repo>/services/geoint/weights/. services/satellite_imagery_service/geoint/weights/ &
   wait
   ```
   (the `&` and `wait` run the two copies at the same time; `rsync -a --partial` instead of `scp` resumes an interrupted copy).
4. `docker compose up -d --build`. If the database or the weights are still missing the gate only **warns** and everything starts: the backend creates an empty database, and change detection runs without weights.
5. `docker compose logs backend` (the gate) and `cat data/logs/backend/verify.log`.
6. If you copy the database **after** the first start, run `docker compose stop backend` first (the backend has already created its own empty file, and DuckDB allows one process), copy, then `docker compose up -d`. Weights can be copied while it runs; then `docker compose restart backend` so the models load.

**Sakthi credentials.** `GEOINT_SAT_DB_DSN` (the restricted login) stays in `.env`. Only the one-time **administrator** connection that creates that login and the `satellite_users` table is kept apart: put `GEOINT_SAT_ADMIN_DSN=postgresql://<admin>:<pw>@<host>:<port>/<db>` in a file **`.env.admin`** (git-ignored, read only by the `sakthi-setup` container), or in front of the command, then run `docker compose run --rm sakthi-setup` once. The backend, the gate and the test never see it, and the gate stops the deploy if it is found in `.env`. After the first run you can delete `.env.admin`. An existing role's password is never changed. What it creates: one login (`geoint_sat`, `SELECT` on six `app_users` columns) and the link table `satellite_users` (`snsf_user_id` to `app_users`, plus GeoInt's own approval and status columns). Nothing in SNSF's tables changes.

**Folders** need no script: Docker creates the `./data/...` folders on first start, and the backend's entrypoint sets their owner.

**By hand, and why**

| By hand | Why |
|---|---|
| **Mount the NAS shares on the host** | A container started by compose must not be given root on the host; the gate fails with a clear message when a share is not mounted |
| Fill `.env` once; create the key once per new database | Secrets come from a person; never in git |
| Copy the database file and the weights over (the commands above) | They live on another machine; the compose stack does not fetch files from it |
| Install Docker with Compose (and the NVIDIA runtime) on the host | Compose cannot install itself |
| Tell each SNSF this GeoInt's address: `VITE_SATELLITE_IMAGERY_URL=<GeoInt address>/` in that SNSF's `.env`, then rebuild its frontend | The address is baked into SNSF at build time, and SNSF accepts only an explicitly configured GeoInt. Only that SNSF's operator can do it; `verify` prints the exact line |
| Add a new SNSF to `GEOINT_SSO_SNSF_URLS`, then `docker compose up -d` | The trusted list is explicit on purpose |

### 12.1b Backups (on by default; this server's `.env` sets `GEOINT_BACKUP=off`)

The database is treated as static, so the nightly backup is off. Know what that means: the imagery data does not change, but the sign-in records in the same file do (sessions, the audit trail, approvals and roles). Without a backup the copy of the database file on the source server is the only one to start from, and anything written since is lost. `GEOINT_BACKUP=on` turns the backup on; this is how it works.

The backend takes the backups itself (`platform/backup.py`): no cron, no script, **no downtime**.

| | |
|---|---|
| **What a backup is** | A verified `EXPORT DATABASE` into a dated folder: every table as zstd-compressed Parquet plus the schema,. Taken in one read transaction, so it is a consistent snapshot while GeoInt keeps running (the API pauses only for the export, a few seconds) |
| **Why this kind** | Measured on the live database: the database file is 2.9 GB but a backup is **0.15 GB** (about 19x smaller), and the whole backup including its check takes about 20 s. A plain file copy would be 2.9 GB, would need the backend stopped, and cannot be proven good without opening it |
| **How it is proven** | Every backup is imported into a throwaway database and every table's row count must equal the Parquet row count; checksums are written and checked again before any restore. A failed backup removes itself and never prunes. A restore falls back to the next older backup if the newest is damaged |
| **How many** | 7 daily (the newest of each of the last 7 days) + 4 weekly (the newest of each of the 4 weeks before that) = at most 11 backups, about **1.7 GB** in total (the old plan kept 5 copies of 2.9 GB = 14.5 GB). `GEOINT_BACKUP_DAILY` / `GEOINT_BACKUP_WEEKLY` change it; `DAILY=1 WEEKLY=0` keeps only last night's (about 0.15 GB) |
| **When** | Every day at 03:00 (`GEOINT_BACKUP_AT`, zone `GEOINT_BACKUP_TZ`, default Asia/Kolkata), and once about 90 seconds after a start if there is no backup yet or the newest is older than 26 hours (a missed night) |
| **Where** | `data/backups/geoint-<UTC date-time>/` (folder names are UTC). A backup on the same disk does not survive the disk: set `GEOINT_BACKUP_MIRROR_DIR` to another disk or share and each new backup is copied there too |
| **Restore** | Manual only: `restore_latest(<db path>, <backups folder>)` in `geoint.platform.backup` rebuilds a database from the newest backup that verifies (it never overwrites an existing database). Nothing restores automatically |
| **Status** | `data/backups/STATUS.json` (last success, size, last error); the backend start log shows the newest backup's age; a failure is logged as ERROR in `data/logs/backend/error.log` and retried 3 times at 30-minute intervals |
| **Not backed up** | Imagery (it lives on the NAS), temporary outputs (regenerable) and logs. (`audit-anchors.log` IS included: it is a few KB and is restored with the database.) |
| **Off** | `GEOINT_BACKUP=off` |
| **Keys** | The backup holds your data, not `ACCESS_PEPPER`. Keep it in a separate safe place; restoring on another server needs it |

### 12.1c Opening GeoInt inside SNSF: why it is quick, and what is left

On the first visit of a tab there is no GeoInt session, so a sign-in round trip is unavoidable (GeoInt to SNSF's `/sso/authorize` and back). What was removed is everything around it:
- **One steady screen.** `index.html` paints a boot splash (SNSF's own look and theme) before any JavaScript arrives, and the app's own "loading" and "signing in" screens use the identical markup, so nothing flashes between them.
- **No wasted bundle start.** An inline script in `index.html` notices "framed by a trusted SNSF, no session in this tab" and starts the sign-in immediately, instead of first downloading and booting the whole app to find that out. It never loops (two tries a minute, then the app takes over), skips operators (`?local=1`), deliberate sign-outs and tabs that already hold a session, and uses the same secret and `/sso/start` as the app. A refresh of a signed-in tab starts no sign-in at all.
- Covered by `src/access/boot-inline.test.ts` (six cases in a stub browser, including that the hash the server derives its verifier from matches).

What remains: the bundle itself is large (`maplibre` about 3.8 MB and `cesium` about 1.5 MB compressed), cached after the first load; and the hop through SNSF's single-page app. The next real gain would be SNSF handing GeoInt the one-time code by `postMessage` from the already-signed-in page (no navigation at all), which needs a change in SNSF's `SatelliteImagery.jsx` on every SNSF.

### 12.2 GeoInt
- Rebuild/restart: `docker compose up -d --build` in `<prod-repo>`. Tag the current images first for rollback: `docker tag geoint-backend:fortress geoint-backend:fortress-previous` (same for frontend).
- Roll back: retag `…:fortress-previous` to `…:fortress`, then `docker compose up -d --no-build`.
- Backups: taken nightly by the backend itself (section 12.1b); nothing to schedule.

### 12.3 SNSF
- `cd /data/keerthana/Kavin/Fotress_SNSF-Dev && docker compose -f docker-compose-kavin.yml up -d --build`
- **The backend needs `COPY env_aliases.py .` in `backend/Dockerfile`** (one added line, not committed). The repo's commit `07f8210` (15-10-2026, "Env: set each value once; env_aliases fills the legacy key names") made `unified_api.py` import `env_aliases`, but the Dockerfile never copied it, so any image built after that commit crashed on start with `ModuleNotFoundError: No module named 'env_aliases'`. Older images worked because they were built before the import existed. If your sync overwrites the Dockerfile and the line disappears, both compose files break again.
- `docker-compose.yml` (fixed ports and names) collides with the `topicmodel-*` stack; use `docker-compose-kavin.yml`. That file is untracked: back it up or commit it.
- After changing `VITE_SATELLITE_IMAGERY_URL`, rebuild the frontend (`up -d --build frontend`); the address is baked in at build time.

### 12.4 Add or remove an SNSF
1. GeoInt `.env`: add or remove its browser address in `GEOINT_SSO_SNSF_URLS`, then `docker compose up -d`. (8350 was removed this way.)
2. That SNSF's `.env`: `VITE_SATELLITE_IMAGERY_URL=http://<server-ip>:8096/`, then rebuild its frontend. For an SNSF on another server, its operator does this.
3. Open ports: browser to both, GeoInt's server to that SNSF, that SNSF's server to the databases it uses.
4. Verify: `curl -si 'http://<server-ip>:8096/fortress/access/sso/start?snsf=<its address>'` returns `302` to its `/sso/authorize`. A `403 snsf_not_trusted` means the declaration is missing or wrong. From the GeoInt container, `POST <its address>/api/auth/sso/sessions/check` should answer 200.
5. Open Satellite Imagery in that SNSF: GeoInt signs in with no login screen.

---

## 13. What must line up, and the limits

| What | Must equal | If not |
|---|---|---|
| GeoInt address given to SNSF (`VITE_SATELLITE_IMAGERY_URL`) | The address the browser uses for GeoInt, e.g. `http://<server-ip>:8096` | SNSF refuses to issue the code; the page shows "not accepted". `localhost`, a hostname or another port is a mismatch |
| The SNSF origin in the browser | An entry in `GEOINT_SSO_SNSF_URLS` | GeoInt refuses (`snsf_not_trusted`) |
| Same list | Also feeds `GEOINT_EMBED_ORIGINS` | A missing SNSF means "refused to connect" in the frame |
| Return address | GeoInt's host as the browser used it, from start to callback | Opening GeoInt by another name or IP breaks the code check |
| Rebuilds | The frontend must be rebuilt after changing the address | The frame points at the old port |

**Reachability, three separate paths:** the browser must reach both apps; GeoInt's server must reach each SNSF's address (redeem and check); each SNSF server must reach the databases it uses.

| Situation | Behaviour |
|---|---|
| Same site (same IP, any ports) | Cookies work normally |
| Different site over http | Cookie-less mode (section 5) |
| Different site over https | Works with proper cookies once `GEOINT_COOKIE_CROSS_SITE=true` and TLS are set up (not done) |
| GeoInt opened directly | "Used inside SNSF" page with the service health, no link to SNSF; `?local=1` for operators |
| Browser | Needs `sessionStorage` and, to find the framing SNSF, `ancestorOrigins` (Chrome, Edge) or a usable referrer. A private window with storage blocked will not sign in |
| Hard refresh | Re-downloads about 13 MB (the map alone is about 4 MB compressed); slow across subnets |
| SNSF with more than one worker | A code issued by one worker cannot be redeemed by another (codes are in memory). One worker works |
| SNSF down | New sign-ins fail; existing sessions are kept |
| Plain http | Codes and tokens travel unencrypted |

---

## 14. Security properties that hold

- GeoInt never handles an SNSF password in production. Identity comes from SNSF's own server.
- PKCE: the verifier never reaches SNSF until redemption (cookie, or derived from a secret the page keeps), so an intercepted code is useless.
- Only SNSFs on the trusted list can sign people in; origins are matched exactly; the chosen SNSF is part of the signed attempt and cannot be swapped.
- A code works once, for 60 s, with the same `redirect_uri`. SNSF re-reads the account at redemption and re-checks the sign-in is still open.
- Access is GeoInt's decision. Matching is by SNSF account id, never e-mail.
- Every success and refusal is audited; sign-ins are rate-limited; GeoInt only trusts the framing page as a **hint** (`sso_as`), never as proof.
- Why GeoInt never accepts "SNSF says the user is X" from the page: any page that frames GeoInt could claim to be anyone. The one-time code, confirmed by server-to-server call, is the proof.
- Why it never trusts any framing site automatically: an attacker's page would return any identity and take over any account. The trusted list stays explicit.

---

## 15. What is done, and what needs improving

### Done
- [x] Authorization-code + PKCE sign-in between SNSF and SICD
- [x] Trusted list of several SNSFs, with per-SNSF session tracking and a frame allow-list derived from it
- [x] Auto sign-in in the Satellite Imagery frame; theme sync
- [x] SNSF sign-out ends the SICD session (about 30 s); an SNSF outage signs nobody out
- [x] People stored in Sakthi `satellite_users` (restricted role) with periodic reconcile; approval, role policy, status
- [x] Cookie-less sign-in for cross-site http frames (verified in a browser against `<server-ip>:8301`), including the map's requests
- [x] Fixed, non-overlapping Docker subnets and an isolated compose project
- [x] Link address built from `GEOINT_HOST` and the port instead of a second hardcoded copy
- [x] One command (`docker compose up -d --build`): Sakthi setup, pre-flight gate, application, end-to-end SNSF test; no host scripts. SNSF Dockerfile fix; 8350 removed from the trusted list
- [x] Optional nightly online backup by the backend (off here): verified, about 0.15 GB, 7 daily + 4 weekly; restore is manual
- [x] Tests: full backend suite 490 passed, 21 skipped; web type check clean; 46 web tests

### Needs improving (priority order)
1. **HTTPS for GeoInt and every SNSF**, then `GEOINT_COOKIE_CROSS_SITE=true`. This removes the plain-http exposure and the `sessionStorage` token.
2. **Independent security review** of `access/sso.py`, `routes.py`, `middleware.py` and SNSF's `routers/sso.py`, plus a **real-browser end-to-end test** (Playwright): same-site, cross-site, refresh, sign-out within about 30 s, revoked account, expired attempt, wrong secret.
3. **Set the shared client secret** (`GEOINT_SSO_CLIENT_SECRET` and `SNSF_SSO_GEOINT_SECRET`, 32+ characters; SNSF's compose needs a line to pass it) so GeoInt's backend authenticates when it redeems.
4. **Decide the default approval policy.** The hourly sync brings every SNSF account into SICD, and `GEOINT_SSO_AUTO_APPROVE_ROLE=watchstander` approves each with the User role without an administrator. User can add places anywhere but cannot start scans, so this setting extends place-creation access to every auto-approved SNSF user. Set it empty to require an administrator's approval, or use the role map for named exceptions.
5. **Rotate every credential pasted in chat**, the GitHub token printed in a build log (and probably stored in an image layer; use a build secret instead), and the saved SMB-password permission rule.
6. **Make the GeoInt address a run-time setting for SNSF** (not baked in at build time) and generate one trusted-list file for both sides.
7. **Move SNSF's one-time codes to a shared store** (Redis or a table with expiry) so SNSF can run several workers and survive restarts.
8. **Push-based sign-out** (back-channel logout) instead of 30-second polling; signing out of SICD does not sign out SNSF.
9. **Stop background polling after a sign-out** everywhere (done for the alert badge; other pollers remain) and add a quiet retry for status calls; occasional 30 s backend stalls under CPU load time out quick calls.
10. **Decide the old 1.2 GB database** (merge or retire, after a backup). Prune old backups; the data disk is about 90% full.
11. **Fix Docker's `default-address-pools`**, so no stack can ever take `192.168.192.0/20`.
12. **Log SSO outcomes** with reason codes where operators can read them, and show specific messages ("SNSF unreachable", "not approved", "expired attempt").
13. Direct loads in cookie-less mode (`<img>`, downloads); SNSF role is ignored by SICD (stored as a hint); tight coupling to Sakthi tables.
14. **Longer term:** OpenID Connect (signed ID tokens, discovery, back-channel logout, refresh); an admin screen for SNSF people (approve, deny, roles, regions, sign out a person).
15. **Commit and push** in small reviewed steps once the owner approves. Everything described here after commit `07c25ab` is uncommitted: SSO changes, assistant changes, compose and port changes, the pre-flight script, and the SNSF Dockerfile line.

---

## 16. Troubleshooting runbook

| Symptom | Cause and fix |
|---|---|
| Frame shows "Could not sign you in" | Click Try again. Check the reason in the audit log (`auth.sso.login`, `details.reason`: `approval_pending`, `approval_denied`, `status_*`, `state_mismatch`, `snsf_not_trusted`, `bad_code`, `inactive`) or `docker logs geoint-fortress-backend` for `SNSF sign-in callback refused: <code>` |
| Satellite Imagery blank, frame refused | The SNSF origin is missing from `GEOINT_SSO_SNSF_URLS`, or `VITE_SATELLITE_IMAGERY_URL` is stale: fix and rebuild the SNSF frontend |
| `403 snsf_not_trusted` on `/sso/start` | That origin is not in the trusted list |
| SNSF backend restart-loops with `No module named 'env_aliases'` | The Dockerfile line `COPY env_aliases.py .` is missing (section 12.3) |
| aryabhata cannot reach this host's databases | `ip route get <server-ip>` must say `dev eno2`; otherwise a Docker network overlaps (section 11) |
| `docker compose up` says "address already in use" | Another stack holds the port; use `docker-compose-kavin.yml` and its `.env` ports |
| "Pool overlaps with other one" | `GEOINT_SUBNET` clashes on this server; choose another range |
| Occasional "Failed to fetch" | Backend stalls (CPU load); retry |
| After restoring a database, local logins fail | The `ACCESS_PEPPER` differs from the one used when it was written |

---

## 16b. Scans: cancel, resume, missing imagery, who may switch them on

* **Cancel and resume.** Every scan (manual, automatic, and a border or region run) shows **Cancel scan** while it is queued or running. The places being scanned at that moment finish; the others are left, and nothing that finished is lost or redone. A cancelled scan shows **Resume scan** (Monitoring, Data and the Border and region scans pages): only the places that were not scanned are queued again. A cancelled day is never restarted by the scheduler on its own. The picture check has **Stop the check**; run it again to continue (it only looks for what is still missing).
* **Imagery that is not there yet.** If a place has no imagery (or no imagery for the day before) the scan keeps it waiting and tries again about every 45 seconds until the local end of that day (the scan time zone), for manual runs as well as the automatic one. Places that already finished are not scanned again.
* **End of the day.** When the day has ended, the places that still had no imagery are reported once: a notice in the alert bell ("Imagery not available for N regions on <date>", with the list) and one e-mail to the alert recipients. Nothing is sent if every place had imagery.
* **Who may switch a scan to automatic.** Only an Admin or Super admin (permission *Change scan settings*), and only after typing their own password again: the daily scan, the daily picture check and a border or region operation's automatic scan. An SNSF person types their SNSF password; SICD has SNSF check it and stores nothing. Starting a standard scan by hand needs the *Run scans* permission (`geoint.scan.run`: Admin, Super admin, or a custom role granted it); border and region runs are Admin and Super admin only.
* **Daily, weekly or monthly.** *Scan settings → Automatic scanning* has a **Scan frequency** choice: **Daily**, **Weekly** (choose one or more weekdays) or **Monthly** (choose day 1–31, or **Last day**), at the one time of day set there. If the chosen date does not exist in a month, the scan runs on that month’s last day; for example, day 31 runs on 30 April and 28 February (29 in leap years). A **Repeats** summary shows the selection. Save changes before turning automatic scanning on. Every border or region operation has its own choice (the clock button on its row): its interval decides when its batch joins the automatic scan. A day on which only an operation is due scans only that operation's targets; a day that is on nobody's list starts nothing. The imagery rules (retry until the end of the day, missing-imagery report) are the same for every day that scans.
* **Places from Excel.** *Places & regions → Places → Excel* downloads the list as a real `.xlsx` (with who added each place and when); *Add from Excel* takes a sheet with `location_name, latitude, longitude, radius_m` (a template with a how-to page can be downloaded), shows a preview (new, update, problem) and only then saves. New names are added, names that exist are updated, repeated or already-used names are left out and listed. Who added each place is kept (`monitoring_locations.created_by`) and written to the activity log; the person who added places can see them at once even if their role only shows granted places.
* **Testing:** the checks for all of this use temporary databases (`tests/unit/test_scan_control.py`, `test_schedule.py`, `test_location_import.py`); none of them starts a real scan.

## 17. Related changes made in the same work

- **Assistant (chatbot) time handling:** relative periods are read deterministically (`last three years`, `past 2 weeks`, `since 2022`, `this year`, `year to date`, `last quarter`, ...) in `modules/assistant/temporal.py`; calendar-month arithmetic (not 30-day blocks); a note when the history is shorter than asked; "did you mean" for misspelt names, restricted to regions the caller may see (a leak caught by the scope test and fixed); SQL guidance for periods spanning years. Tests in `tests/unit/test_assistant_years.py`.
- **Alert badge** stops polling after a sign-out (401).

---

## 18. Glossary

- **SNSF:** the main web app and identity provider.
- **SICD / GeoInt / Fortress:** the satellite change-monitoring product, its engine, and the customer module.
- **Sakthi:** the shared PostgreSQL database (`shaktidb_news`) holding SNSF's accounts and `satellite_users`.
- **SSO:** single sign-on: sign in once, in SNSF.
- **PKCE:** proof that the party redeeming a one-time code is the one that started the sign-in.
- **Verifier / challenge:** the secret GeoInt keeps, and its hash sent to SNSF.
- **Trusted list:** the SNSF origins GeoInt accepts sign-ins from.
- **Origin:** scheme + host + port.
- **Pepper:** a secret mixed into hashing and signing, stored outside the database.
- **Cookie-less mode:** the header-token variant for cross-site http frames.
- **Frame:** the iframe in SNSF that shows GeoInt.
- **Subnet:** the block of private addresses a Docker network uses.
