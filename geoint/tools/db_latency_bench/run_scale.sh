#!/bin/bash
# Same tests on 10x more polygons (1,135,810). usage: run_scale.sh <work dir>
set -u
S=${1:?work dir}; B=$(cd "$(dirname "$0")" && pwd); R=$S/results; IMG=geoint-backend:test
go() { local name=$1; shift; docker run --rm --network geoint-bench-net --cpus 8 --memory 60g --user $(id -u):$(id -g) -e HOME=/b/home -e PYTHONPATH=/bench -e BENCH_OUT=/b/results \
   -e BENCH_DB=bench10 -e DUCK_SPATIAL=/b/duck_spatial_x10.duckdb -v $B:/bench:ro -v $S:/b --entrypoint python $IMG "$@"; }
for e in duck_spatial postgis shakti; do go x /bench/bench.py $e single --reps 1 --tag _x10 2>&1 | tail -2; done
go x /bench/bench.py duck_spatial users --mix gis --users 200 --seconds 45 --think 3 --tag _x10
for e in postgis shakti; do go x /bench/users_multi.py $e 200 45 3 4 64 gis /b/results/${e}__usersmulti_gis_200_x10.json; done
echo SCALE_DONE > $R/scale.done
