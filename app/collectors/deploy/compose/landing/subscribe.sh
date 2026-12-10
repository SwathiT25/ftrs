#!/bin/sh
# Run on the APP side: create (once) the three subscriptions that pull from landing. The app side initiates the
# connection, so nothing in the crawler zone holds a credential or a route to the app databases.
# copy_data=true copies what landing already holds (the latest writes); on production history the plan uses
# copy_data=false because the app DB already has the past (DB_SEPARATION_PLAN.md).
set -e
. /run/secrets/app-pull.env
export PGPASSWORD="$(cat /run/secrets/app-admin.pw)"
for d in news social flight imagery; do
  psql -v ON_ERROR_STOP=1 -h app-pg -U app -d "app_$d" -q -v d="$d" -v host="$LANDING_HOST" -v port="$LANDING_PORT" \
       -v u="$PULL_USER" -v pw="$PULL_PASSWORD" <<'SQL'
SELECT format('CREATE SUBSCRIPTION %I CONNECTION %L PUBLICATION landing_pub WITH (copy_data = true, slot_name = %L)',
              'landing_' || :'d', format('host=%s port=%s dbname=landing_%s user=%s password=%s application_name=app_pull_%s',
              :'host', :'port', :'d', :'u', :'pw', :'d'), 'app_' || :'d')
WHERE NOT EXISTS (SELECT 1 FROM pg_subscription WHERE subname = 'landing_' || :'d') \gexec
SQL
  echo "subscription landing_$d ok"
done
