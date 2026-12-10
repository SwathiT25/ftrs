# group/ and story/ (event grouping and storylines)

Run: `python -m group.run_daily --items <items parquet> --as-of YYYY-MM-DD --window-days 90 --stories --out-prefix store/events`
(dev: `--items store/items.parquet --emb-txt store/emb_items.npy`). Outputs: `<prefix>.parquet` (events), `<prefix>_emb.npy` (event centroids),
`<prefix>_pairs.parquet` (scored candidate pairs), `stories*.parquet`, `stories*_events.parquet`, `store/stories_log.jsonl` (new / split / merge / retired).
Incremental: add `--prev-events <events.parquet>` (new items join an existing event if score >= tau and it has no item from the same article); `--recluster-days 7` = nightly pass.
Inspect: `python -m group.inspect_events --events store/events_dev.parquet`.

Pipeline: prep (event interval, canonical actors, geocode, casualties) -> dedup (MinHash) -> blocking (domain-set overlap, date gap <= 1 day, FAISS top-50 on BGE-M3 headline+summary)
-> features (+ bge-reranker-v2-m3, not fine-tuned) -> scorer -> average-linkage clustering with cannot-link -> consensus events -> story links (actor/place/topic/embedding/prior-ref x domain time decay) -> Leiden -> persistent ids -> phase.

Scorer modes (group/score.py): `lgbm` (>= 300 Gemma labels), `logit` (40-299), `rule` (hand-set, uncalibrated; default until G2 labels exist). Labels are read from
`store/teacher_g2_pairs.parquet` and `store/group_g2_spotcheck.parquet` (id_a, id_b, same_event).
Undated items are NOT grouped unless `--allow-undated` (recurring daily reports such as "PLA activities around Taiwan" are near-identical in embedding space on different days).
Resource budget: 4 threads; embedder/reranker use CPU bf16 when store/resmon_status.json says gpu_full (peak RSS about 3.6-4.6 GB while the .bin weights load).
