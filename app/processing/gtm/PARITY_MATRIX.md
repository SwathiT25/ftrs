# Parity matrix — live pipeline vs. this folder

Verified 2026-11-06 against the running live pipeline (`Topic_mod_clasf_metics_Pipeline`, schema `tmc`, current DB host from `.env`). Status: **PASS** = proved by the evidence named; **NEW** = a feature the live system does not have; **SEE** = a condition of the live system, not of this folder.
Evidence names refer to `reports/build/` (rehearsal and smoke outputs), `tests/`, and the commands `./gtm.sh smoke`, `gtm.wiring.parity()`.

## Evidence in one place

| What | Result |
|---|---|
| File-level parity (`gtm.wiring.parity()`) | 99 live files byte-identical (all of `tmc/`, the cycle, classify, map, QA, schema, recovery, publication, eligibility code); 7 modified, every one on the intended list and small; 0 unexplained; 0 live files missing without a reason (offline evaluation tooling is deliberately not ported) |
| Wiring audit (`tests/test_wiring.py`) | every file compiles; every module and script imports; every subprocess target and scheduled command exists; every env var is documented; no code path points at another project; all 45 tables the code names exist in the live schema |
| Rehearsal: the real cycle against a staging copy of the production state | `rc 0, ok`, 172 s: 8,886 articles classified, QA passed, mapped, 2-day metrics rebuilt, watermark advanced from the cloned one (`S6_rehearsal_cycle1.json`) |
| Classification parity (`S6_rehearsal_compare1.json`) | 5,647 articles labelled by both pipelines: **5,647 same category, 5,647 same domain**, max confidence difference 3e-8 |
| Mapping parity (`S6_rehearsal_mapping_compare.json`) | of those, 2,585 have GDELT event links: **2,585 identical event sets**, none only-in-one; GKG links 5,641 vs 5,641 |
| Smoke (`S5b_smoke_run2.txt`) | 9/9: real GDELT into staging, OpenSearch scan, raw visibility, halt gating, lock isolation, monitor levels, real supervisor, real kill + watchdog restart, production guard |
| Raw feed (dry run against production, no writes) | of 579 files published in 48 h, 568 already in the live `gdelt_processed_files` (zip-name format matches); 11 to do |

## A. Acquisition (live: an external host feeds `raw.gdelt_*`; the old `Gdelt/` loops feed a different DB)

| # | Feature | Status | Proof |
|---|---|---|---|
| A1 | Master list refresh (30 min) | PASS, improved | append-only range fetch + validated atomic swap; 12 tests; live refresh 11.6 s |
| A2 | Download with md5 + size check | PASS | `test_download_*`; smoke `acquire_real` |
| A3 | Atomic CSV + manifest writes | PASS (fixes a gap in `Gdelt/`) | `test_download_verifies…`, `test_manifest_is_pruned…` |
| A4 | Load export / mentions / gkg into `raw.gdelt_*` | PASS on staging; production writes only after cutover | DDL equals the live tables (`test_ddl_matches_the_live_raw_tables`); 15 staging tests; smoke |
| A5 | File-level idempotency by zip name (`gdelt_processed_files`) | PASS, hardened | claim-first PK insert; `test_two_concurrent_writers_load_a_mentions_file_exactly_once`; dry run vs production |
| A6 | Per-day log `gdelt_ingest_log` | PASS (rows exact on 15/15 live rows); status rule inferred | `test_day_log_matches…`; nothing in this repo reads the table |
| A7 | Reject quarantine for malformed rows | PASS | `test_wrong_width_rows_are_quarantined…` |
| A8 | Freshness anchor | PASS, improved | no watermark: master list vs the database's file log over 48 h, heals gaps; 404 on a just-listed slot = pending |
| A9 | Watchdog restarts dead loops | PASS | `tests/test_watchdog.py`; smoke `watchdog_live` |

## B. The cycle (ported unchanged)

