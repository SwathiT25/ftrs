# Final Gemma labelling files (stage 43): relevance + D theme + T topic

Snapshot of `scripts/43_gemma_label_pipeline.py` as it is in the working tree (it contains uncommitted changes), plus the two lib files it imports and the frozen taxonomy.
Contents: `scripts/43_gemma_label_pipeline.py`, `scripts/lib/gemma_client.py`, `scripts/lib/config.py`, `data/gold/taxonomy_v1.json`. No `.env`, no secrets, no corpus data.

How it labels (per post): stage-26 zero-shot pre-filter (`skip_llm` -> `not_relevant`) -> Gemma pass 1 -> Gemma pass 2 with a different prompt -> tier `confident` (both Yes, same T) / `not_relevant` (both No) / `needs_review` (anything else). The nearest-neighbour vote and stage-27 theme are flags only. No clustering or training decides a label.

To run it, place this folder's files at the repo root (same relative paths) so it can read `data/analytics.duckdb` (read-only), `data/post_domain_zs.parquet`, `data/post_theme_v1.parquet`, `data/gold/*.parquet`, and `.env` with GEMMA_URL / GEMMA_MODEL / GEMMA_API_KEY.
Output is a versioned local parquet (`data/gold/gemma_label_<set>_v1.parquet`). Nothing writes to production Postgres.
Known gaps (not changed here): stage 43 reads the original `text`, not translated text; non-security posts only get `not_relevant`, with no D/T; the dashboard does not read these labels yet.

---
## Production-read version (stage 43p) — added
`scripts/43p_prod_label.py` reads the 23 platform tables of the production database READ-ONLY (repo helper `lib.pg.read_only_snapshot()`, REPEATABLE READ, always ROLLBACK, one short transaction per chunk) and writes labels LOCALLY to `out/dt_labels_<table>.parquet` with two separate columns: `label_D` (theme, D01..D09) and `label_T` (topic, Dnn.Tnn; D is the prefix of T). It never writes to production. Tables/columns come from `scripts/lib/platforms.py` (generated from post-viwer's platform config: table, id, time, text and translated columns only; no credentials).
Text: the translated column when non-empty, else the original (`text_source` = translated / mixed / original).
Not available for production rows (they need the local embedding store): the stage-26 pre-filter and the nearest-neighbour/stage-27 cross-check that demotes some `confident` labels. Recorded as `method = gemma_2pass_no_prefilter_no_crosscheck`; `confident` precision must be re-measured on a hand-judged sample before the labels are trusted.
Safe by default: no `--confirm-run` = plan only, no DB connection and no Gemma call. `--count-only` runs a read-only COUNT(*) per platform. Tests: `python -m pytest tests -q` (offline; no DB, no Gemma).
Scale warning: about 1.97 million rows across the tables, two Gemma calls per post; at the ~50 posts/min noted for the shared Gemma server that is weeks per pass. Use --since / --limit-per-platform / a platform subset.
Nothing here has been run against production or Gemma.
