#!/usr/bin/env bash
# Stage the EVG pipeline's small data files (heads, gazetteers, geonames, taxonomy; ~235 MB, no model weights) into
# $EVG_DATA_DIR (default: processing/evg/data, gitignored). Source: the TME client bundle that
# `python -m serving.make_client_bundle` builds (EVG_BUNDLE, default: ~/Sharan/Topic_Modelling_Event_Grouping/dist/...).
# Afterwards:  eval "$(./fetch_data.sh --env)"   prints the export lines the worker, tests and fortress.sh use.
set -euo pipefail
HERE="$(cd "$(dirname "$0")" && pwd)"
DATA="${EVG_DATA_DIR:-$HERE/data}"
BUNDLE="${EVG_BUNDLE:-$HOME/Sharan/Topic_Modelling_Event_Grouping/dist/news_pipeline_client.tar.gz}"
if [ "${1:-}" = "--env" ]; then
  cat <<ENV
export EVG_TME_DIR="$HERE/Topic_Modelling_Event_Grouping"
export STORE_DIR="$DATA/store"
export EXT_DIR="$DATA/external"
export EVG_GEONAMES_DIR="$DATA/external/geonames"
export TAXONOMY_JSON="$DATA/data/taxonomy_v41.json"
export LEGACY_NPZ="$DATA/data/legacy_meta.npz"
export NEWS_PIPE_DIR="$DATA/vendor/pipe"
export MODEL_BACKEND="\${MODEL_BACKEND:-remote}"
export T2_DEVICE="\${T2_DEVICE:-cpu}"
ENV
  exit 0
fi
[ -f "$BUNDLE" ] || { echo "bundle not found: $BUNDLE (set EVG_BUNDLE, or build it: cd Topic_Modelling_Event_Grouping && python -m serving.make_client_bundle)" >&2; exit 1; }
mkdir -p "$DATA"
tar -xzf "$BUNDLE" -C "$DATA" --strip-components=1 news_pipeline_client/store news_pipeline_client/external news_pipeline_client/data news_pipeline_client/vendor
for f in store/t2_final_nets.pt store/acled.parquet store/teacher_g3_intensity.json external/geonames/countryInfo.txt data/taxonomy_v41.json vendor/pipe/preprocess.py; do
  [ -f "$DATA/$f" ] || { echo "missing after unpack: $f" >&2; exit 1; }
done
# text_geo (Bengali/Chinese place names) also needs geonames alternateNamesV2.zip (~205 MB), which the client bundle leaves out
ALT="$DATA/external/geonames/alternateNamesV2.zip"
SRC_ALT="${EVG_GEONAMES_SRC:-$HOME/Sharan/Topic_Modelling_Event_Grouping/external/geonames}/alternateNamesV2.zip"
if [ ! -f "$ALT" ]; then
  if [ -f "$SRC_ALT" ]; then cp -p "$SRC_ALT" "$ALT"; else echo "WARNING: $ALT missing (set EVG_GEONAMES_SRC): non-Latin place names will not geocode" >&2; fi
fi
# GLiNER frame extractor weights (~1.8 GB, ext_gliner/final) are not in the client bundle: link them (no copy; disk is tight) from the TME checkout
GL="$DATA/store/ext_gliner"; GSRC="${EVG_GLINER_SRC:-$HOME/Sharan/Topic_Modelling_Event_Grouping/store/ext_gliner}"
if [ ! -e "$GL/final" ]; then
  if [ -d "$GSRC/final" ]; then ln -sfn "$GSRC" "$GL"; else echo "WARNING: $GL/final missing (set EVG_GLINER_SRC): the live tick cannot extract frames" >&2; fi
fi
echo "EVG data staged in $DATA"
