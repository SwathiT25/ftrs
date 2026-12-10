#!/usr/bin/env bash
# Bulk run: 2,000 articles -> outputs/bulk/run_bulk/*.json (one file per article, written as each finishes).
# Safe to stop (Ctrl-C) and re-run: finished articles are skipped (--skip-done) and model calls are cached.
# Start detached:   nohup setsid ./run_bulk.sh > /dev/null 2>&1 &         (or run it inside tmux/screen)
# Watch:            tail -f outputs/bulk/run_bulk.log      ls outputs/bulk/run_bulk | wc -l
cd "$(dirname "$0")" || exit 1
export NEWS_SET=bulk
mkdir -p outputs/bulk/run_bulk
exec .venv/bin/python -u run_pipeline.py outputs/bulk/trial_articles.json outputs/bulk/run_bulk \
     --mode grammar --concurrency 6 --stage3 frame --skip-done >> outputs/bulk/run_bulk.log 2>&1
