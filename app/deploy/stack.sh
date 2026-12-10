#!/usr/bin/env bash
# Fortress V.2 - start / stop / check the WHOLE stack on one server, in the right order, wired exactly like Chaisvr.
#
#   bash deploy/stack.sh up            # everything except the GPU-only EVG worker
#   bash deploy/stack.sh up app relays # only some parts (names below)
#   bash deploy/stack.sh up evg        # EVG (needs the GPU, the models in /srv/evg-models and the team's OK)
#   bash deploy/stack.sh status        # what runs
#   bash deploy/stack.sh verify        # isolation + internet proof + "is every database still growing?"
#   bash deploy/stack.sh down [part]   # stop (data volumes are kept)
#   DRY_RUN=1 bash deploy/stack.sh up  # show what it WOULD create/recreate, change nothing (compose --dry-run)
#
# Parts, in start order:
#   net        the internal processing network (fc-processing, no route out)
#   landing    landing-pg (the one database server: landing_news/social/flight/imagery/...) + shadow-mail (test inbox)
#   egress     the only way out: squid (allowlists per lane), unbound DNS, warp, dante
#   crawlers   news, social, adsb, imagery, acled, factcheck, browsers (crawler network, internet only via egress)
#   app        backend + frontend + links (app-internal network, NO internet; links = its only exit, fixed list)
#   wire       attaches landing-pg / shadow-mail to the lan + processing networks (was done by hand on Chaisvr)
#   relays     control channel: app -> landing control.* -> relay fetches (photos, crawl requests)
#   processing ADS-B consumer (fc-processing, no internet) + the one-way mover
#   preproc    OpenSearch full-articles + index creation + the indexer loop (landing_news -> OpenSearch)
#   gtm        GDELT_Topic_Metrics_Pipeline supervisor on the host (classify -> map -> metrics into tmc.*)
#   tiles      own map tile server (app-internal)
#   nightlight Night Light download + processing + UI (crawler zone, UI on NL_PORT, default 8199)
#   geoint     OUR GeoInt (Satellite page, :8396): Kavin's code in $ROOT/geoint + apps/geoint/fc-v2.yml, data in $ROOT/geoint-local
#   forward    imagery forwarder: crawler pictures landed in landing_imagery -> our GeoInt (apps/geoint/forwarder.yml)
#   weather    GFS weather download + PostGIS + API
#   factcheck  Fake News & Propaganda engine - NOT in "up" without a name
#   scheduler  processing scheduler (processing/feeds.yaml: social analytics every 5 min, translate, ...) - NOT in "up"
#              without a name: start it on ONE server only (it writes derived tables)
#   evg        EVG worker (GPU) - NOT in "up" without a name
#
# Layout (same as Chaisvr; FORTRESS_ROOT = the folder above this repo):
#   $ROOT/teamrepo  $ROOT/social-live-copy  $ROOT/news-live-copy  $ROOT/nightlight  $ROOT/weather  $ROOT/tiles
#   $ROOT/GDELT_Topic_Metrics_Pipeline  $ROOT/geoint  $ROOT/geoint-local
# Settings: written by deploy/env_split.py from the ONE fortress.env. Images: deploy/images.sh load (or build).
set -euo pipefail
REPO=$(cd "$(dirname "$0")/.." && pwd)
ROOT=${FORTRESS_ROOT:-$(dirname "$REPO")}
cd "$REPO"
export APPSIDE_DIR=${APPSIDE_DIR:-$REPO/appside} TILES_DIR=${TILES_DIR:-$ROOT/tiles} WEATHER_SRC=${WEATHER_SRC:-$ROOT/weather}
DC=(docker compose); RUN=(); [ "${DRY_RUN:-0}" = 1 ] && { DC=(docker compose --dry-run); RUN=(echo "[dry-run]"); }
SHADOW=("${DC[@]}" -p fc-shadow -f compose.yaml -f collectors/deploy/server/news-trusted-live.override.yml)
CONTROL=("${DC[@]}" -p fc-control -f collectors/deploy/server/control-relay.yml)
# compose reads .env from the FIRST -f file's folder (collectors/deploy/server), not the repo root, so hand it the root
# .env explicitly: WRITE_MODE and FR24_RECOVERY_ENABLED (ADS-B "FR24 flight recovery", M3 sets it true) live there
[ -f "$REPO/.env" ] && CONTROL=("${DC[@]}" -p fc-control --env-file "$REPO/.env" -f collectors/deploy/server/control-relay.yml)
DIODE=("${DC[@]}" -p fc-adsb-diode -f processing/adsb/adsb-diode.yml)
PREPROC=("${DC[@]}" -p fc-preproc -f collectors/deploy/server/preproc.yml)
TILES=("${DC[@]}" -p fc-tiles -f collectors/deploy/server/tiles.yml)
NIGHT=("${DC[@]}" -p fc-nightlight --env-file "$ROOT/nightlight/nl.env" -f collectors/deploy/server/nightlight.yml)
# the real NAS (read-only) instead of the local copy, when nl.env names the volume (nightlight.nas.yml)
grep -qs '^NL_NAS_VOLUME=.' "$ROOT/nightlight/nl.env" && NIGHT+=(-f collectors/deploy/server/nightlight.nas.yml)
WEATHER=("${DC[@]}" -p fc-weather -f collectors/deploy/server/weather/weather.yml)
EVG=("${DC[@]}" -p fc-evg -f processing/evg/evg.yml)
FACTCHECK=("${DC[@]}" -p fc-factcheck -f collectors/deploy/server/factcheck.yml)
EGRESS=("${DC[@]}" -p fortress-egress -f infra/egress/docker-compose.yml)
FORWARD=("${DC[@]}" -p fc-imagery-forward -f apps/geoint/forwarder.yml)
DBGATE=("${DC[@]}" -p fc-dbgate -f collectors/deploy/server/db-gateway.yml)   # :15432 -> landing-pg; the processing jobs reach the DB through it (processing.env PGHOST)
GI_SRC=${GEOINT_SRC:-$ROOT/geoint}; GI_LOCAL=${GEOINT_LOCAL:-$ROOT/geoint-local}   # GeoInt code + settings/data (apps/geoint/gi.sh)
GI=(env SRC="$GI_SRC" LOCAL="$GI_LOCAL" sh apps/geoint/gi.sh)
ALL=(net landing egress crawlers app wire dbgate relays processing preproc gtm tiles nightlight geoint forward weather)
# REMOTE-DB MODE (a second server that only READS Chaisvr's landing DB through its gateway, fc-dbgate on :15432):
# set LANDING_REMOTE=<host>:<port> in the root .env (and LINKS 5432=<host>:<port>). Then only the reading parts run
# here; landing, crawlers and everything that writes the DB stay on the crawler host and are refused.
LANDING_REMOTE=${LANDING_REMOTE:-$(sed -n 's/^LANDING_REMOTE=//p' .env 2>/dev/null | head -1)}
REMOTE_OK=" app preproc tiles evg factcheck "
if [ -n "$LANDING_REMOTE" ]; then
  export INDEXER_PGHOST=${LANDING_REMOTE%:*} INDEXER_PGPORT=${LANDING_REMOTE##*:}
  ALL=(app preproc tiles)
fi

say() { printf '\n== %s\n' "$*"; }
need() { [ -e "$1" ] || { echo "missing: $1 ($2)"; exit 2; }; }
connect() {  # network container [extra docker network connect args]
  local net=$1 c=$2; shift 2
  docker inspect -f '{{json .NetworkSettings.Networks}}' "$c" | grep -q "\"$net\"" || "${RUN[@]}" docker network connect "$@" "$net" "$c"
}

up_part() {
  if [ -n "$LANDING_REMOTE" ] && [[ "$REMOTE_OK" != *" $1 "* ]]; then
    echo "$1: not on this server (remote-DB mode, database at $LANDING_REMOTE; that part runs on the crawler host)"; return 0; fi
  case $1 in
    net)
      docker network inspect fc-processing >/dev/null 2>&1 ||
        "${RUN[@]}" docker network create --internal --subnet 172.32.0.0/24 fc-processing >/dev/null
      echo "fc-processing: internal, 172.32.0.0/24" ;;
    landing)
      need .env "root .env, from env_split.py"; need collectors/deploy/secrets-landing/landing-admin.pw "env_split.py"
      "${SHADOW[@]}" --profile crawler up -d landing-pg shadow-mail ;;
    egress)  "${EGRESS[@]}" up -d ;;
    crawlers)
      need "$ROOT/social-live-copy/social_media" "copy the folder from the old server (deploy/copy_folders.sh)"
      need "$ROOT/news-live-copy" "copy the folder from the old server (deploy/copy_folders.sh)"
      "${SHADOW[@]}" --profile crawler --profile crawler-browsers up -d ;;
    app)     "${SHADOW[@]}" --profile app up -d backend frontend links ;;
    wire)
      connect fc-shadow_lan fc-shadow-landing-pg-1
      connect fc-processing fc-shadow-landing-pg-1 --ip 172.32.0.2 --alias landing-pg
      connect fc-processing fc-shadow-shadow-mail-1 --alias shadow-mail
      echo "landing-pg: crawler + transfer + lan + fc-processing; shadow-mail: + fc-processing"
      lan_rule
      # a fresh server has no `preproc` role yet (fresh_db_roles.sh creates it, only when missing, then runs processing_open.sh)
      if [ "${DRY_RUN:-0}" = 1 ]; then echo "[dry-run] deploy/fresh_db_roles.sh + processing_open.sh (roles and read grants on the landing DBs)"
      elif [ -f collectors/deploy/secrets-landing/preproc.env ]; then bash deploy/fresh_db_roles.sh
      else bash collectors/deploy/compose/landing/processing_open.sh; fi ;;
    dbgate)  need collectors/deploy/server/db-gateway.yml "repo"; "${DBGATE[@]}" up -d ;;
    relays)  "${CONTROL[@]}" up -d relay relay-adsb ;;
    processing)
      need processing/adsb/adsb-consumer.env "env_split.py"
      "${DIODE[@]}" up -d
      [ -z "$LANDING_REMOTE" ] && "${RUN[@]}" bash collectors/deploy/compose/landing/processing_open.sh || true ;;
    preproc)
      "${PREPROC[@]}" up -d --wait app-os
      "${PREPROC[@]}" run --rm index-init || echo "index-init: index already there (ok)"
      "${PREPROC[@]}" up -d indexer
      "${RUN[@]}" bash collectors/deploy/server/app_os_reader.sh   # read-only app_reader for the chats -> backend/.env (needs LINKS 9200=app-os:9200)
      [ -z "$LANDING_REMOTE" ] && "${RUN[@]}" bash collectors/deploy/compose/landing/processing_open.sh || true ;;
    gtm)
      local g=$ROOT/GDELT_Topic_Metrics_Pipeline
      need "$g/gtm.sh" "copy the folder from the old server"
      if [ "${DRY_RUN:-0}" = 1 ]; then
        if [ -x "$g/.venv/bin/python" ]; then (cd "$g" && ./gtm.sh supervisor status 2>&1 | head -3)
        else echo "[dry-run] python3 -m venv $g/.venv + pip install requirements-pipeline.txt requirements-classify.txt, then gtm.sh doctor / supervisor start"; fi
        return
      fi
      if [ ! -x "$g/.venv/bin/python" ]; then
        (cd "$g" && python3 -m venv .venv && .venv/bin/pip install -q -r requirements-pipeline.txt -r requirements-classify.txt)
      fi
      (cd "$g" && ./gtm.sh doctor | tail -5 && { ./gtm.sh supervisor status >/dev/null 2>&1 && ./gtm.sh supervisor status | head -3 || ./gtm.sh supervisor start; }) ;;
    tiles)      need "$TILES_DIR" "copy the tiles folder"
                if ! docker volume inspect fc-nas-medsat-ro >/dev/null 2>&1; then
                  echo "tiles: SKIPPED - the read-only NAS volume fc-nas-medsat-ro does not exist on this host."
                  echo "       Create it once (NAS user/password file from the team, chmod 600):"
                  echo "       python3 collectors/deploy/server/make_nas_volume.py <nas.env> fc-nas-medsat-ro"
                  echo "       then: bash deploy/stack.sh up tiles. Until then the app's map has no base tiles."
                  return 0
                fi
                "${TILES[@]}" up -d ;;
    nightlight) need "$ROOT/nightlight/nl.env" "env_split.py"; "${NIGHT[@]}" up -d ;;
    geoint)     need "$GI_SRC/docker-compose.yml" "copy the geoint folder from the old server (move_data.sh folders)"
                need "$GI_LOCAL/geoint.env" "env_split.py (or apps/geoint/make_geoint_env.sh)"
                if ! docker volume inspect fc-nas-medsat-ro >/dev/null 2>&1; then
                  echo "geoint: SKIPPED - needs the read-only NAS volume fc-nas-medsat-ro (see tiles)"; return 0; fi
                if [ "${DRY_RUN:-0}" = 1 ]; then echo "[dry-run] sh apps/geoint/gi.sh up -d"; return; fi
                "${GI[@]}" up -d ;;   # also joins the GeoInt backend to fc-shadow_app-internal
    forward)    need "$GI_LOCAL/geoint.env" "env_split.py"
                if [ "${DRY_RUN:-0}" = 1 ]; then echo "[dry-run] make_forwarder_role.sh + forwarder up"; return; fi
                GEOINT_ENV="$GI_LOCAL/geoint.env" sh apps/geoint/make_forwarder_role.sh   # idempotent: keeps the existing account, re-syncs the GeoInt token
                "${FORWARD[@]}" up -d ;;
    scheduler)  if [ "${DRY_RUN:-0}" = 1 ]; then echo "[dry-run] bash fortress.sh processing up"; return; fi
                bash fortress.sh processing up ;;
    weather)    need "$WEATHER_SRC" "copy the weather folder"; "${WEATHER[@]}" up -d ;;
    factcheck)   # Fake News & Propaganda engine (app zone). Not in ALL: start it by name. See factcheck.yml (one writer of labels)
      if [ -z "$LANDING_REMOTE" ]; then "${RUN[@]}" bash apps/factcheck/make_factcheck_role.sh; fi
      need collectors/deploy/secrets-landing/factcheck.env "make_factcheck_role.sh on the crawler host (copy it here in remote-DB mode)"
      "${FACTCHECK[@]}" up -d --wait evidence-desk-semantic
      "${FACTCHECK[@]}" up -d evidence-desk
      grep -q '^APP_FACTCHECK_UPSTREAM=http://evidence-desk:8767' .env 2>/dev/null ||
        echo "factcheck: set APP_FACTCHECK_UPSTREAM=http://evidence-desk:8767 in .env and run: bash deploy/stack.sh up app" ;;
    evg)
      need processing/evg/evg.env "env_split.py"
      "${RUN[@]}" bash processing/evg/make_proc_evg_role.sh
      "${EVG[@]}" --profile migrate run --rm evg-migrate
      "${EVG[@]}" --profile gpu up -d evg-worker
      "${RUN[@]}" bash collectors/deploy/compose/landing/processing_open.sh ;;
    *) echo "unknown part: $1"; exit 2 ;;
  esac
}

