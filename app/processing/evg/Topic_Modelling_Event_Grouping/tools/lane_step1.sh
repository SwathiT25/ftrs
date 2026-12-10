#!/bin/bash
# Entity step 1: cheap inference fixes (sliding window, co-actor list split, actor cap 5) on v1 (production model) and v2+role. Inference only; writes store/ext_eval_s1_*.json.
cd "$(dirname "$0")/.."; source tools/guard.sh
stamp() { echo "[lane_step1 $(date +%H:%M:%S)] $*"; }
ev() { tag=$1; shift; wait_ok gpu 9; stamp "eval $tag"; .venv/bin/python ext/eval_frames.py --tag $tag --heldout "$@" > logs/s1_$tag.log 2>&1 || stamp "FAILED $tag"; }
V1="--gliner store/ext_gliner/final --no-role"
V2="--gliner store/ext_gliner_v2/final --role-path store/ext_role_cand --th {\"th_i\":0.3,\"th_t\":0.4,\"th_link\":0.7}"
ev s1_v1_base  $V1
ev s1_v1_win   $V1 --window 380,280
ev s1_v1_split $V1 --split-lists
ev s1_v1_cap5  $V1 --th {\"max_i\":5,\"max_t\":5}
ev s1_v1_all   $V1 --window 380,280 --split-lists --th {\"max_i\":5,\"max_t\":5}
ev s1_v2_base  $V2
ev s1_v2_win   $V2 --window 380,280
ev s1_v2_all   $V2 --window 380,280 --split-lists
stamp "lane done"
