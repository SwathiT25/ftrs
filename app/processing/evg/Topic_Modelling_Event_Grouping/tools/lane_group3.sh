#!/bin/bash
# Grouping lane 3: same CV as lane 2 (Claude-adjusted labels) PLUS 5,000 human-curated WCEP pairs as extra train-only data. Starts after lane 2.
cd "$(dirname "$0")/.."; source tools/guard.sh
while pgrep -f "[t]ools/lane_group2.sh" >/dev/null; do sleep 30; done
wait_ok gpu 14; echo "[lane_group3 $(date +%H:%M)] start"
THREADS=2 .venv/bin/python group/cv_pair.py --folds 5 --epochs 2 --ctx 700 --maxlen 512 --real-rep 3 --label-file store/grp_labels_claude_adjusted.parquet --extra-pairs store/wcep_pairs_train.parquet --extra-n 5000 --tag cv_adj_wcep --final-out store/grp_pair_ce_v2_wcep > logs/grp_cv_adj_wcep.log 2>&1
echo "[lane_group3 $(date +%H:%M)] done"
