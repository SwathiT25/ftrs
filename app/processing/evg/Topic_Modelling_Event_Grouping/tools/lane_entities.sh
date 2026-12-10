#!/bin/bash
# Entity lane (sequential, guarded): relabel done -> mix E (masked uncertain roles + DocEE) -> role data -> role verifier -> GLiNER v2 (2 epochs) -> eval vs v1.
# New output paths only: store/ext_train_mixE_docee.jsonl, store/ext_role_*, store/ext_role_cand, store/ext_gliner_v2, store/ext_eval_v2*.json
cd "$(dirname "$0")/.."; source tools/guard.sh
stamp() { echo "[lane_entities $(date +%H:%M:%S)] $*"; }
until [ -f store/teacher_g6_frames.parquet ]; do sleep 30; done; stamp "relabel parquet present"
MASK_UNCERTAIN=1 .venv/bin/python data/public_frames.py --mix E:docee > logs/lane_buildE.log 2>&1 || { stamp "build mix FAILED"; exit 1; }; stamp "mix built: $(tail -2 logs/lane_buildE.log | cut -c1-300)"
while pgrep -f "[g]roup/cv_pair.py" >/dev/null; do sleep 20; done          # grouping CV holds the GPU first
wait_ok gpu 10; stamp "role data"; .venv/bin/python ext/role_data.py --frames g6 > logs/lane_role_data.log 2>&1 || { stamp "role data FAILED"; exit 1; }
wait_ok gpu 10; stamp "role train"; .venv/bin/python ext/train_role.py --out store/ext_role_cand > logs/lane_role_train.log 2>&1 || stamp "role train FAILED (continuing without role verifier)"
wait_ok gpu 25; stamp "GLiNER v2 train"; .venv/bin/python ext/train_frame.py --data store/ext_train_mixE_docee.jsonl --out store/ext_gliner_v2 > logs/lane_gliner_v2.log 2>&1 || { stamp "gliner train FAILED"; exit 1; }
wait_ok gpu 8; stamp "eval v2 (no role)"; .venv/bin/python ext/eval_frames.py --tag v2_norole --gliner store/ext_gliner_v2/final --no-role --heldout > logs/lane_eval_v2_norole.log 2>&1
if [ -f store/ext_role_cand/config.json ]; then wait_ok gpu 8; stamp "eval v2 (+role)"; .venv/bin/python ext/eval_frames.py --tag v2_role --gliner store/ext_gliner_v2/final --role-path store/ext_role_cand --heldout > logs/lane_eval_v2_role.log 2>&1; fi
stamp "lane done"
