#!/bin/bash
# Gemma lane: after the p1x2 relabel finishes, verify the uncertain (1-vote) actors on the train items (<=4 concurrent, pauses on gemma_pressure).
cd "$(dirname "$0")/.."; source tools/guard.sh
until [ -f store/teacher_g6_frames.parquet ]; do sleep 30; done
wait_ok gemma; echo "[lane_gemma $(date +%H:%M)] G9 verify start"
.venv/bin/python teacher/g9_verify.py label --conc 4 > logs/lane_g9_label.log 2>&1; echo "[lane_gemma $(date +%H:%M)] G9 done: $(grep 'G9 labelled' logs/lane_g9_label.log)"
