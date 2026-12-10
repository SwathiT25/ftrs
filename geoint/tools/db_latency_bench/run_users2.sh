#!/bin/bash
# Second part of the users test: the levels that did not fit in one client container (each level in its own container, exit code and OOM recorded) and the multi-process load
# generator for the networked engines (one Python process is not what should limit a database server).   usage: run_users2.sh <work dir>
set -u
S=${1:?work dir}; B=$(cd "$(dirname "$0")" && pwd); R=$S/results; IMG=geoint-backend:test
one() { local name=$1 target=$2; shift 2   # name target -- python args
  ( while true; do docker stats --no-stream --format '{{.CPUPerc}},{{.MemUsage}}' $target 2>/dev/null | sed "s/^/$(date +%s),/"; sleep 2; done ) > $R/stats_$name.csv &
  local sp=$!
  docker run --name geoint-bench-run-$name --network geoint-bench-net --cpus 8 --memory 24g --user $(id -u):$(id -g) -e HOME=/b/home -e PYTHONPATH=/bench -e BENCH_OUT=/b/results \
     -v $B:/bench:ro -v $S:/b --entrypoint python $IMG "$@"
  echo "[$name] exit=$(docker inspect geoint-bench-run-$name --format '{{.State.ExitCode}} oom={{.State.OOMKilled}}')"
  docker rm geoint-bench-run-$name >/dev/null; kill $sp 2>/dev/null; wait $sp 2>/dev/null
}
one duck_spatial_users_gis_400 geoint-bench-run-duck_spatial_users_gis_400 /bench/bench.py duck_spatial users --mix gis --users 400 --seconds 60 --think 3 --tag _400
one duck_spatial_users_gis_800 geoint-bench-run-duck_spatial_users_gis_800 /bench/bench.py duck_spatial users --mix gis --users 800 --seconds 60 --think 3 --tag _800
one postgis_users_gis_800 geoint-bench-postgis /bench/bench.py postgis users --mix gis --users 800 --seconds 60 --think 3 --tag _800
for e in postgis shakti; do for n in 200 400 800; do
  one ${e}_multi_$n geoint-bench-$e /bench/users_multi.py $e $n 45 3 4 64 gis /b/results/${e}__usersmulti_gis_$n.json
done; done
echo USERS2_DONE > $R/users2.done
