#!/usr/bin/env bash
# Rehearsal of the production steps that are still waiting for a "yes" (G-65 ownership hand-over + cutover), on a
# database we create. Production is never contacted: the rehearsal DB is a new container, and the crawler network it
# sits on has no route to production (demo.sh isolation, check 4).
#
# The rehearsal DB is built to look like production: Postgres 18 + pgvector, the ADS-B schema generated from the
# production catalog (deploy/shadow-schema/shadow_flight.sql), every table owned by adsb_admin, a SUPERUSER (as in
# production). Then, in order, exactly what production will see:
#   A  today:        the ADS-B crawler runs as adsb_admin                        -> collects
#   B  roles:        fortress-deploy/db/apply_lane_roles.py --apply (the SAME script run on production 01/12)
#   C  cutover too early: the crawler runs as collector_adsb BEFORE the hand-over -> must fail at start-up DDL (G-65)
#   D  hand-over:    lane_roles.sql with lane_owner_group (timed; ALTER ... OWNER per table, lock_timeout 5s)
#   E  cutover:      the crawler runs as collector_adsb                           -> collects
#   F  old account:  adsb_admin still writes after the hand-over (the app and any old job keep working)
#   G  rollback:     the crawler back on adsb_admin                               -> collects
# Each phase prints PASS/FAIL with row counts; a report is written to deploy/rehearsal/out/.
#
# usage: rehearse_adsb_cutover.sh [run_seconds=150]      cleanup: rehearse_adsb_cutover.sh clean
set -u
RUN_S=${1:-150}
here=$(cd "$(dirname "$0")" && pwd); root=$(cd "$here/../.." && pwd)
nat() { (cd "$1" && (pwd -W 2>/dev/null || pwd)); }
export MSYS_NO_PATHCONV=1
PG=fc-rehearsal-pg; LANE=fc-rehearsal-adsb; NET=crawler; PORT=55432
# The gateway admits a crawler by its source address (per-lane allow-lists): the ADS-B lane is 172.30.0.13. The
# rehearsal crawler borrows that address, so the running local ADS-B crawler is paused for the rehearsal and restarted
# at the end (trap). The gateway itself is not changed.
LANE_IP=172.30.0.13; LIVE=fc-shadow-adsb-1
work="$here/out"; sec="$work/secrets"; mkdir -p "$sec"
report="$work/report-$(date +%Y%m%d-%H%M).md"
pass=0; fail=0
say() { echo "$*" | tee -a "$report"; }
ok()  { say "- PASS $*"; pass=$((pass+1)); }
bad() { say "- FAIL $*"; fail=$((fail+1)); }
pq()  { docker exec -i "$PG" psql -U postgres -d shaktidb_flight -v ON_ERROR_STOP=1 -At "$@"; }
rows(){ local n; n=$(pq -c "select count(*) from flight_tracking_adsb.tactical_flight_history" 2>/dev/null); [[ "$n" =~ ^[0-9]+$ ]] && echo "$n" || echo ERR; }
PY=${PY:-$( [ -x /d/FORTRESS-BUILD/.venv/Scripts/python ] && echo /d/FORTRESS-BUILD/.venv/Scripts/python || echo python)}
pw()  { "$PY" -c "import secrets,string;print(''.join(secrets.choice(string.ascii_letters+string.digits) for _ in range(28)))"; }

MAIN_PID=$BASHPID
resume_live() { [ "$BASHPID" = "$MAIN_PID" ] || return 0   # never from a $(...) sub-shell
  docker rm -f "$LANE" >/dev/null 2>&1; [ -n "${paused:-}" ] && docker start "$LIVE" >/dev/null && echo "restarted $LIVE"; }
if [ "${1:-}" = clean ]; then docker rm -f "$LANE" "$PG" >/dev/null 2>&1; rm -rf "$sec"; echo "removed"; exit 0; fi
[ "$(docker network inspect $NET -f '{{.Internal}}' 2>/dev/null)" = true ] || { echo "network $NET missing or not internal"; exit 2; }

if docker ps --format '{{.Names}}' | grep -qx "$LIVE"; then docker stop "$LIVE" >/dev/null && paused=1; fi
trap resume_live EXIT
say "# ADS-B cutover rehearsal $(date '+%d/%m/%Y %H:%M IST')"; say ""
say "Rehearsal DB: new container $PG (pgvector:pg18), schema from the production catalog, owner adsb_admin (SUPERUSER)."
say "Crawler: fortress/collector-adsb:dev, direct mode, internal network, egress through the gateway. Run per phase: ${RUN_S}s."; say ""

# ---------- the rehearsal database ----------
docker rm -f "$LANE" "$PG" >/dev/null 2>&1
SUPER_PW=$(pw); OLD_PW=$(pw)
docker run -d --name "$PG" --network "$NET" --ip 172.30.0.40 --network-alias rehearsal-pg \
  -e POSTGRES_PASSWORD="$SUPER_PW" -e POSTGRES_INITDB_ARGS="--auth-host=scram-sha-256" \
  pgvector/pgvector:pg18 -c shared_buffers=256MB >/dev/null
