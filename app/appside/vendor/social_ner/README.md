# NER pipeline - entities for new social-media posts

Runs the `paniyoor/ModernBERT_NER_SocialMedia_v6` model on every new post **after it has been
translated**, and stores the result in the existing `entities` jsonb column of each platform table.

```json
{"entities": [{"entity": "cbse", "entity_type": "government_body", "score": 0.9575, "count": 2}]}
```

This is the same logic that produced the backfill (22+ platform tables), so live and backfilled rows
are consistent.

## How it fits

```
scraper -> translation step -> row in <platform>_posts  -->  [ NER worker ]  -->  entities column
                                (entities IS NULL)           polls, claims rows,
                                                             runs the model, writes back
```

* **No change to scrapers or the translation step.** The worker only reads rows with `entities IS NULL`
  and writes `entities`. Loosely coupled, restart-safe.
* Optional tight integration: call `Worker.process_batch(table_cfg)` (or `extract.postprocess`) from your own code.

## When is a row processed?

A row is picked up when **all** are true:

1. `entities IS NULL` (rows with no named entities get `{"entities": []}`, so they are not retried)
2. it has some text (original or translated)
3. it is **ready**: `language = 'en'`, **or** a translation exists, **or** it is older than
   `NER_TRANSLATION_GRACE_MINUTES` (default 60) - then the original text is used so a failed translation never blocks NER
4. a post labelled English that is mostly non-Latin text (< 90% Latin letters) also waits for its translation (re-checked every
   5 minutes, original text used once the grace period is over) - it never blocks other rows
5. `created_col >= NER_SINCE` (**forward-only**; the worker refuses to start without `NER_SINCE` unless `--all`)

## Text rules (identical to the backfill - see `ner_pipeline/extract.py`)

| Rule | Behaviour |
|---|---|
| Which text | English post (`language='en'` and >= 90% Latin letters) -> original text; otherwise -> translated text (falls back to original if the translation is empty) |
| Title + body tables | Title and body are joined with a newline (reddit, youtube_videos, snapchat, pinterest, ...) |
| Cleaning | URLs removed before the model; emoji, `#`/`@`, trailing punctuation and possessive `'s` stripped |
| Dropped | entities < 3 characters, mixed-script words, broken characters |
| Merging | repeats merged case-insensitively into one entity: lower-cased, `count`, highest score and its label |
| Labels | the model's raw labels (e.g. `geographic_location`, `military_branch_coalition`) |
| **No score cutoff** | low scores are kept - **filter on `score` when you read** (e.g. `>= 0.5`) |

Reading example:
```sql
SELECT e->>'entity', e->>'entity_type', (e->>'score')::float
FROM twitter_posts, jsonb_array_elements(entities->'entities') e
WHERE (e->>'score')::float >= 0.5;
```

## Quick start

```bash
pip install -r requirements.txt
cp .env.example .env           # fill PGHOST/PGPORT/PGDATABASE/PGUSER/PGPASSWORD, set NER_SINCE
set -a; . ./.env; set +a

python -m pytest -q                          # unit tests (no DB / model needed)
python -m ner_pipeline check-config          # list tables + columns
# no schema change needed: all 25 tables on shaktidb_social already have the `entities` jsonb column (verified 2026-11-24)
python -m ner_pipeline status                # read-only: pending rows per table (normal backlog)
python -m ner_pipeline audit                 # read-only: rows that SHOULD have entities by now (exit 1 if any)
python -m ner_pipeline run --once --dry-run  # runs the model, prints, WRITES NOTHING
python -m ner_pipeline run --once            # drain pending rows, then exit (cron)
python -m ner_pipeline run                   # long-running worker (service / container)
```

Docker: `docker build -t ner-worker . && docker run --env-file .env ner-worker`
(the model is baked into the image; CPU is enough - the backfill ran on CPU).

Credentials are read from environment variables only - nothing is hard-coded. Use your secrets manager.

## Settings (env vars)

