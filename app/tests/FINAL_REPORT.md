# Final test report: unified pipeline on the Chaisvr test DB

Run: `./fortress.sh test` at 2026-12-08 17:35 IST. Result: **30 passed, 8 failed, 0 skipped** (11 s; the 16:59 run was 28 / 5 / 4 skipped in 110 s, slowed by the lock pile-up in `PROGRESS.md` 4c, which also hid 4 tests as skips). Raw output: `tests/report.txt` (gitignored).
History: 22 passed / 11 failed (baseline) -> 31 / 6 -> 28 / 5 / 4 skipped (the skips are the huge social tables, 25 s statement cap).

## Failures and why
| Test | Cause | Owner | Clears when |
|---|---|---|---|
| CR-3 trusted sites crawled | no trusted-source articles in the last 9 h; KeywordScout stalled since 2026-12-07 | DBA / crawler host (Chaisvr) | KeywordScout restarted |
| PR-1 news translation | `raw.gdelt_translated` empty for 48 h; `preproc` lacks the news grants | DBA | `processing_grants.sql -v part=news` run, then `translate-news` feed enabled |
| CR-4c SATP crawler writes its own run rows | `collector_news` lacks USAGE on `raw.pipeline_runs_run_id_seq1`. News Monitoring SATP is fixed by the run bridge (CR-4b passes, run_id<0 rows); this stays red until the grant | DBA | `infra/db/satp_pipeline_runs_grants.sql` run as `landing`, then disable feed `satp-run-bridge` |
| PR-2 social language (twitter 494/750, telegram 86/109, youtube 2024/2727, facebook 220/284) | detection incomplete: the social jobs were restarted at 17:30 (lock fix) and resume on the 30-minute cycle | processing (scheduler) | next scheduler cycles finish |
| PR-3 social embedding (twitter 674/750) | embed run bounded by `EMBED_MAX_ROWS_PER_TABLE` | processing (scheduler) | next embed cycle |

## Latest full run (2026-12-08 13:20 UTC): 63 passed, 7 failed
Failures are the ones listed above: CR-3, CR-4c, PR-1 and PR-2 (4 tables). New this session and passing: FNP-1..FNP-10 (Fake news / propaganda engine), PR-9 (social NER, 4 tables), BR1-BR10 (SATP bridge, offline), CR-4b.

## What passed (by feature)
Instability Classic (`/api/s2/*`) and All-sources (`/api/evg/*`), summarizer news, trending (`trending_meta`), news monitoring dashboard, translator health, API health,
Fake news / propaganda engine on the test DBs (sync, vectors, claim check, no production target), social NER entities, SATP runs in News Monitoring, index freshness for full-articles / social-posts / satp-v1, EVG run fresh, GTM cycle fresh, trending engine, environment guards (production hosts refused, indices writable).

## Not covered by the suite (checked by hand or still open)
- **Chatbot** (`/api/chat`, `/api/query`): wired and reaching Gemma, but a turn does not finish inside 240 s. See "Chatbot finding".
- **Social summarizer report**, **news translation in the UI**: open, see `PROGRESS.md`. **Social Monitoring** is served by the Fortress app itself (no separate app); platform pages return data, entity tracking returns 500 because its tables are missing from the test DB.

## Chatbot finding (2026-12-08)
- **News chat `/api/chat`: works.** Answer plus 8 citations from the test index (articles dated 2026-12-07), retrieval 0.4 s (embedding, OpenSearch, rerank all healthy).
- **Latency:** with the legacy planner a turn took 308 s: the planner asks Gemma for about 2.6k tokens (about 60-110 s at about 43 tokens/s) against a hard-coded 60 s read timeout (`QueryPlannerConfig.timeout_s`), times out, retries, then falls back to a deterministic plan (`degradations: planner:fallback_deterministic_plan`). With `RAG_PLANNER_V3_ENABLED=true` (env only, test instance; the old "fails every plan" bug was fixed by T60 in `yukta_bootstrap.py`) a turn takes 98 s with a real plan (planner 23.6 s, reasoning 74 s).
- **Degradations seen with v3:** one branch hit a reranker `ExternalServiceError` (not reproducible: the reranker answered 5/50/200-document batches in 0.06/0.41/1.6 s), and some branches had zero hits.
- **Social chat `/api/query`: works** (15 s, 7 citations from real tweets, evidence "sufficient") after two fixes: (1) a Postgres lock pile-up caused by `idle in transaction` sessions of the social translate/embed jobs (`PROGRESS.md` 4c); (2) OpenSearch was OOM-killed by its first vector search because the k-NN breaker was a percentage of host memory; it is now an absolute `2gb`.
- **Hybrid chat `/api/unified-chat/turns`: works** (28.5 s, 16 citations from news and social, 91% grounded sentences).
- **Social summarizer report: works** (22 s).
- **Reranker limit (upstream, not changed):** the reranker rejects a whole batch with HTTP 400 if any document exceeds 512 tokens. The app truncates to 1,800 characters, which is not enough for token-dense text, so some branches skip reranking (`reranker:ExternalServiceError` in `degradations`/`coverage`). The cap is not env-configurable.

## Defects found in the production app (not changed)
1. `summarizer_backend/services/satp_lane.py:164` and `summarizer_service.py:659` call `psycopg2.connect(connect_timeout=10, **NEWS_PG.as_dsn_kwargs())`, but
   `app/config.py:119` already puts `connect_timeout` in the kwargs -> `TypeError: multiple values for keyword argument 'connect_timeout'`.
   Effect: summarizer source stats for `satp` and `trusted` fail (logged as "source stats for satp failed"). Not fixable through environment settings.
2. Bootstrap admin seed requires an email (worked around with a test admin).