| # | Feature | Status | Proof |
|---|---|---|---|
| B1 | Cycle lock: advisory (7411, 2) + `/tmp/tmc_cycle.lock` | PASS | keys for schema `tmc` byte-identical (`test_advisory_lock_keys_are_unchanged…`); staging keys distinct (smoke `lock_isolation`) |
| B2 | Finish a classified-but-unmapped run first (`cycle_pending`) | PASS | code identical; `test_run_cycle_flow.py` |
| B3 | Watermark `cycle_ingested_until`, overlap 60 min, lag 5 min | PASS | rehearsal advanced it from the cloned value |
| B4 | OpenSearch intake (`search_after`, published ≤ 3 days) | PASS | rehearsal; smoke `opensearch_scan` |
| B5 | Freshness reconcile (xmin digest) | PASS | identical code; `test_freshness.py` |
| B6 | Plane parity check (alert, never halts) | PASS | identical; `test_plane_parity.py` |
| B7 | Rewrite-wave gate and deferral | PASS | identical; `test_rewrite_watch.py` |
| B8 | Classification (5-seed ensemble, scope gate D00 + confidence) | PASS | 5,647 / 5,647 identical categories |
| B9 | `--collapse-latest-copy`, one `run_log` row, one transaction | PASS | rehearsal `run_log`: classify ok ×1 |
| B10 | QA gate; FAIL halts | PASS | rehearsal QA pass; smoke `halt_gating` |
| B11 | Resolve: reclassify changed text, refresh events | PASS | identical; `test_resolve.py`, `test_content_version.py` |
| B12 | Map to events / mentions / GKG; event label vote | PASS | 2,585 / 2,585 identical event sets; GKG links equal |
| B13 | 24 h re-map for late GDELT mentions | PASS | identical; rehearsal ran it (`map` ok ×2) |
| B14 | Metrics: shadow tables, validate, atomic swap, DiskFull retry | PASS | rehearsal built `m_*`; `test_metrics_swap.py` |
| B15 | Recovery state machine, `cycle_final_until` | PASS | identical; `test_recovery_state.py` |
| B16 | Publication versioning | PASS | identical; `test_publication.py` |
| B17 | Eligibility and legacy policy gate | PASS (code); SEE the policy lapse below | identical; `test_eligibility_policy.py` |
| B18 | Halt after 3 failures / QA FAIL; gated `--clear-halt` | PASS | smoke: QA-style halt refused (rc 3), failures halt cleared |
| B19 | `reports/cycle_status.json`, `--status` | PASS | written by the rehearsal cycle |
| B20 | GPU guard | PASS | identical; `test_gpu_guard.py`; `gtm doctor` reports it |

## C. Operations

| # | Feature | Status | Proof |
|---|---|---|---|
| C1 | Hourly scheduler at local minute 5 | PASS | supervisor: same command, same flock; `test_cycle_is_hourly…`; smoke `supervisor_live` |
| C2 | Monitor, OK/WARN/CRIT, alert log on level change | PASS, extended | all original checks kept; halt display fixed (JSON halts); a missing metrics table no longer crashes it |
| C3 | Weekly legacy-policy evaluation | NEW as scheduled (the live one never was); evaluation itself SEE | supervisor schedules Sun 02:30; cannot pass until D1 |
| C4 | Schema apply, permission check, staging builder, recover_run, policy_approve, relabel_gate, migrate_v4/v5 | PASS | byte-identical |
| C5 | Offline classify CLI and share package | PASS | `test_classify_text.py` |

## D. Shared state (identical, so the new folder resumes)

| # | Item | Status | Proof |
|---|---|---|---|
| D1 | Schema `tmc` in `shaktidb_news` | PASS | the host in `.env`; `gtm doctor` |
| D2 | Watermark keys and `run_log` stages | PASS | identical code; the rehearsal read and advanced them |
| D3 | Lock numbers: 1 metrics, 2 cycle, 3 publication; acquire uses 10 and 11 | PASS | `test_the_pipelines_lock_numbers_do_not_collide` (an early draft collided with publication; fixed) |
| D4 | Model version `A0r-frozen-bge-m3-linear-5seed` and asset checksums | PASS | `gtm doctor` verifies checksums |
| D5 | Runtime env (`HF_HUB_OFFLINE`, thread caps) | PASS | set by the supervisor and `gtm cycle` |

## E. New in this folder (not in the live system)

Single entry point (`gtm`), in-folder acquisition, one supervisor for all jobs, watchdog (rate-limited restarts, never touches the previous pipeline's processes), production guard (`GTM_PRODUCTION`), `doctor`, `smoke`, `rehearsal`, wiring + parity audit, log rotation and report/population retention, schema-derived advisory locks (staging runs cannot collide with production), monitor re-reads `.env`, optional alert command.

## Defects of the live system found along the way (not copied)

1. The monitor holds a stale DB address (read once at startup): CRIT since 2026-10-29. The new monitor re-reads `.env` each pass.
2. Legacy-label policy lapsed on 2026-11-03 17:22 UTC; the weekly evaluation cannot pass (trigger T8 has no data: `full-articles-000001` no longer holds trusted documents). A policy flip does not refresh `tmc.event_label`, so the state is inconsistent rather than cleanly excluded. Owner decision D1.
3. The weekly evaluation was never scheduled (documented cron line never installed).
4. 683 plane conflicts against a 0.1% tolerance (CRIT in the new monitor) and ~1,000 stale labels waiting for reclassification.
5. No log rotation or retention for reports and populations; non-atomic downloader writes; two disagreeing DSN resolvers in `Gdelt/`.
