#!/usr/bin/env bash
# Runs the pipeline on the selected Trusted + SATP candidates -> outputs/sources100/run_sources100/*.json
# Safe to stop and re-run (finished articles are skipped). Detached:  nohup setsid ./run_sources100.sh > /dev/null 2>&1 &
cd "$(dirname "$0")" || exit 1
export NEWS_SET=sources100
mkdir -p outputs/sources100/run_sources100
exec .venv/bin/python -u run_pipeline.py outputs/sources100/trial_articles.json outputs/sources100/run_sources100 \
     --mode grammar --concurrency 6 --stage3 frame --skip-done >> outputs/sources100/run_sources100.log 2>&1
