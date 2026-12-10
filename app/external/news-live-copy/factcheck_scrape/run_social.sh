#!/bin/bash
# Every 2 hours: incremental Telegram / Instagram / WhatsApp fact-checker accounts -> factchecker_db.
# flock prevents overlapping runs (browser sessions must never run twice at once).
cd "$(dirname "$0")" || exit 1
mkdir -p logs
[ "$(stat -c%s logs/social_cron.log 2>/dev/null || echo 0)" -gt 10485760 ] && mv logs/social_cron.log logs/social_cron.log.1  # simple rotation at 10 MB
exec /usr/bin/flock -n /tmp/fc_social.lock ../fortress_env/bin/python -u social_incremental.py >> logs/social_cron.log 2>&1
