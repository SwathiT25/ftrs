# Fake News & Propaganda engine (Evidence Desk) in V.2

`upstream/` is **github.com/EuphoricDas/fnpEngine at commit `fe81ff2`, copied unchanged** (private repo, owner Euphoric Das).
It is the API the Fortress frontend calls as `/api/factcheck/*` (`src/pages/FakeNewsPropaganda`). Do not edit `upstream/`:
take a new copy of the upstream repo instead, and note the commit here.

## How it is split in V.2

| Part | What it does | Where it runs in V.2 |
|---|---|---|
| fact-check scraper | fetches the fact-check sites (internet) | **crawler zone**: the `factcheck` lane (`fc-shadow-factcheck`) writes `landing_factcheck.public.fact_checks` |
| `upstream/backend` (Node, :8767) | search, judging, chat-check, review labels | **app zone**: `evidence-desk` in `collectors/deploy/server/factcheck.yml` |
| `upstream/semantic` (Python, :8768) | vector store; calls the shared models, runs none | **app zone**: `evidence-desk-semantic`, same file |
| `upstream/models-service` | re-ranker (T2 `.23:8772`), propaganda encoder (tower-05 `.241:8771`) | **not run by us**: shared services, reached through `links` |
| review labels | `human_labels.review_items` / `review_events` (append-only) | `landing_factcheck` (our DB), **never production** |

Both containers are on `app-internal` only (no route out). Database, models and sign-in go through the same exits as the
backend: `links:5432` (landing DB), `links:11450` (bge-m3), `links:8772`, `links:8771`, `links:30004` (Gemma), `backend:8300`.

## What it reads (account `app_factcheck`, created by `make_factcheck_role.sh`)

| Database | Tables | Right |
|---|---|---|
| `landing_factcheck` | `public.fact_checks` | SELECT |
| `landing_factcheck` | schema `human_labels` (its own) | owner: creates its two tables, inserts labels |
| `landing_news` | `raw.scraped_articles_trusted` | SELECT |
| `landing_social` | the 22 social tables in `upstream/backend/src/sources.js` (`SOCIAL`) | SELECT |

`pg_hba` admits it only from the app network `172.25.0.0/16` (links, and the DB gateway for a second server).
Its settings file `collectors/deploy/secrets-landing/factcheck.env` (mode 600, gitignored) holds only these landing-DB
values. **Never put the production `FNP_*` values from the team's `backend.env` here.**

## Run

```bash
# root .env: add the model forwards to LINKS (keep the existing entries)
#   LINKS="... 8772=192.168.200.23:8772 8771=10.10.180.241:8771 30004=10.10.180.241:30004"
bash deploy/stack.sh up app                 # links picks up the new forwards
bash deploy/stack.sh up factcheck           # role + settings (crawler host), then both containers
# root .env: APP_FACTCHECK_UPSTREAM=http://evidence-desk:8767   (it is http://127.0.0.1:9 = off until then)
bash deploy/stack.sh up app                 # frontend now sends /api/factcheck/* to our engine
bash deploy/stack.sh verify                 # includes: the engine has no internet
```

On a second server in remote-DB mode (GPU server): copy `factcheck.env` there privately (its host is `links`, which
forwards 5432 to the gateway), then the same `up factcheck`. The role script is skipped there.

## Status on Chaisvr (07/12/2026)
Running: `fc-factcheck-evidence-desk-1` + `fc-factcheck-evidence-desk-semantic-1` (memory limits 2 GB / 3 GB; ~250 MB / ~130 MB used),
`FACTCHECK_LABELS_PG=1` (Chaisvr is the one label writer), `APP_FACTCHECK_UPSTREAM=http://evidence-desk:8767`, LINKS + 8772/8771/30004.
First sync: 649 fact-checks, 17,487 trusted articles, 38,391 social posts in the last 7 days. `python3 apps/factcheck/smoke.py <user>`
(signed in, through :8301): all 9 page endpoints 200.
- For about a minute after a start the engine answers 503 while it loads; nginx logs that as "auth request unexpected status: 503".
- The "insights / entities" panel has no data: it reads `et_entity` from the social DB, which our landing_social does not have.
- Pazil's production Evidence Desk (`evidence-desk`, `evidence-desk-semantic` from `~/NTRO/EvidenceDeskUI`) runs on the same host on its
  own network; ours are `fc-factcheck-*`, different names, network and volume. Do not touch his.

## Rules

- **One writer of labels.** `FACTCHECK_LABELS_PG` (root `.env`) defaults to `0`. Set it to `1` on exactly ONE server.
- **First start is empty.** The engine copies the landing tables into its own SQLite and embeds every document once
  through the shared bge-m3 (64 at a time). Our landing DBs are small (07/12: 611 fact-checks, 15,753 trusted articles),
  so that is minutes, not the hours the README of the production instance describes.
- **Production instances are not ours.** The team's Evidence Desk on T2 (`.23:8767`) and the `evidencedeskui` stack in
  `~/NTRO` on Chaisvr read production and write its labels. V.2 does not touch, stop or reuse them.
