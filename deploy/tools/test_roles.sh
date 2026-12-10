#!/usr/bin/env bash
cd /var/opt/fortress/teamrepo; S=collectors/deploy/secrets-landing
v(){ grep -m1 "^$2=" "$1" 2>/dev/null | cut -d= -f2- | tr -d '\r'; }
t(){ r=$(docker run --rm -e PGPASSWORD="$3" postgres:16-alpine psql "host=192.168.200.15 port=15432 dbname=$2 user=$1 connect_timeout=5" -Atc "select 'OK'" 2>&1 | tail -1)
     printf '%-18s %-16s %s\n' "$1" "$2" "$r"; }
t "$(v $S/news-db.env PGUSER)"       "$(v $S/news-db.env PGDATABASE)"       "$(v $S/news-db.env PGPASSWORD)"
t "$(v $S/social-db.env DB_USER)"    "$(v $S/social-db.env DB_NAME)"        "$(v $S/social-db.env DB_PASSWORD)"
t "$(v $S/imagery-relay.env PGUSER)" "$(v $S/imagery-relay.env PGDATABASE)" "$(v $S/imagery-relay.env PGPASSWORD)"
t collector_adsb landing_flight "$(v $S/adsb-db.env PGPASSWORD)"
t "$(v $S/preproc.env PREPROC_USER)" landing_news "$(v $S/preproc.env PREPROC_PASSWORD)"
t proc_adsb      landing_flight "$(tr -d '\r\n' < processing/adsb/.proc_adsb.pw)"
t app_controller landing_news   "$(v $S/landing-pg.env LANE_PW_app_controller)"
