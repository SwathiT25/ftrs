# v1.0 on two servers: the crawler stack and the app stack, separate, sharing one database

What the lead sees: the crawlers run as their own stack on one host (behind the egress gateway, each crawler with its own
limited database login), and the Fortress app runs as its own stack on another host. Both use the same databases, as
today, except these databases are ones **we** create from the production structure, so nothing touches production.
(Pointing the crawler stack at the production databases is the cutover; it happens later, with approval.)

```
 CRAWLER HOST (internet)                                      APP HOST
 egress gateway <- crawlers: news, ADS-B, social, imagery     Fortress app: backend (unified_api) + frontend
                          | writes as collector_<lane>                 | reads/writes as app_service
                      landing-pg :5432  (landing_news, landing_social, landing_flight)  <-----------+
                      (only the app host may connect)
```

Repository: `IITMPravartak-Chai/Fotress_SNSF`, branch **`dev-crawler`**: the app (repo root, `60e8a84` + our 3 fixes) and
this stack (`collectors/`, `infra/`, `appside/`, `docs/`). You also need the **crawler-zone bundle** (unzip into `collectors/`).

## Quick path: everything from the repository root (branch `dev-crawler`)

The app now lives in this branch too (the repo root = the app at `60e8a84` + our 3 ADS-B fixes as commits), so one
checkout serves both hosts. On each host: `cp .env.example .env` and fill the lines marked CHANGE, then:

```bash
# CRAWLER HOST (unzip the private crawler bundle into collectors/ first)
docker build -f collectors/images/base-http.Dockerfile    -t fortress/collector-base-http:dev    collectors
docker build -f collectors/images/base-browser.Dockerfile -t fortress/collector-base-browser:dev collectors
docker compose --profile crawler build
docker compose --profile crawler up -d landing-pg shadow-mail
(cd infra/egress && docker compose -p fortress-egress up -d)
docker compose --profile crawler up -d
bash collectors/deploy/server/v1_shared_db.sh                      # writes collectors/deploy/secrets-landing/app-service.env
docker exec -i fc-shadow-landing-pg-1 psql -U landing -d landing_social < collectors/deploy/seed_mastodon_targets.sql && docker restart fc-shadow-social-1

# APP HOST (backend/.env from collectors/deploy/server/app-v1.env.example, with the app_service password)
docker compose --profile app build
docker compose --profile app up -d
bash collectors/deploy/server/create_app_admin.sh                   # creates the login <redacted> / <redacted> (app bug: the start-up seed cannot)
bash collectors/deploy/server/check_app_isolation.sh                # PASS lines: no internet, database reachable
bash collectors/deploy/server/internet_proof.sh                     # for the lead: who can reach the internet (table + internet-proof.html)
```
Tested on the laptop 03/12 13:30: isolation 6/6 PASS; login works; the ADS-B page's data call returned 961 flights =
the 961 live aircraft the crawler had written to the database.
The longer per-file steps below do the same thing and stay valid.

## 1. Crawler host

Follow "Crawler host" in `README.md` (images, `landing-pg` first, then the gateway, then the crawlers), with
`APP_HOST_CIDR=<app host IP>/32` exported as well. Then, once, from `collectors/`:

```bash
bash deploy/server/v1_shared_db.sh       # creates app_service on the 3 DBs; writes deploy/secrets-landing/app-service.env
docker exec -i fc-shadow-landing-pg-1 psql -U landing -d landing_social < deploy/seed_mastodon_targets.sql && docker restart fc-shadow-social-1
```
Send `deploy/secrets-landing/app-service.env` to the app host privately (it is the app's DB password).

## 2. App host (the real app, unchanged except our 3 ADS-B fixes)

```bash
git clone https://github.com/IITMPravartak-Chai/Fotress_SNSF.git fortress-app && cd fortress-app && git checkout 60e8a84
cp -r <dev-crawler checkout>/app-patches/files/. .           # our v1.0 fixes (see app-patches/README.md)
cp <dev-crawler checkout>/collectors/deploy/server/app-v1.env.example backend/.env   # then fill the <...> values
docker build --build-arg GITHUB_USER=<user> --build-arg GITHUB_TOKEN=<token with read access to yukta> -t fortress-app-backend:v1 backend
docker build -f Dockerfile.frontend -t fortress-app-frontend:v1 .   # uses the repo's root .env (VITE_*) at build time
# run it with NO internet: the backend sits on an internal network; `links` forwards only the listed targets
cd <this repo>/collectors
export APP_REPO=<path to the fortress-app checkout above>
export LINKS="5432=<crawler host IP>:5432 30004=<LLM host>:<port> 11450=<embedder host>:<port> 9200=<OpenSearch host>:9200"
docker compose -p fortress-app -f deploy/server/app-host.yml up -d
bash deploy/server/check_app_isolation.sh        # the lead's question, answered with PASS/FAIL lines
```
`LINKS` is `<local port>=<real host>:<real port>`, separated by spaces; give each service its own local port, and use
`links:<local port>` in `backend/.env` (the template already does for the database).
On first start the app creates its own tables in those databases (accounts, sessions, chat history, feedback,
validations) and the admin from `AUTH_BOOTSTRAP_ADMIN_*`. Check: `curl http://<app host>:8301/` loads the login page;
sign in with the new admin.

**What the lead asked: "the crawler writes to the DB, the app has no internet and reads only from the DB?"** Yes, by
construction on this setup: the crawlers write the database on the crawler host (step 1, the count grows); the app's
backend has no network route except `links`, which forwards only the database and the LAN model/search services
(`check_app_isolation.sh`: the internet, including the photo/FR24/registry sites the app's code knows, is unreachable;
the database is reachable). The app's three built-in internet features (aircraft registry download, aircraft photos,
FR24 lookups) therefore do nothing here; the registry download is also switched off (`ADSB_REGISTRY_SYNC_IN_API=false`).
In v2 they become crawler-side requests through the control channel (`aircraft_photo`, `fr24_lookup`).

## What works in this demo, and what does not

| Page | Works? | Why |
|---|---|---|
| Login, User Management, Feedback | yes | app tables are created on first start |
| ADS-B | yes | the crawler stack's ADS-B lane fills `landing_flight` live |
| Summarizer / chat (News, Social) | yes, if the LLM + OpenSearch settings are the live ones | they read the search index (read-only) |
| S2 map (home page) | empty / error | it reads derived tables (`tmc.*`) built by a pipeline that is not a crawler |
| Social Monitoring | not in this setup | it is an iframe of another deployment |

**If the app host's login is refused** (`no pg_hba.conf entry for host "X"`): Docker Desktop (Windows/Mac) forwards
ports through a proxy, so the database sees Docker's own address X, not the app host's. Set `APP_HOST_CIDR=X/32`, then
add the line once and reload (the init only runs on an empty volume):
`docker exec fc-shadow-landing-pg-1 sh -c 'sed -i "/0.0.0.0\/0 reject/i host  landing_news,landing_social,landing_flight,landing_imagery app_puller,app_controller,app_service X/32 scram-sha-256" $PGDATA/pg_hba.conf' && docker exec fc-shadow-landing-pg-1 psql -U landing -d postgres -c "select pg_reload_conf()"`.
Restrict port 5432 to the app host in the host firewall either way.

## Firewall

app host -> crawler host :5432: allow. Crawler host -> app host: nothing. The crawler containers reach the internet only
through the gateway.
