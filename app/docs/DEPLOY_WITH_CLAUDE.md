# Brief for Claude: deploy Fortress v1.0 (two stacks) on two servers

You are helping Swathy deploy the Fortress crawler separation, version 1.0, for a demo to the lead today (03/12/2026).
Read this whole file first, then `compose.yaml` (repo root) and `collectors/deploy/server/V1_TWO_STACKS.md` (its "Quick path").
Work step by step, run the checks after each step, and stop and ask Swathy when something does not match.

## The goal

Two hosts, two separate stacks, one shared database **that we create** (never production):

| Host | Runs | Internet |
|---|---|---|
| **Crawler host** | egress gateway (`infra/egress`), crawler containers (news: GDELT + SATP, ADS-B, social: Mastodon only, imagery), `landing-pg` (the shared database: `landing_news`, `landing_social`, `landing_flight`) | yes, but crawlers only through the gateway |
| **App host** | the real Fortress app (backend + frontend), built from the team's app repo at `60e8a84` + `app-patches/files/` | not needed |

The only connection between the hosts: app host → crawler host, TCP 5432.

**Done when:** (0) `check_app_isolation.sh` on the app host prints only PASS lines (the lead's question: the app has no
internet and reaches only its database); (1) on the crawler host the ADS-B history count in `landing_flight` grows between two runs; (2) the app's
login page loads on the app host (port 8301) and the new admin can sign in; (3) the app's ADS-B page shows live flights.
The S2 home map stays empty (its tables come from another pipeline); that is expected.

## Rules (do not break these)

1. **Never point anything at the production databases.** Do not copy database settings from the live app's `.env` or
   from any server. The app's database settings come only from `collectors/deploy/server/app-v1.env.example` +
   `app-service.env`. Hosts like `10.10.180.241` (ports 13355/13366/13388) are production: if you see them in a DB
   setting, stop.
2. Read-only services may be the live ones: the LLM, the embedder, the reranker and OpenSearch (search only). Ask
   Swathy for those values; do not search servers for them.
3. Do not commit or print secrets. The bundle (`fortress-crawler-zone-bundle.zip`) and `app-service.env` contain
   passwords; keep them on the hosts only. Never `git add` anything under `deploy/secrets-landing/`.
4. Do not change the crawlers' code (`collectors/lanes/*/upstream/`): it is the teams' frozen code, verified byte for byte.
5. Do not send mail or SMS from this setup (the env template keeps the schedulers and SMTP off).
6. Never give the app backend another network or a direct route out: everything it needs goes through `links`.

## Inputs Swathy gives you

- Repo: `IITMPravartak-Chai/Fotress_SNSF`, branch **`dev-crawler`**: the app at the root (`60e8a84` + 3 ADS-B fixes) and this stack. One checkout per host.
- `fortress-crawler-zone-bundle.zip` (private) → unzip into `collectors/` on the crawler host.
- A GitHub token that can read `VCoder4646/yukta` (the app's backend build clones it).
- The IPs of both hosts, and the live LLM / embedder / reranker / OpenSearch settings.

## Steps (from the repository root; `cp .env.example .env` on each host, fill the lines marked CHANGE)

**Crawler host**
1. Unzip the crawler bundle into `collectors/`. Build the two base images, then `docker compose --profile crawler build`
   (news and social are ~6 GB each: 30-60 min).
2. `docker compose --profile crawler up -d landing-pg shadow-mail` first (crawler network + shared database), then the
   gateway `(cd infra/egress && docker compose -p fortress-egress up -d)`, then `docker compose --profile crawler up -d`.
3. `bash collectors/deploy/server/v1_shared_db.sh` (creates `app_service`, writes `collectors/deploy/secrets-landing/app-service.env`),
   then seed Mastodon: `docker exec -i fc-shadow-landing-pg-1 psql -U landing -d landing_social < collectors/deploy/seed_mastodon_targets.sql && docker restart fc-shadow-social-1`.
4. Check: `docker exec fc-shadow-landing-pg-1 psql -U landing -d landing_flight -Atc "select count(*), max(_collected_at) from flight_tracking_adsb.tactical_flight_history"` twice, a minute apart: the count grows.
5. Copy `collectors/deploy/secrets-landing/app-service.env` to the app host privately.

**App host**
6. `backend/.env` from `collectors/deploy/server/app-v1.env.example`: the `app_service` password, a new admin + a random
   JWT secret, the live read-only model/search settings, every address as `links:<port>`; `LINKS` in `.env` maps each port.
7. `docker compose --profile app build` (needs `GITHUB_USER`/`GITHUB_TOKEN` in `.env`), then `docker compose --profile app up -d`,
   then once: `bash collectors/deploy/server/create_app_admin.sh` (creates the admin from `AUTH_BOOTSTRAP_ADMIN_USERNAME` / `AUTH_BOOTSTRAP_ADMIN_PASSWORD` in `backend/.env`; then
   `docker restart fc-shadow-backend-1`).
8. Check: `bash collectors/deploy/server/check_app_isolation.sh` → all PASS; `bash collectors/deploy/server/internet_proof.sh` on each host → all PASS (it writes `internet-proof.html` to show the lead); `http://<app host>:8301/` loads; sign in; open ADS-B.

## Known problems and fixes

| Symptom | Cause | Fix |
|---|---|---|
| Backend log: `email is required to create an account`, login returns 503 | app bug: the start-up seed creates the first admin without an email | `create_app_admin.sh` (step 7) |
| Login returns 500 "unexpected error" (log: `server closed the connection unexpectedly`) | stale database connections after the relay or database was restarted | `docker restart fc-shadow-backend-1` |
| Backend log at start-up: `AUTH_BOOTSTRAP_ADMIN_PASSWORD is too weak` | the start-up seed refuses a password equal to the username | harmless: `create_app_admin.sh` creates the account |
| Backend restarts: `must be owner of table alert_settings` | `app_service` not in the crawl tables' owner groups | re-run `bash collectors/deploy/server/v1_shared_db.sh` on the crawler host (current version grants them), restart the backend |
| Login or pages return 500 after `links` was recreated | the backend's open DB connections went through the old relay | `docker restart fc-shadow-backend-1` |
| `no pg_hba.conf entry for host "X"` when the app connects | Docker Desktop hides the app host's address | add `X/32` (see "If the app host's login is refused" in `V1_TWO_STACKS.md`) |
| `network crawler declared as external, but could not be found` | gateway started before `landing-pg` | start `landing-pg` first (step 2) |
| Backend build fails cloning yukta | missing/invalid token | ask Swathy for a token with read access to `VCoder4646/yukta` |
| Social collects nothing | hashtags not seeded | step 3 seed, then restart `fc-shadow-social-1` |
| `vite build` / frontend errors about env | the frontend reads the repo's root `.env` at build time | use the team's root `.env` for `VITE_*` (no database values there) |
| Docker answers `500 Internal Server Error` (Docker Desktop) | VM out of memory | give Docker Desktop more memory, restart it, re-run the `up` commands |
| GDELT fetches fewer articles than live | Docker Desktop's network on Windows | known (G-71); a Linux host fixes it; not a demo blocker |

## Report back to Swathy

When done: the two hosts' container lists, the ADS-B count from step 4 twice, a screenshot of the app's ADS-B page, and
anything you had to change (with the reason). If you changed a file in this repo, list it; do not push without her OK.
