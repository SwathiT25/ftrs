#!/usr/bin/env bash
# Economic Boom (Asia) full pipeline. Usage:
#   ./run_all.sh                 all 160 tiles x 7 years
#   ./run_all.sh test            quick check on 2 tiles (Delhi + Pearl River Delta) into a throw-away folder
# Quick re-runs of single steps (no full pipeline):
#   02_trend.py                  upgrades old 7-band trend tiles to 9 bands (adds capped slope + newly_lit), no re-computation of Mann-Kendall
#   01_preprocess.py --flare-only   only flare masks + flare_report.csv, clean tiles untouched
#   03_classify_aggregate.py --rank-only   only the region ranking (region_ranking.csv, top-20 lists)
#   05_web_tiles.py --layers trend,flare_removed   only some tile layers
set -euo pipefail
cd "$(dirname "$0")"
PY="${EB_PYTHON:-../../common_venv/bin/python}"
W="${EB_WORKERS:-12}"
EXTRA=""
if [ "${1:-}" = "test" ]; then
  export EB_WORK_DIR="${EB_WORK_DIR:-/tmp/eb_test/work}" EB_WEB_DIR="${EB_WEB_DIR:-/tmp/eb_test/web}"
  EXTRA="--tiles h25v06,h29v06"; echo "TEST MODE -> $EB_WORK_DIR , $EB_WEB_DIR"
fi
$PY 00_boundaries.py       --workers "$W" $EXTRA
$PY 01_preprocess.py       --workers "$W" $EXTRA
$PY 02_trend.py            --workers "$W" $EXTRA
$PY 03_classify_aggregate.py --workers "$W" $EXTRA
$PY 04_figures.py
$PY 05_web_tiles.py        --workers "$W" $EXTRA
# Step 6 (optional): validation against population / GDP. Needs YOUR csv, e.g.  EB_VALIDATION_CSV=/path/pop_gdp.csv ./run_all.sh
if [ -n "${EB_VALIDATION_CSV:-}" ] && [ "${1:-}" != "test" ]; then $PY 06_validate.py --data "$EB_VALIDATION_CSV"; else echo "[skip] 06_validate.py (set EB_VALIDATION_CSV to run it)"; fi
echo; echo "DONE. Restart/refresh the UI and open the 'Economic Boom' tab."
