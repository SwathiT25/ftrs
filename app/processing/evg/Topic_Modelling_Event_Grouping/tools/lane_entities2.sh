#!/bin/bash
# After lane_entities: GLiNER v2b = same recipe as v2 but with the G9-verified labels (uncertain actors confirmed by Gemma are kept, unconfirmed ones masked).
cd "$(dirname "$0")/.."; source tools/guard.sh
stamp() { echo "[lane_entities2 $(date +%H:%M:%S)] $*"; }
while pgrep -f "[t]ools/lane_entities.sh" >/dev/null; do sleep 30; done; stamp "lane 1 finished"
FRAMES=g9 MASK_UNCERTAIN=1 .venv/bin/python data/public_frames.py --mix E:docee > logs/lane2_buildE.log 2>&1 || { stamp "build FAILED"; exit 1; }; stamp "mix: $(tail -1 logs/lane2_buildE.log | cut -c1-250)"
wait_ok gpu 25; stamp "GLiNER v2b train"; .venv/bin/python ext/train_frame.py --data store/ext_train_mixE_docee_g9.jsonl --out store/ext_gliner_v2b > logs/lane_gliner_v2b.log 2>&1 || { stamp "train FAILED"; exit 1; }
wait_ok gpu 8; stamp "eval v2b (no role)"; .venv/bin/python ext/eval_frames.py --tag v2b_norole --gliner store/ext_gliner_v2b/final --no-role --heldout > logs/lane_eval_v2b_norole.log 2>&1
if [ -f store/ext_role_cand/config.json ]; then wait_ok gpu 8; stamp "eval v2b (+role)"; .venv/bin/python ext/eval_frames.py --tag v2b_role --gliner store/ext_gliner_v2b/final --role-path store/ext_role_cand --heldout > logs/lane_eval_v2b_role.log 2>&1; fi
stamp "lane 2 done"
