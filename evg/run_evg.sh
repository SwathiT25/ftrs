#!/usr/bin/env bash
# Run the EVG worker on this (client) server. Every trained model runs on the model server; Gemma on its own servers.
#   ./run_evg.sh                       -> the live tick (same arguments the production worker uses)
#   ./run_evg.sh --from 2026-12-10T09:00 --to 2026-12-10T09:30 --cap 25 --no-gemma    -> one slice (smoke test)
set -euo pipefail
HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
set -a; . "$HERE/env/evg.env"; set +a
TME="$HERE/Topic_Modelling_Event_Grouping"
export MODEL_BACKEND=remote T2_DEVICE=cpu EVG_SKIP_DISK_GUARD=1
export EVG_TME_DIR="$TME" NM_DIR="$HERE/_unused_nm" MMT_DIR="$HERE/_unused_mmt"
export NEWS_PIPE_DIR="$TME/vendor/pipe" TAXONOMY_JSON="$TME/data/taxonomy_v41.json" LEGACY_NPZ="$TME/data/legacy_meta.npz"
cd "$HERE/evg_worker"
[ $# -gt 0 ] || set -- --live --lanes gdelt,trusted,satp --cap gdelt=42,trusted=100 --gemma-conc 8 --stories-every-h 6
exec "${PYTHON:-python3}" -u tick.py "$@"