down_part() {
  case $1 in
    net|wire) ;;
    landing)    "${SHADOW[@]}" --profile crawler stop landing-pg shadow-mail ;;
    egress)     "${EGRESS[@]}" down ;;
    crawlers)   "${SHADOW[@]}" --profile crawler --profile crawler-browsers stop acled adsb botasaurus cloakbrowser factcheck imagery imagery-relay news social ;;
    app)        "${SHADOW[@]}" --profile app stop backend frontend links ;;
    dbgate)     "${DBGATE[@]}" down ;;
    relays)     "${CONTROL[@]}" down ;;
    processing) "${DIODE[@]}" down ;;
    preproc)    "${PREPROC[@]}" down ;;
    gtm)        (cd "$ROOT/GDELT_Topic_Metrics_Pipeline" && ./gtm.sh supervisor stop) ;;
    tiles)      "${TILES[@]}" down ;;
    nightlight) "${NIGHT[@]}" down ;;
    weather)    "${WEATHER[@]}" down ;;
    geoint)     "${GI[@]}" down ;;
    forward)    "${FORWARD[@]}" down ;;
    scheduler)  bash fortress.sh processing down ;;
    evg)        "${EVG[@]}" --profile gpu down ;;
    factcheck)  "${FACTCHECK[@]}" down ;;
    *) echo "unknown part: $1"; exit 2 ;;
  esac
}

