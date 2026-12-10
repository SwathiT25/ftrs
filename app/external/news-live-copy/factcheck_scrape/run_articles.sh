#!/bin/bash
# Hourly: incremental fact-check article sites -> factchecker_db. flock prevents overlapping runs.
cd "$(dirname "$0")" || exit 1
mkdir -p logs
[ "$(stat -c%s logs/articles_cron.log 2>/dev/null || echo 0)" -gt 10485760 ] && mv logs/articles_cron.log logs/articles_cron.log.1  # simple rotation at 10 MB
exec /usr/bin/flock -n /tmp/fc_articles.lock ../fortress_env/bin/python -u articles/incremental_articles.py >> logs/articles_cron.log 2>&1
