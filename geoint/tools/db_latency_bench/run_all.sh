#!/bin/bash
# Orchestrates the whole benchmark. Every engine is exercised ALONE (the others idle), in a client container on the same Docker network (no host-loopback proxy in the path),
# while `docker stats` of the engine's own container is sampled every 2 s.   usage: run_all.sh <scratch dir with export/, samples.json, *.duckdb>
set -u
S=${1:?scratch dir}; B=$(cd "$(dirname "$0")" && pwd); R=$S/results; mkdir -p $R
IMG=geoint-backend:test
client() { # engine phase [args]  -> runs bench.py in a throwaway client container (8 CPUs, 16 GB), with docker stats of the serving container sampled alongside
  local eng=$1; shift; local phase=$1; local target
  case $eng in duck_*) target=geoint-bench-client-$eng;; shakti) target=geoint-bench-shakti;; postgis) target=geoint-bench-postgis;; gs_shakti|gs_postgis) target=geoint-bench-geoserver;; esac
  ( while true; do docker stats --no-stream --format '{{.CPUPerc}},{{.MemUsage}}' $target 2>/dev/null | sed "s/^/$(date +%s),/"; sleep 2; done ) > $R/stats_${eng}_${phase}_$$.csv &
  local sp=$!
  docker run --rm --name geoint-bench-client-$eng --network geoint-bench-net --cpus 8 --memory 16g --user $(id -u):$(id -g) -e HOME=/b/home -e PYTHONPATH=/bench -e BENCH_OUT=/b/results \
     -v $B:/bench:ro -v $S:/b --entrypoint python $IMG /bench/bench.py $eng "$@"
  kill $sp 2>/dev/null; wait $sp 2>/dev/null
  mv $R/stats_${eng}_${phase}_$$.csv $R/stats_${eng}_${phase}$(echo "$@" | grep -o -- '--mix [a-z]*' | tr -d ' -').csv 2>/dev/null
}
$B/pg_settings.sh on; docker restart geoint-bench-shakti geoint-bench-postgis geoint-bench-geoserver >/dev/null; sleep 40
ENGINES=${ENGINES:-"duck_asis duck_spatial shakti postgis gs_shakti gs_postgis"}
for e in $ENGINES; do client $e check; done
for e in $ENGINES; do case $e in duck_asis) REPS=1;; *) REPS=3;; esac; client $e single --reps $REPS; done   # the as-is DuckDB parses every stored polygon per window query: 1 pass (40-80 requests per bucket) is plenty
for e in $ENGINES; do client $e conc --mix gis --clients 1,4,16,64 --seconds 20; done
for e in duck_asis duck_spatial shakti postgis; do client $e conc --mix app --clients 1,4,16,64 --seconds 20; done
for e in duck_asis duck_spatial shakti postgis; do client $e write; done
for e in duck_spatial shakti postgis; do client $e explain; done
# the same single-row commits with synchronous_commit=off on the two PostgreSQL engines (ShaktiDB ships with it off; DuckDB has no such mode)
$B/pg_settings.sh off; docker restart geoint-bench-shakti geoint-bench-postgis >/dev/null; sleep 25
for e in shakti postgis; do client $e write --tag _syncoff; done
$B/pg_settings.sh on; docker restart geoint-bench-shakti geoint-bench-postgis >/dev/null; sleep 25
echo ALL_DONE > $R/all.done
