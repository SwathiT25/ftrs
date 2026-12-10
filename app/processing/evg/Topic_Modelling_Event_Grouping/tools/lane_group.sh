#!/bin/bash
# Grouping CV variant (longer text, real pairs x3), strictly AFTER the entity lanes so it cannot collide on the GPU (it OOM'd once when GLiNER training started between folds).
cd "$(dirname "$0")/.."; source tools/guard.sh
while pgrep -f "[t]ools/lane_entities2.sh" >/dev/null || pgrep -f "[t]ools/lane_entities.sh" >/dev/null; do sleep 30; done
wait_ok gpu 14; echo "[lane_group $(date +%H:%M)] start"
.venv/bin/python group/cv_pair.py --folds 5 --epochs 2 --ctx 700 --maxlen 512 --real-rep 3 --tag cv_ctx700_r3 > logs/grp_cv3.log 2>&1; echo "[lane_group $(date +%H:%M)] done"
