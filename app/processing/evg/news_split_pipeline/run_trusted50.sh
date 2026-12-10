#!/usr/bin/env bash
# Run the pipeline on the fetched trusted-source sample, then open the UI tab "Distinct news" -> set "Trusted sources (50)".
cd "$(dirname "$0")" || exit 1
export NEWS_SET=trusted50
[ -f outputs/trusted50/trial_articles.json ] || { echo "missing outputs/trusted50/trial_articles.json - run fetch_trusted.py first"; exit 1; }
mkdir -p outputs/trusted50/run_trusted50
exec .venv/bin/python -u run_pipeline.py outputs/trusted50/trial_articles.json outputs/trusted50/run_trusted50 \
     --mode grammar --concurrency 6 --stage3 frame --skip-done 2>&1 | tee -a outputs/trusted50/run_trusted50.log
