#!/bin/bash
# Step 3b ablation: build each mix, train GLiNER for a fixed 2000 steps from the same base, evaluate the full pipeline on dev (+ held-out).
# usage: tools/run_ablation.sh A C D B
cd "$(dirname "$0")/.."
for m in "$@"; do
  tag=$(echo "$m" | tr ':,' '__')
  [ -f store/ext_train_mix${tag}.jsonl ] || .venv/bin/python data/public_frames.py --mix "$m" > logs/abl_build_${tag}.log 2>&1 || { echo "build $m failed"; continue; }
  [ -f store/ext_abl/${tag}/final/pytorch_model.bin ] || .venv/bin/python ext/train_frame.py --data store/ext_train_mix${tag}.jsonl --out store/ext_abl/${tag} --max-steps 2000 > logs/abl_train_${tag}.log 2>&1 || { echo "train $m failed"; continue; }
  .venv/bin/python ext/eval_frames.py --tag abl_${tag} --gliner store/ext_abl/${tag}/final --heldout > logs/abl_eval_${tag}.log 2>&1
  echo "done $m $(date +%T)"
done
