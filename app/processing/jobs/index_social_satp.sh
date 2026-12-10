#!/usr/bin/env bash
# Index social posts (-> OpenSearch social-posts) and SATP (-> satp-v1) that are missing from the index. Pass --dry-run to only count what is missing.
# Resumable: checkpoint in volume fc-preproc_indexer-state. Social rows come from landing_social, SATP from landing_news (raw), both as the processing role.
. "$(dirname "$0")/_common.sh"
ENC_PW=$(python3 -c "import os,urllib.parse as u;print(u.quote(os.environ['PGPASSWORD'],safe=''))")
SATP_DSN="postgresql://${PGUSER}:${ENC_PW}@${PGHOST}:${PGPORT}/${PGDATABASE}?options=-csearch_path%3Draw,public"
NAME=fc-job-index-social-satp; fresh_container "$NAME"
# only the 10 platforms the app knows (social_media_service PLATFORMS): a hit from any other table makes an unfiltered Social search raise.
# Override with SOCIAL_TABLES=...; INDEX_ONLY=social|satp runs one half (both unset = both halves).
export SOCIAL_TABLES="${SOCIAL_TABLES:-facebook_posts,instagram_posts,linkedin_posts,pinterest_posts,reddit_posts,snapchat_posts,telegram_posts,twitter_posts,youtube_comments,youtube_videos}"
export INDEX_ONLY="${INDEX_ONLY:-}"
# values go through the environment and are passed by NAME only (the DSN and password would otherwise show in `ps`)
export SOCIAL_PGHOST="$PGHOST" SOCIAL_PGPORT="$PGPORT" SOCIAL_PGDATABASE=landing_social SOCIAL_PGUSER="${SOCIAL_PGUSER:-$PGUSER}" SOCIAL_PGPASSWORD="${SOCIAL_PGPASSWORD:-$PGPASSWORD}" SATP_DB_DSN="$SATP_DSN"
exec docker run --rm --name "$NAME" --network host --user 10002 -v fc-preproc_indexer-state:/state "${OS_ENV[@]}" -e APPSIDE_ALLOWED_HOSTS \
  -e SOCIAL_PGHOST -e SOCIAL_PGPORT -e SOCIAL_PGDATABASE -e SOCIAL_PGUSER -e SOCIAL_PGPASSWORD \
  -e SATP_DB_DSN -e SOCIAL_TABLES -e INDEX_ONLY \
  --entrypoint python "$APPSIDE_IMAGE" -m indexer.social_satp "$@"
