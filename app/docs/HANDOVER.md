# Handover: the crawler entity and the app side as two separate deployables

For whoever takes over deployment, scaling and containerising (02/12/2026). Everything below runs today on one laptop
(Docker Desktop, 4 GB). Branch: `v2/db-separation`. The database plan is in `docs/db-future.html`; the build status in
`docs/build-status.html`; the demo in `docs/DEMO_RUNBOOK.html`.

## The two units and the one contract between them

| | **A. Crawler entity** (internet-facing zone) | **B. App side** (air-gapped zone) |
|---|---|---|
| Code | `collectors/` (kit, lanes, compose), `infra/egress/` | `appside/` (workers), the Fortress app (separate repo; fixes in `app-patches/`) |
| Containers | egress gateway (squid, unbound, dante); one per lane: `news`, `social`, `adsb`, `imagery`, sidecars `botasaurus`, `cloakbrowser`; `imagery-relay`; `landing-pg` | `app-pg` (app DB copy); `app-os` (OpenSearch); `fortress/appside` workers; the app backend (`unified_api`) + frontend |
| Database | `landing-pg`: `landing_news`, `landing_social`, `landing_flight`, `landing_imagery`, schema `control` | `app-pg`: `app_news`, `app_social`, `app_flight`, `app_imagery` (+ `clean`, `appside` schemas) |
| Internet | only through the gateway | none |
| Secrets | provider tokens, lane DB roles | app DB, OpenSearch, LLM, SMTP/SMS |

**The contract (the only connection between A and B):** B connects to `landing-pg:5432` over the transfer network, as
(1) a logical-replication subscription per DB (publication `landing_pub`, crawl tables only, enrichment columns left out),
and (2) `app_controller`, which writes `control.targets/requests/reference`. A never opens a connection to B.
Schema changes are migrations applied to landing first, then the app copy (DDL is not replicated).

## How to deploy it on two servers

**For tomorrow's demo: v1.0, the crawler stack and the real app as two stacks sharing one database we create:
[`collectors/deploy/server/V1_TWO_STACKS.md`](../collectors/deploy/server/V1_TWO_STACKS.md).** For an AI-assisted deployment: [`docs/DEPLOY_WITH_CLAUDE.md`](DEPLOY_WITH_CLAUDE.md). The v2 setup below (app DB
copy + app-side workers) is the next step.

**Step by step: [`collectors/deploy/server/README.md`](../collectors/deploy/server/README.md).** Same containers as the
laptop demo; the overlays `collectors/deploy/server/crawler.yml`, `app.yml` and `appside/deploy/appside.server.yml` are
the only differences. You also receive two private bundles (secrets for the new databases + the table structure), one per
host; unzip each into `collectors/`. Nothing in them is a production credential.

Proof that it keeps what the team built (run on the laptop on 02/12, re-runnable):
- `bash collectors/tools/verify_preserved.sh`: every crawler's code is byte-identical to the team's frozen commit, plus
  only our listed fixes (6/6 lanes).
- `bash collectors/deploy/demo/demo.sh verify`: every published table and column exists on the app copy, row counts are
  identical on both sides, each crawler wrote in the last 6 h, landing has every crawl table of the production structure
  (11/11 PASS).

## What scales how

| Component | Scale out? | Why / how |
|---|---|---|
| Lane containers | **No: one per lane.** Scale up (CPU/RAM limits) | GDELT and SATP keep lock + checkpoint state; social logins allow one session; two copies would double-fetch |
| Egress gateway | Up (squid workers, unbound threads are already tuned, G-71) | one per crawler host; a second host needs its own allow-lists |
| `landing-pg` | No | a 14-day buffer; small VM, local SSD, `wal_level=logical` |
| App-side workers | One replica **per worker per table** | each keeps a watermark (`appside.watermarks`); run them as scheduled jobs (cron / CronJob), not services |
| `app-pg` / app DBs | Up; read replicas for the app if needed | subscriptions run on the primary |
| App backend | Out, behind the load balancer | stateless except the unified chat (one worker; process-local progress registry) |
| OpenSearch | Per the data team (kNN memory) | |

## Not done yet (for the next owner)

- **The app is not yet pointed at the app copy.** The demo stops at the app DB + workers; the Fortress app still runs
  against production. Next: run the app backend with its DB settings pointing at `app-pg` (one env change per DB).
- **Workers are scheduled as simple loops** (`appside.server.yml`, restart unless stopped; FAISS index on the
  `appside-state` volume). For Kubernetes, turn each loop into a CronJob with the same command.
- **No registry:** images are built locally (`fortress/*:dev`). Harbor or similar, tags per commit, Trivy in CI (the CI
  workflow already scans).
- **Three stand-ins are test-only** (`embed`, `imagery-web`, `translate` in `appside.server.yml`); production points the
  workers at the BGE-M3 server, the app's imagery service and the IndicTrans service.
- **Production hardening:** health checks for the workers, log shipping, backups of app-pg (pgBackRest), Kubernetes
  manifests if wanted (one Deployment per lane, replicas 1; CronJobs for workers; StatefulSets for the two databases).
- Owners' items: CloakBrowser licence (G-74), ADS-B alert switch, social logins at cutover (G-66), landing server, password
  rotation (G-69). See the status page.
