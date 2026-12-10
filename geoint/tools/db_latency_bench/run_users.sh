#!/bin/bash
# The "many real users" part of the benchmark: N virtual users with think time, every engine alone, docker stats of the serving container sampled alongside.
# usage: run_users.sh <work dir with samples.json, *.duckdb, results/>      (about 45 minutes)
set -u
S=${1:?work dir}; B=$(cd "$(dirname "$0")" && pwd); R=$S/results; mkdir -p $R
IMG=geoint-backend:test
client() { local eng=$1; shift; local phase=$1 target
  case $eng in duck_*) target=geoint-bench-client-$eng;; shakti) target=geoint-bench-shakti;; postgis) target=geoint-bench-postgis;; gs_*) target=geoint-bench-geoserver;; esac
  ( while true; do docker stats --no-stream --format '{{.CPUPerc}},{{.MemUsage}}' $target 2>/dev/null | sed "s/^/$(date +%s),/"; sleep 2; done ) > $R/stats_${eng}_users_$$.csv &
  local sp=$!
  docker run --rm --name geoint-bench-client-$eng --network geoint-bench-net --cpus 8 --memory 16g --user $(id -u):$(id -g) -e HOME=/b/home -e PYTHONPATH=/bench -e BENCH_OUT=/b/results \
     -e BENCH_DB=${BENCH_DB:-bench} -e DUCK_SPATIAL=${DUCK_SPATIAL:-/b/duck_spatial.duckdb} -v $B:/bench:ro -v $S:/b --entrypoint python $IMG /bench/bench.py $eng "$@"
  kill $sp 2>/dev/null; wait $sp 2>/dev/null
  mv $R/stats_${eng}_users_$$.csv $R/stats_${eng}_users$(echo "$@" | grep -o -- '--tag [_a-z0-9]*' | sed 's/--tag //')$(echo "$@" | grep -o -- '--mix [a-z]*' | tr -d ' -').csv 2>/dev/null
}
for e in duck_spatial shakti postgis gs_shakti gs_postgis duck_asis; do client $e users --mix gis --users 50,100,200,400 --seconds 60 --think 3; done
for e in duck_spatial shakti postgis; do client $e users --mix gis --users 800 --seconds 60 --think 3 --tag _800; done
for e in duck_spatial shakti postgis duck_asis; do client $e users --mix app --users 100,200,400 --seconds 45 --think 3; done
echo USERS_DONE > $R/users.done