# apply_lane_roles.py runs psql in a container on Docker's default network; an internal network cannot publish ports,
# so the rehearsal DB also joins the default bridge and the script connects to that address
docker network connect bridge "$PG"; PGIP=$(docker inspect -f '{{.NetworkSettings.Networks.bridge.IPAddress}}' "$PG")
for _ in $(seq 1 40); do docker exec "$PG" pg_isready -U postgres -q 2>/dev/null && break; sleep 2; done; sleep 3
pq() { docker exec -i "$PG" psql -U postgres -d "${DB:-shaktidb_flight}" -v ON_ERROR_STOP=1 -At "$@"; }
DB=postgres pq -q -c "CREATE ROLE adsb_admin LOGIN SUPERUSER PASSWORD '$OLD_PW'" -c "CREATE DATABASE shaktidb_flight OWNER adsb_admin"
pq -q -c "ALTER DATABASE shaktidb_flight SET search_path = flight_tracking_adsb, public"
docker exec -i "$PG" psql -U adsb_admin -d shaktidb_flight -q -v ON_ERROR_STOP=1 < "$root/deploy/shadow-schema/shadow_flight.sql" >/dev/null 2>"$work/ddl.err" \
  || { echo "schema load failed:"; tail -5 "$work/ddl.err"; exit 1; }
docker exec -i "$PG" psql -U adsb_admin -d shaktidb_flight -q -c "CREATE OR REPLACE VIEW public.tactical_flights AS SELECT * FROM flight_tracking_adsb.tactical_flights"
n=$(pq -c "select count(*) from pg_tables where schemaname='flight_tracking_adsb'")
own=$(pq -c "select string_agg(distinct tableowner, ',') from pg_tables where schemaname='flight_tracking_adsb'")
say "Rehearsal DB ready: $n tables in flight_tracking_adsb, owner(s): $own"; say ""

secrets_for() {   # user password -> secrets dir for the crawler
  rm -rf "$sec"; mkdir -p "$sec"
  cp "$root/deploy/secrets-shadow/adsb-providers.env" "$root/deploy/secrets-shadow/fc-api-token" "$sec/"
  local u=$1 p=$2 dsn="postgresql://$1:$2@rehearsal-pg:5432/shaktidb_flight"
  printf 'SHAKTI_DB_URL=%s\nDATABASE_URL=%s\nADSB_DATABASE_URL=%s\nTWILIO_ACCOUNT_SID=\nTWILIO_AUTH_TOKEN=\nSMS_API_KEY=\n' "$dsn" "$dsn" "$dsn" > "$sec/adsb-db.env"
  grep -q "10\.10\.\|192\.168\." "$sec/adsb-db.env" && { echo "refusing: a non-rehearsal host in the DSN"; exit 3; }
}

run_lane() {   # user password label -> rows written during the run
  secrets_for "$1" "$2"
  docker rm -f "$LANE" >/dev/null 2>&1
  local before after t0 live; before=$(rows); t0=$(pq -c "select now()" 2>/dev/null)
  docker run -d --name "$LANE" --network "$NET" --ip $LANE_IP --dns 172.30.0.3 --read-only --tmpfs /tmp:size=256m \
    --cap-drop ALL --security-opt no-new-privileges:true --user 10001:10001 \
    -e FC_EGRESS_HOST=egress -e FC_NO_PROXY=rehearsal-pg -e FC_API_TOKEN_FILE=/run/secrets/fc-api-token \
    -e FC_LEDGER=/tmp/ledger.sqlite -e WRITE_MODE=direct -e TZ=Asia/Kolkata -e SMTP_HOST=shadow-mail -e SMTP_PORT=1025 \
    -v "$(nat "$sec"):/run/secrets:ro" fortress/collector-adsb:dev /etc/fortress/feeds.yaml >/dev/null 2>"$work/start-$3.err"     || { echo "  (crawler did not start: $(head -c 300 "$work/start-$3.err"))" >&2; }
  sleep "$RUN_S"
  docker logs "$LANE" > "$work/lane-$3.log" 2>&1
  docker rm -f "$LANE" >/dev/null 2>&1
  after=$(rows)
  # rows written in the phase = live aircraft upserted during it (every 5 s poll) + new history rows (every 3rd poll)
  live=$(pq -c "select count(*) from flight_tracking_adsb.tactical_flights where updated_at >= '$t0'" 2>/dev/null)
  if [ "$before" = ERR ] || [ "$after" = ERR ] || ! [[ "$live" =~ ^[0-9]+$ ]]; then echo 0; echo "  (row count failed: Docker/DB error, phase not valid)" >&2
  else echo $(( after - before + live )); fi
}

# ---------- A: today ----------
say "## A. Today: crawler as adsb_admin (superuser, owns every table)"
got=$(run_lane adsb_admin "$OLD_PW" A)
[ "$got" -gt 0 ] && ok "collected: $got rows (live upserts + history)" || bad "no rows (see out/lane-A.log)"; say ""

