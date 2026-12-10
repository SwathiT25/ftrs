#!/usr/bin/env bash
# Social translation on landing_social: language detection, then translate non-English rows. Bounded to the last PROC_SINCE_HOURS by TRANSLATE_SINCE
# PGOPTIONS (default idle_in_transaction 300 s, lock_timeout 60 s): these sessions must never queue behind or in front of the crawler's DDL (see PROGRESS.md 4c).
# (per table:column:timestamp, columns measured 2026-12-08). Needs the processing role to reach landing_social (infra/db/processing_hba.md).
. "$(dirname "$0")/_common.sh"
SINCE=$(date -u -d "-${PROC_SINCE_HOURS:-24} hours" +%Y-%m-%dT%H:%M:%S+00:00)
T=""; for t in facebook_posts instagram_posts linkedin_posts pinterest_posts reddit_posts snapchat_posts telegram_posts twitter_posts x_posts whatsapp_posts \
               weibo_posts youtube_comments youtube_videos; do T+="$t:scraped_at:$SINCE,"; done
for t in baidu_tieba_posts baidu_video_posts; do T+="$t:collected_time:$SINCE,"; done
for t in tiktok_posts mastodon_posts truthsocial_posts rocketchat_messages kashmirfight_posts; do T+="$t:collected_at:$SINCE,"; done
T="${T%,}"
TBLS=$(echo "$T" | tr ',' '\n' | cut -d: -f1 | paste -sd,)   # only tables with a time window: the others (baidu_images 273k rows, ...) are unbounded
NAME=fc-job-translate-social; fresh_container "$NAME"
# values go through the environment and are passed by NAME only (a value on the command line is visible in `ps`)
export DB_HOST="$PGHOST" DB_PORT="$PGPORT" DB_NAME=landing_social DB_USER="${SOCIAL_PGUSER:-$PGUSER}" DB_PASSWORD="${SOCIAL_PGPASSWORD:-$PGPASSWORD}"
export PGOPTIONS="${SOCIAL_PGOPTIONS:--c idle_in_transaction_session_timeout=300000 -c lock_timeout=60000}" TRANSLATE_SINCE="$T" MAX_WORKERS="${TRANSLATE_MAX_WORKERS:-3}"
exec docker run --rm --name "$NAME" --network host --user 10002 \
  -e APPSIDE_ALLOWED_HOSTS -e DB_HOST -e DB_PORT -e DB_NAME -e DB_USER -e DB_PASSWORD -e PGOPTIONS \
  -e TRANSLATE_SERVICE_URL -e TRANSLATE_SINCE -e MAX_WORKERS \
  --entrypoint python "$APPSIDE_IMAGE" -m enrich.social_translate --tables "$TBLS" --limit "${TRANSLATE_SOCIAL_LIMIT:-3000}" ${SOCIAL_TRANSLATE_ARGS:-}
