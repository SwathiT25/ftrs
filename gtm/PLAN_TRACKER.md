# Plan tracker — GDELT → topic classification → metrics → DB (single folder)

Plan: `/home/sherya/.claude-sharan/plans/can-you-make-the-keen-sparkle.md` (approved 2026-11-06).
Rule: one stage at a time, test and report before the next. Nothing production is written or stopped until S7 is approved. This folder refuses production writes while `GTM_PRODUCTION=0` (the default).

| Stage | What | Status | Evidence |
|---|---|---|---|
| S0 | Discovery and feature inventory (read-only) | DONE | `reports/build/S0_report.md` |
| S1 | Skeleton + port of the TMC code, tests green, self-containment | DONE | 99 files byte-identical to live; `tests/test_wiring.py`; `S1_pytest_second.txt` |
| S2 | Acquire module (master list, download, ingest into `raw.gdelt_*`) | DONE | 27 unit + 15 staging tests; real GDELT into staging; dry run vs production |
| S3 | Orchestrator, supervisor, CLI | DONE | `gtm/cli.py`, `gtm/supervisor.py`; `tests/test_gtm_ops.py`, `test_gtm_cli.py`; smoke `supervisor_live` |
| S4 | Watchdog, tracking, monitor fixes, housekeeping | DONE | `gtm/watchdog.py`, `gtm/health.py`, `gtm/housekeeping.py`; `tests/test_watchdog.py`; smoke `watchdog_live` |
| S5 | `gtm doctor` + docs | DONE | `README.md`, `PIPELINE.md`, `RUNBOOK.md` |
| S5b | Debug, wiring audit, smoke tests, parity audit | DONE | `PARITY_MATRIX.md`; `S5b_smoke_run2.txt` (9/9); `S5b_pytest_full.txt` |
| S6 | Resume rehearsal on a staging copy of the production state | DONE | `S6_rehearsal_cycle1.json`, `S6_rehearsal_compare1.json`, `S6_rehearsal_mapping_compare.json` |
| S7 | Cutover | **DONE 2026-11-06 19:14 UTC, partial by choice:** new scheduler + monitor live; acquire off until the external loader is stopped; watchdog cron not installed (blocked) | `RUNBOOK.md` ("Current state after the cutover") |

## Defects found and fixed while building (all in this folder; the live folder was not touched)

- Acquire's first lock number (7411, 3) collided with the publication lock; moved to 10/11, with a test that every lock number is distinct.
- Advisory locks are per database: a staging run would have taken or blocked the live pipeline's locks. Keys are now derived from the schema name (identical for `tmc`).
- The ported monitor displayed JSON halt records as `{"at":`, crashed on a schema without `m_build_log`, and read the DB address once at startup.
- `gtm once` crashed on a missing argument (caught in review; test added).
- A 404 on a slot GDELT lists a few minutes early was reported as an error; it is now "pending".
- Smoke test design flaws of my own: probing production's cycle lock (now read-only via `pg_locks`), a fixture that deadlocked schema teardown.
- `doctor` counted the legacy loops (which keep running by decision) as "the previous pipeline".

## Open decisions for the owner

- **D1 — legacy-label policy.** Lapsed 2026-11-03. I ran the weekly evaluation as you asked; it failed closed because trigger T8 (title-only edit rate, old vs current copies) has no data: `full-articles-000001` no longer holds any `scraped_articles_trusted` documents. On 2026-10-26 it measured 0.076% (limit 0.3%). Options: record that value as an explicit waiver and evaluate with it, or a person re-approves with `scripts/policy_approve.py approve`. Until then ~34,500 flagged labels are excluded in the label views while `event_label` still contains them. Nothing was written by the failed run.
- **D2 — external raw feed (STILL OPEN).** Observed still loading at 18:40 and 18:45 UTC on cutover day, so acquire is disabled (`GTM_DISABLE_JOBS=acquire`). The writer on 192.168.200.15 must be stopped by its owner at cutover (two writers to `raw.gdelt_*` is not a supported state; the new acquire claims files by primary key so an overlap cannot double-load, but it should not be relied on).
- **D3 — plane conflicts.** 683 articles in OpenSearch-vs-Postgres conflict against a 0.1% tolerance (the new monitor shows CRIT; the stuck live monitor could not). Upstream data issue.

## Cutover gates (all required)

`./gtm.sh doctor` without CRIT · `./gtm.sh smoke` 9/9 · `pytest tests` green · `PARITY_MATRIX.md` without FAIL · D1 answered · D2 scheduled · your go-ahead. The legacy Config C loop and the old GDELT extraction loops keep running by decision (they write the separate `gdelt` database), so no crontab change is needed.