# ---------- B: the production role script, additive ----------
say "## B. fortress-deploy/db/apply_lane_roles.py --target flight --apply (the script used on production 01/12)"
printf 'postgresql://adsb_admin:%s@%s:5432/shaktidb_flight\n' "$OLD_PW" "$PGIP" > "$work/admin.dsn"
t0=$(date +%s)
wn=$(nat "$work")   # native path: Windows Python cannot open /d/... paths
if "$PY" "$(nat "$root/../fortress-deploy/db")/apply_lane_roles.py" --admin-dsn-file "$wn/admin.dsn" --target flight --out "$wn/roles.env" --apply > "$work/B.log" 2>&1
then ok "roles created in $(( $(date +%s) - t0 ))s; verify step passed (see out/B.log)"; else bad "apply_lane_roles failed (out/B.log)"; tail -5 "$work/B.log"; fi
NEW_PW=$(sed -n 's/^COLLECTOR_ADSB_PASSWORD=//p;s/^collector_adsb=//p' "$work/roles.env" | head -1)
[ -z "$NEW_PW" ] && NEW_PW=$(grep -i adsb "$work/roles.env" | head -1 | cut -d= -f2-)
own=$(pq -c "select count(*) from pg_tables where schemaname='flight_tracking_adsb' and tableowner='adsb_admin'")
say "  tables still owned by adsb_admin: $own (additive: no ownership change)"; say ""

# ---------- C: cutover before the hand-over ----------
say "## C. Cutover BEFORE the hand-over: crawler as collector_adsb"
got=$(run_lane collector_adsb "$NEW_PW" C)
if grep -qi "must be owner" "$work/lane-C.log"; then ok "start-up DDL refused as expected: $(grep -oi 'must be owner of [a-z ]*[a-z_.]*' "$work/lane-C.log" | head -1) (G-65 confirmed; rows: $got)"
elif [ "$got" -gt 0 ]; then bad "collected $got rows without the hand-over: G-65 would not be needed for ADS-B (check out/lane-C.log)"
else bad "no rows and no 'must be owner' (see out/lane-C.log)"; fi; say ""

# ---------- D: hand-over ----------
say "## D. Ownership hand-over (G-65): lane_roles.sql with lane_owner_group=adsb_crawl_owner"
t0=$(date +%s%N)
if docker exec -i "$PG" psql -U adsb_admin -d shaktidb_flight -v ON_ERROR_STOP=1 -q -v lane_schema=flight_tracking_adsb \
     -v lane_role=collector_adsb -v lane_owner_group=adsb_crawl_owner -v 'lane_extra_views=^public\.tactical_flights$' \
     < "$root/deploy/compose/lane_roles.sql" > "$work/D.log" 2>&1
then ms=$(( ($(date +%s%N) - t0) / 1000000 )); n=$(pq -c "select count(*) from pg_tables where schemaname='flight_tracking_adsb' and tableowner='adsb_crawl_owner'")
  ok "hand-over done in ${ms} ms on an idle DB: $n tables now owned by adsb_crawl_owner"
else bad "hand-over failed (out/D.log)"; tail -5 "$work/D.log"; fi
say "  members of adsb_crawl_owner: $(pq -c "select string_agg(r.rolname, ', ') from pg_auth_members m join pg_roles g on g.oid=m.roleid join pg_roles r on r.oid=m.member where g.rolname='adsb_crawl_owner'")"; say ""

# ---------- E: cutover ----------
say "## E. Cutover: crawler as collector_adsb (non-superuser)"
got=$(run_lane collector_adsb "$NEW_PW" E)
[ "$got" -gt 0 ] && ok "collected: $got rows as collector_adsb" || bad "no rows (see out/lane-E.log)"
grep -qi "must be owner\|permission denied" "$work/lane-E.log" && bad "permission errors in out/lane-E.log" || ok "no permission errors in the crawler log"
say "  last writer session seen: $(pq -c "select usename from pg_stat_activity where usename like 'collector%' limit 1")"; say ""

# ---------- F: old account still works ----------
say "## F. The old account after the hand-over"
if docker exec -i "$PG" psql -U adsb_admin -d shaktidb_flight -q -v ON_ERROR_STOP=1 -c "begin; insert into flight_tracking_adsb.tactical_flight_history (hex, timestamp) values ('rehrs1', now()); rollback;" >/dev/null 2>&1
then ok "adsb_admin can still write (insert inside a rolled-back transaction)"; else bad "adsb_admin can no longer write"; fi; say ""

# ---------- G: rollback ----------
say "## G. Rollback: crawler back on adsb_admin"
got=$(run_lane adsb_admin "$OLD_PW" G)
[ "$got" -gt 0 ] && ok "collected: $got rows after switching back" || bad "no rows (see out/lane-G.log)"; say ""

say "**Result: $pass passed, $fail failed.** Logs: deploy/rehearsal/out/. Clean up: rehearse_adsb_cutover.sh clean"
rm -f "$work/admin.dsn"
exit $fail
