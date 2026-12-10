#!/usr/bin/env bash
# read-only health check: containers, recent errors, rows arriving in Chaisvr's DB
cd /var/opt/fortress/teamrepo; S=collectors/deploy/secrets-landing
v(){ grep -m1 "^$2=" "$1" 2>/dev/null | cut -d= -f2- | tr -d '\r'; }
q(){ docker run --rm --network crawler -e PGPASSWORD="$3" postgres:16-alpine \
     psql "host=landing-pg port=5432 dbname=$2 user=$1 connect_timeout=5" -Atc \
     "select coalesce(sum(n_tup_ins),0) from pg_stat_user_tables" 2>&1 | tail -1; }

echo "########## containers: status, restarts, errors in the last 10 min"
for n in fc-shadow-news-1 fc-shadow-social-1 fc-shadow-adsb-1 fc-shadow-imagery-1 fc-shadow-imagery-relay-1 \
         fc-shadow-acled-1 fc-shadow-factcheck-1 fc-shadow-botasaurus-1 fc-shadow-cloakbrowser-1 \
         fc-control-relay-1 fc-control-relay-adsb-1 fc-adsb-diode-adsb-diode-1 fc-adsb-diode-adsb-consumer-1 \
         fc-processing-translate fc-preproc-indexer-1 fc-factcheck-evidence-desk-1 fc-weather-weather-scheduler-1; do
  st=$(docker inspect -f '{{.State.Status}} restarts={{.RestartCount}}' $n 2>/dev/null || echo MISSING)
  er=$(docker logs --since 10m $n 2>&1 | grep -ciE 'error|traceback|exception|denied|refused')
  printf '\n== %-32s %-24s errors(10m)=%s\n' "$n" "$st" "$er"
  docker logs --since 10m --tail 3 $n 2>&1 | grep -vi keysym | cut -c1-180
done

echo; echo "########## rows inserted into Chaisvr's DB (counter since its last restart)"
printf '%s  news=%s  social=%s  flight=%s  imagery=%s\n' "$(date +%T)" \
 "$(q "$(v $S/news-db.env PGUSER)"        landing_news    "$(v $S/news-db.env PGPASSWORD)")" \
 "$(q "$(v $S/social-db.env DB_USER)"     landing_social  "$(v $S/social-db.env DB_PASSWORD)")" \
 "$(q collector_adsb                      landing_flight  "$(v $S/adsb-db.env PGPASSWORD)")" \
 "$(q "$(v $S/imagery-relay.env PGUSER)"  landing_imagery "$(v $S/imagery-relay.env PGPASSWORD)")"

echo; echo "########## OpenSearch: documents indexed so far"
docker exec fc-preproc-app-os-1 sh -c 'curl -sk -u "admin:$OPENSEARCH_INITIAL_ADMIN_PASSWORD" "https://localhost:9200/_cat/indices?h=index,docs.count"' 2>/dev/null | grep -vE '^\.|^ *$'