lan_rule() {  # the app (via links), the indexer and the GTM pipeline reach landing-pg over the lan network, whose address
             # range Docker picks per server; make sure pg_hba allows THIS server's range (our own DB only)
  local lan u; lan=$(docker network inspect fc-shadow_lan -f '{{range .IPAM.Config}}{{.Subnet}}{{end}}')
  u=$(docker exec fc-shadow-landing-pg-1 printenv POSTGRES_USER)
  if docker exec fc-shadow-landing-pg-1 grep -q "app_service $lan " /var/lib/postgresql/18/docker/pg_hba.conf; then
    echo "pg_hba: lan $lan already allowed"; return; fi
  local hba=/var/lib/postgresql/18/docker/pg_hba.conf rej='/^host *all *all *0.0.0.0\/0 *reject/'
  "${RUN[@]}" docker exec fc-shadow-landing-pg-1 sed -i "${rej}i host  landing_news,landing_social,landing_flight app_puller,app_controller,app_service $lan scram-sha-256" $hba
  "${RUN[@]}" docker exec fc-shadow-landing-pg-1 sed -i "${rej}i host  landing_news preproc $lan scram-sha-256" $hba
  "${RUN[@]}" docker exec fc-shadow-landing-pg-1 psql -U "$u" -d postgres -Atc "select pg_reload_conf()" >/dev/null
  echo "pg_hba: added lan $lan for app_service + preproc"
}

