#!/usr/bin/env bash
# App host proof for the lead: the app reads only from the database (through `links`) and has no internet.
# Run on the app host after `docker compose --profile app up -d` (repo root).
# usage: bash deploy/server/check_app_isolation.sh [backend container] [db port on links]
set -u
B=${1:-$(docker ps --format "{{.Names}}" | grep -E "(fc-shadow|fortress-app)-backend-1" | head -1)}; DBPORT=${2:-5432}; pass=0; fail=0
[ -n "$B" ] || { echo "no backend container running (docker compose --profile app up -d)"; exit 2; }
ok()  { echo "  PASS  $*"; pass=$((pass+1)); }
bad() { echo "  FAIL  $*"; fail=$((fail+1)); }
try() { docker exec "$B" python -c "$1" >/dev/null 2>&1; }
web() { try "import urllib.request; urllib.request.urlopen('$1', timeout=6)"; }
tcp() { try "import socket; socket.create_connection(('$1', $2), 5)"; }

echo "== the app has NO internet (from the backend container)"
for u in https://www.google.com https://api.planespotters.net https://fr24api.flightradar24.com https://opensky-network.org; do
  if web "$u"; then bad "reached $u"; else ok "cannot reach $u"; fi
done
if tcp 1.1.1.1 443; then bad "raw TCP to 1.1.1.1:443 works"; else ok "no raw TCP to the internet (1.1.1.1:443)"; fi
echo "== the app reaches ONLY its database (through links)"
if tcp links "$DBPORT"; then ok "database reachable at links:$DBPORT (the crawler host's shared DB)"; else bad "database NOT reachable at links:$DBPORT"; fi
for F in $(docker ps --format "{{.Names}}" | grep -E "^fc-factcheck-evidence-desk(-semantic)?-1$"); do
  echo "== the Fake News engine has NO internet ($F)"
  case $F in
    *semantic*) probe=(python -c "import socket; socket.create_connection(('1.1.1.1', 443), 5)") ;;
    *) probe=(node -e "require('net').connect(443,'1.1.1.1').on('connect',()=>process.exit(0)).on('error',()=>process.exit(1));setTimeout(()=>process.exit(1),5000)") ;;
  esac
  if docker exec "$F" "${probe[@]}" >/dev/null 2>&1; then bad "$F: raw TCP to 1.1.1.1:443 works"; else ok "$F: no raw TCP to the internet (1.1.1.1:443)"; fi
done
echo "== the crawlers write that database (run on the crawler host to see it grow)"
echo "  docker exec fc-shadow-landing-pg-1 psql -U landing -d landing_flight -Atc \"select count(*), max(_collected_at) from flight_tracking_adsb.tactical_flight_history\""
echo "== isolation: $pass PASS, $fail FAIL"
[ "$fail" = 0 ]