| Variable | Default | Meaning |
|---|---|---|
| `PGHOST PGPORT PGDATABASE PGUSER PGPASSWORD` | required | database |
| `NER_SINCE` | required (or `--all`) | only posts created after this ISO timestamp |
| `NER_TRANSLATION_GRACE_MINUTES` | 60 | wait this long for a translation, then use the original (0 = wait forever) |
| `NER_BATCH_SIZE` | 8 | texts per model batch (lower = less RAM) |
| `NER_FETCH_ROWS` | 64 | rows per DB transaction |
| `NER_POLL_SECONDS` | 30 | sleep when nothing is pending |
| `NER_MAX_CHARS` | 0 (no limit) | truncate extremely long posts before the model (RAM guard) |
| `NER_TABLES` | all enabled | comma list to restrict |
| `NER_ADD_HANDLES` | false | also store `@handles` as entities (see decisions) |
| `NER_DEVICE` | auto | `auto`, `cpu`, or a CUDA index |
| `NER_MODEL_ID` | the v6 model | |

## Operations

* **Replicas:** safe to run several workers - rows are claimed with `FOR UPDATE SKIP LOCKED` and the `UPDATE`
  only touches rows still pending.
* **Database drops:** connection errors are logged and retried; nothing is lost (a batch is one transaction).
* **Poison rows:** a row that crashes the model is logged (`ERROR ... crashed the model`) and skipped until restart; other rows continue.
* **Shutdown:** SIGTERM/SIGINT finish the current batch and exit cleanly.
* **Speed (CPU):** short posts ~5-15 rows/s, long posts (YouTube/Reddit) ~0.5-2 rows/s. Steady-state traffic is tiny; the numbers only matter for a backlog.
* **Optional indexes:** `sql/002_optional_pending_indexes.sql` (partial indexes, DBA to run, `CONCURRENTLY`) for the biggest tables.
* **Monitoring:** `status` shows the normal backlog per table. `audit` lists rows that are pending, have text and are older than
  max(120 min, 2 x grace) - **it should always report 0** and exits with code 1 otherwise, so it can run as a cron/health probe.
  A non-zero audit means: worker down, a row crashing the model (see logs), `NER_SINCE` set too late, or grace=0 with a translation that never arrives.

## Onboarding another platform

Add one line to `TABLES` in `ner_pipeline/config.py` (table, id column, text columns, translated columns,
created timestamp column), make sure the table has `entities jsonb`, and run `check-config` + `--dry-run`.

## Open decisions for the team (tables are `enabled=False` / flags off until decided)

1. **`x_posts`** - its `entities` column already stores scraper metadata
   (`{"urls":[],"hashtags":[],"mentions":[],"media_urls":[]}`). Configured as `merge` (keeps those keys and adds the
   NER list under `entities`) but **disabled**. Overwriting would erase the metadata - confirm first.
2. **`@handle` entities** (`NER_ADD_HANDLES`) - adds mentioned handles as `account_handle` entities (score 1.0). Not
   enabled anywhere yet; today a handle like `@someone` is only an entity if the model tags it.
3. **`youtube_comments`** - 378k historical comments were never backfilled; disabled. Enable with a sensible `NER_SINCE`.
4. **Backlog before go-live** - rows created before `NER_SINCE` are not touched. Twitter, Instagram, Telegram and Reddit
   history without entities was intentionally not backfilled (only rows that already had entities were rewritten).
   `baidu_images` backfill was still running when this package was prepared; check `status` for what is left.

## Layout

```
ner_pipeline/  extract.py (text rules)  model.py (HF wrapper)  config.py (tables + SQL + settings)
               db.py (connect/retry)  worker.py (loop)  handles.py (optional)  __main__.py (CLI)
sql/           002_optional_pending_indexes.sql
tests/         26 unit tests (text rules, SQL builders, worker logic with a fake DB/model) - run with `python -m pytest -q`
tools/         ner_entities_job.py (the one-off backfill script used locally)  add_handles.py (handle experiment)
```

## Verification status

* Unit tests: **26 pass** - text rules, merging, language choice, SQL builders, config validation, and the worker's
  claim/write/defer/crash-isolation logic against a fake database and fake model.
* Read-only checks against the live database: `status`, `audit` and `run --once --dry-run` work (dry-run printed
  correct entities for WhatsApp, Instagram and Telegram rows and wrote nothing).
* **Not yet exercised: a real `UPDATE ... SET entities` through this package against a real database.** The SQL is unit-tested
  and the same update logic is proven by the backfill script, but run `run --once --tables <small_table>` on staging first.
* **Not yet exercised: long-running operation** (hours, DB drops, several replicas, restart). Staging soak test recommended.