growing() {  # every landing DB: rows written in the last 60 s (from pg_stat, read-only)
  local u q; u=$(docker exec fc-shadow-landing-pg-1 printenv POSTGRES_USER)
  q="select coalesce(sum(n_tup_ins+n_tup_upd),0) from pg_stat_user_tables"
  local dbs; dbs=$(docker exec fc-shadow-landing-pg-1 psql -U "$u" -d postgres -Atc "select datname from pg_database where datname like 'landing_%' order by 1")
  declare -A a
  for d in $dbs; do a[$d]=$(docker exec fc-shadow-landing-pg-1 psql -U "$u" -d "$d" -Atc "$q"); done
  echo "  (waiting 60 s to compare)"; sleep 60
  for d in $dbs; do
    local b; b=$(docker exec fc-shadow-landing-pg-1 psql -U "$u" -d "$d" -Atc "$q")
    printf '  %-22s %8s rows written in 60 s  %s\n' "$d" "$((b - a[$d]))" "$([ $((b - a[$d])) -gt 0 ] && echo OK || echo 'quiet (normal for slow lanes: imagery, factcheck)')"
  done
}

cmd=${1:-help}; shift || true
parts=("$@")
case $cmd in
  up)     [ ${#parts[@]} = 0 ] && parts=("${ALL[@]}"); for p in "${parts[@]}"; do say "up: $p"; up_part "$p"; done ;;
  down)   [ ${#parts[@]} = 0 ] && parts=(evg weather forward geoint nightlight tiles gtm preproc processing relays dbgate app crawlers egress landing)
          for p in "${parts[@]}"; do say "down: $p"; down_part "$p"; done ;;
  status) docker ps --format '{{.Label "com.docker.compose.project"}}|{{.Names}}|{{.Status}}' | grep -E '^(fc-|fortress-egress)' | sort | column -t -s'|'
          (cd "$ROOT/GDELT_Topic_Metrics_Pipeline" 2>/dev/null && ./gtm.sh supervisor status 2>/dev/null | head -2) || true ;;
  verify) say "app isolation"; bash collectors/deploy/server/check_app_isolation.sh || true
          if [ -n "$LANDING_REMOTE" ]; then
            say "remote landing DB $LANDING_REMOTE (read through links)"
            docker exec fc-shadow-backend-1 python -c "import socket; socket.create_connection(('links',5432),5); print('  links:5432 -> $LANDING_REMOTE reachable')" || echo "  NOT reachable"
            say "indexer"; docker logs --tail 3 fc-preproc-indexer-1 2>&1 | sed 's/^/  /'
            exit 0
          fi
          say "who can reach the internet"; bash collectors/deploy/server/internet_proof.sh "$ROOT/internet-proof.html" | tail -25 || true
          say "is every database growing"; growing ;;
  *) sed -n '2,30p' "$0" ;;
esac
