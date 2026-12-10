# Deploying the separation on two servers

**v1.0 (crawler stack + the real app, sharing one database): see [`V1_TWO_STACKS.md`](V1_TWO_STACKS.md).** This page is
the crawler host for both versions, plus the v2 app host (app DB copy + app-side workers).

Two hosts, two zones, one connection between them. Everything is the same code and the same containers as the laptop
demo; only the two overlays in this folder change (`crawler.yml`, `app.yml`, and `appside/deploy/appside.server.yml`).
Paths below are relative to the root of `IITMPravartak-Chai/Fotress_SNSF`, branch `dev-crawler`
(`collectors/` = this repo, `infra/` = gateway + monitoring, `appside/` = app-side workers).

```
 CRAWLER HOST (internet)                                   APP HOST (no internet)
 egress gateway  <- lanes: news, adsb, social, imagery     app-pg (app DB copy) <- pulls landing (logical replication)
                           |                               app-side workers (import, index, translate, embed, rules,
                       landing-pg :5432  <---------------   imagery forwarder) + OpenSearch
                       (only the app host may connect)      (app host -> crawler host :5432 is the ONLY rule)
```

## What you receive

1. Repo: `IITMPravartak-Chai/Fotress_SNSF`, branch `dev-crawler`.
2. Two bundles, sent privately (not in git): `fortress-crawler-zone-bundle.zip` and `fortress-app-zone-bundle.zip`.
   Each holds `deploy/secrets-landing/` (passwords for the NEW databases only, generated for this build; no production
   credential; the other zone's files are empty placeholders) and `deploy/shadow-schema/` (the table structure, no
   data). The crawler bundle also has the social ingest mappings + Mastodon config (`lanes/social/server-files/`) and
   `deploy/seed_mastodon_targets.sql`. **Unzip each into `collectors/` on its host.**

## Crawler host

```bash
cd collectors
# images (context = collectors/): base images first, then the lanes; news/social are ~6 GB each
docker build -f images/base-http.Dockerfile    -t fortress/collector-base-http:dev .
docker build -f images/base-browser.Dockerfile -t fortress/collector-base-browser:dev .
docker build -f lanes/news/Dockerfile   -t fortress/collector-news:dev .
docker build -f lanes/adsb/Dockerfile   -t fortress/collector-adsb:dev .
docker build -f lanes/social/Dockerfile -t fortress/collector-social:dev .
docker build -t fortress/collector-imagery:dev lanes/imagery/upstream/sicd-ingestion/services/ingestion_service
docker build -t fortress/imagery-relay:dev lanes/imagery/landing_relay

cd deploy/compose
export FC_SECRETS_PATH=../secrets-landing WRITE_MODE=landing LANDING_BIND=<this host's IP facing the app host> APP_HOST_CIDR=<app host IP>/32
F="-p fc-shadow -f docker-compose.yml -f shadow.yml -f landing.yml -f social-public.yml -f ../server/crawler.yml"
docker compose $F up -d landing-pg shadow-mail             # first: creates the crawler network + landing DBs
(cd ../../../infra/egress && docker compose -p fortress-egress up -d)   # the gateway joins the crawler network
docker compose $F --profile big --profile live-only up -d --no-build news adsb imagery imagery-relay social
```
Social runs public platforms only (Mastodon) until the logins are copied at cutover. Its hashtags live in the database;
seed them once (from `collectors/`), then restart social:
`docker exec -i fc-shadow-landing-pg-1 psql -U landing -d landing_social < deploy/seed_mastodon_targets.sql && docker restart fc-shadow-social-1`

## App host

```bash
cd appside && docker build -t fortress/appside:dev .        # (no internet here? build elsewhere: docker save | docker load)
cd ../collectors/deploy/compose
export FC_SECRETS_PATH=../secrets-landing LANDING_HOST_IP=<crawler host IP>
F="-p fc-shadow -f docker-compose.yml -f shadow.yml -f landing.yml -f ../server/app.yml"
docker compose $F up -d app-pg                                         # app DB copy (structure from shadow-schema)
FC_SECRETS_DIR=$PWD/../secrets-landing bash ../../../appside/deploy/setup_app_db.sh   # worker accounts + grants
docker compose $F --profile link run --rm --no-deps landing-link       # subscriptions: the pull starts
cd ../../../appside && FC_SECRETS_DIR=$PWD/../collectors/deploy/secrets-landing docker compose -p fc-appside -f deploy/appside.server.yml up -d
```
`embed`, `imagery-web` and `translate` in `appside.server.yml` are test stand-ins; for production point the workers'
env at the real BGE-M3 server, the app's imagery service and the IndicTrans service.

## Check it works

```bash
# app host: the pull is running and rows arrive
docker exec fc-shadow-app-pg-1 psql -U app -d app_news -Atc "select subname, pid is not null as running, now()-last_msg_receipt_time as lag from pg_stat_subscription where relid is null"
docker exec fc-shadow-app-pg-1 psql -U app -d app_flight -Atc "select count(*), max(_collected_at) from flight_tracking_adsb.tactical_flight_history"
# crawler host: the same count in landing (equal within seconds)
docker exec fc-shadow-landing-pg-1 psql -U landing -d landing_flight -Atc "select count(*), max(_collected_at) from flight_tracking_adsb.tactical_flight_history"
# app host: workers
docker compose -p fc-appside -f deploy/appside.server.yml logs --tail 5 importer indexer social-translate
```
On one host (the laptop) `bash collectors/deploy/demo/demo.sh status | isolation | verify` does all of this at once.

**If the app host's login is refused** (`no pg_hba.conf entry for host "X"`): Docker Desktop (Windows/Mac) forwards
ports through a proxy, so the database sees Docker's own address X, not the app host's. Set `APP_HOST_CIDR=X/32`, then
add the line once and reload (the init only runs on an empty volume):
`docker exec fc-shadow-landing-pg-1 sh -c 'sed -i "/0.0.0.0\/0 reject/i host  landing_news,landing_social,landing_flight,landing_imagery app_puller,app_controller,app_service X/32 scram-sha-256" $PGDATA/pg_hba.conf' && docker exec fc-shadow-landing-pg-1 psql -U landing -d postgres -c "select pg_reload_conf()"`.
Restrict port 5432 to the app host in the host firewall either way.

## Firewall (the separation is only real with these)

| From | To | Allow |
|---|---|---|
| app host | crawler host :5432 | yes, the only rule between the zones |
| crawler host | app host | nothing |
| app host | internet | nothing |
| lane containers | internet | only via the gateway (the compose networks already enforce it on the host) |

## Something to show (visual)

- **Grafana** (`infra/monitoring/`): lanes up/down, rows per minute per table, replication lag in seconds, gateway
  refusals with reasons, alert rules. On two hosts: run it in the app zone (or a management host); Prometheus pulls the
  lanes' `/metrics` (`MGMT_BIND` ports) and the two databases through `sql_exporter`; targets go in `targets/*.yml`
  (see `targets.example/`).
- **The pages:** `docs/build-status.html`, `docs/db-future.html`, `docs/DEMO_RUNBOOK.html` served by any static server
  (e.g. an nginx container) on the app host.
- **A container view** of both hosts (e.g. Portainer, read-only) to show two separate stacks.
