#!/bin/sh
# Creates the landing-DB account of the Fake News & Propaganda engine (app_factcheck) and writes its settings file
# collectors/deploy/secrets-landing/factcheck.env (mode 600). Idempotent. Run on the host that runs landing-pg. Prints no secret.
#
# What app_factcheck may do (nothing else):
#   landing_factcheck  SELECT public.fact_checks; its own schema human_labels (review labels, append-only by trigger)
#   landing_news       SELECT raw.scraped_articles_trusted
#   landing_social     SELECT on the *_posts / youtube_videos / rocketchat_messages tables the engine reads
#   pg_hba             only from the app network 172.25.0.0/16 (links, and the DB gateway fc-dbgate for a second server)
set -e
C=${LANDING_PG_CONTAINER:-fc-shadow-landing-pg-1}; U=$(docker exec $C sh -c 'echo $POSTGRES_USER'); P="docker exec -i $C psql -v ON_ERROR_STOP=1 -U $U"
HERE=$(cd "$(dirname "$0")" && pwd); ENVF=$HERE/../../collectors/deploy/secrets-landing/factcheck.env
if [ ! -f "$ENVF" ]; then
  PW=$(head -c 32 /dev/urandom | base64 | tr -dc 'A-Za-z0-9' | head -c 32)
  $P -d postgres -q -c "DO \$\$BEGIN IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname='app_factcheck') THEN CREATE ROLE app_factcheck LOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE NOREPLICATION CONNECTION LIMIT 10; END IF; END\$\$"
  printf "ALTER ROLE app_factcheck PASSWORD '%s';\n" "$PW" | $P -d postgres -q
  umask 077
  { echo "# Fake News & Propaganda engine: OUR landing DBs through links (never production). Written by make_factcheck_role.sh."
    printf 'FNP_FCDB_HOST=links\nFNP_FCDB_PORT=5432\nFNP_FCDB_NAME=landing_factcheck\nFNP_FCDB_USER=app_factcheck\nFNP_FCDB_PASSWORD=%s\n' "$PW"
    printf 'FNP_RT_HOST=links\nFNP_RT_NEWS_PORT=5432\nFNP_RT_NEWS_DB=landing_news\nFNP_RT_NEWS_USER=app_factcheck\nFNP_RT_NEWS_PASSWORD=%s\n' "$PW"
    printf 'FNP_RT_SOCIAL_PORT=5432\nFNP_RT_SOCIAL_DB=landing_social\nFNP_RT_SOCIAL_USER=app_factcheck\nFNP_RT_SOCIAL_PASSWORD=%s\n' "$PW"
  } > "$ENVF"
  chmod 600 "$ENVF"
fi
$P -d postgres -q -c "GRANT CONNECT ON DATABASE landing_factcheck, landing_news, landing_social TO app_factcheck"
# labelsink runs CREATE SCHEMA IF NOT EXISTS human_labels, which needs CREATE on the database even when the schema exists
$P -d postgres -q -c "GRANT CREATE ON DATABASE landing_factcheck TO app_factcheck"
$P -d landing_factcheck -q -c "CREATE SCHEMA IF NOT EXISTS human_labels AUTHORIZATION app_factcheck; GRANT USAGE ON SCHEMA public TO app_factcheck; GRANT SELECT ON public.fact_checks TO app_factcheck"
$P -d landing_news -q -c "GRANT USAGE ON SCHEMA raw TO app_factcheck; GRANT SELECT ON raw.scraped_articles_trusted TO app_factcheck"
# the social tables the engine reads (apps/factcheck/upstream/backend/src/sources.js, SOCIAL); a table that does not exist is skipped
$P -d landing_social -q -c "GRANT USAGE ON SCHEMA public TO app_factcheck; DO \$\$DECLARE t text; BEGIN FOREACH t IN ARRAY ARRAY['instagram_posts','twitter_posts','x_posts','telegram_posts','reddit_posts','mastodon_posts','facebook_posts','facebook_profile_posts','linkedin_posts','tiktok_posts','snapchat_posts','truthsocial_posts','discord_posts','whatsapp_posts','pinterest_posts','baidu_tieba_posts','youtube_videos','weibo_posts','baidu_video_posts','chirpwire_posts','kashmirfight_posts','rocketchat_messages'] LOOP IF to_regclass('public.'||t) IS NOT NULL THEN EXECUTE format('GRANT SELECT ON public.%I TO app_factcheck', t); END IF; END LOOP; END\$\$"
docker exec $C sh -c 'grep -q "app_factcheck 172.25.0.0/16" $PGDATA/pg_hba.conf || sed -i "/0.0.0.0\/0 reject/i host  landing_factcheck,landing_news,landing_social app_factcheck 172.25.0.0/16 scram-sha-256" $PGDATA/pg_hba.conf'
$P -d postgres -tAq -c "select pg_reload_conf()" >/dev/null
docker exec $C sh -c 'grep app_factcheck $PGDATA/pg_hba.conf'
echo "factcheck.env: $(grep -c '=' "$ENVF") settings (values not shown)"
