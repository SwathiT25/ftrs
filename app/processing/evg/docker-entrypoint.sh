#!/bin/sh
# Link the mounted models (/models, read-only) into the places the code expects, then run the command.
#   /models/store/*            -> Topic_Modelling_Event_Grouping/store/<name>   (keeps the repo's small config files)
#   /models/mmt_runs/<run>     -> Multi_model_Training/runs/<run>               (classifier backbone, e.g. t2_m2_s1)
#   /models/geonames           -> Topic_Modelling_Event_Grouping/external/geonames
#   /models/hf                 =  HF_HOME (bge-m3, bge-reranker-v2-m3, IndicTrans2, tokenizer configs)
set -e
T=/opt/evg/Topic_Modelling_Event_Grouping
M=/opt/evg/Multi_model_Training/runs
if [ -d /models/store ]; then for f in /models/store/*; do [ -e "$T/store/$(basename "$f")" ] || ln -s "$f" "$T/store/$(basename "$f")"; done; fi
if [ -d /models/mmt_runs ]; then mkdir -p "$M"; for f in /models/mmt_runs/*; do [ -e "$M/$(basename "$f")" ] || ln -s "$f" "$M/$(basename "$f")"; done; fi
if [ -d /models/geonames ]; then mkdir -p "$T/external"; [ -e "$T/external/geonames" ] || ln -s /models/geonames "$T/external/geonames"; fi
exec "$@"
