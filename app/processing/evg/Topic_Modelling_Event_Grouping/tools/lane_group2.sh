#!/bin/bash
# Grouping lane 2: cross-validation with Claude-adjusted labels (train and test), then one final model on all pairs. New paths only.
cd "$(dirname "$0")/.."; source tools/guard.sh
wait_ok gpu 14; echo "[lane_group2 $(date +%H:%M)] start"
THREADS=2 .venv/bin/python group/cv_pair.py --folds 5 --epochs 2 --ctx 700 --maxlen 512 --real-rep 3 --label-file store/grp_labels_claude_adjusted.parquet --tag cv_adj --final-out store/grp_pair_ce_v2 > logs/grp_cv_adj.log 2>&1
echo "[lane_group2 $(date +%H:%M)] done"
