#!/bin/bash
cd "$(dirname "$0")/.."; source tools/guard.sh
stamp() { echo "[lane_step1b $(date +%H:%M:%S)] $*"; }
ev() { tag=$1; shift; wait_ok gpu 9; stamp "eval $tag"; .venv/bin/python ext/eval_frames.py --tag $tag --heldout "$@" > logs/s1_$tag.log 2>&1 || stamp "FAILED $tag"; }
CAP='{"max_i":5,"max_t":5}'
ev s1_v1_cap5 --gliner store/ext_gliner/final --no-role --th "$CAP"
ev s1_v1_all  --gliner store/ext_gliner/final --no-role --window 380,280 --split-lists --th "$CAP"
ev s1_v2_cap5 --gliner store/ext_gliner_v2/final --role-path store/ext_role_cand --th '{"th_i":0.3,"th_t":0.4,"th_link":0.7,"max_i":5,"max_t":5}'
stamp "lane done"
