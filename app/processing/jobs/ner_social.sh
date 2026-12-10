#!/usr/bin/env bash
# Social NER on landing_social: named entities (paniyoor/ModernBERT_NER_SocialMedia_v6) -> the `entities` jsonb column, after translation.
# Source: appside/vendor/social_ner (unchanged). Forward-only: only posts created on/after NER_SINCE are processed (the worker refuses to start without it).
# Default window = the last PROC_SINCE_HOURS (24 h) so a run stays bounded; set NER_SINCE=<ISO time> to go further back. GPU by default (NER_DEVICE=cuda, image fortress/ner:gpu; the shared RTX 5000 Ada, model ~1 GB); NER_DEVICE=cpu falls back to the CPU image (0.5 rows/s measured).
# GPU memory guard (the GPU is shared): batch 8 and NER_MAX_CHARS=3000 (a posts beyond ~1000 tokens is cut). Uncapped, batch 32 on very long posts asked for 8 GB at once and
# took the GPU from 12.6 to 29 GB used (measured 08/12/2026). NER_MAX_CHARS=0 restores the upstream no-limit behaviour.
# PGOPTIONS as in translate_social.sh: never queue behind or in front of the crawler's DDL (PROGRESS.md 4c). The worker handles SIGTERM by finishing the batch.
. "$(dirname "$0")/_common.sh"
NER_SINCE="${NER_SINCE:-$(date -u -d "-${PROC_SINCE_HOURS:-24} hours" +%Y-%m-%dT%H:%M:%S+00:00)}"
CMD="${1:-run}"; [ $# -gt 0 ] && shift
if [ "$CMD" = run ] && [ $# -eq 0 ]; then set -- --once; fi     # scheduled use: drain what is pending, then exit
DEV="${NER_DEVICE:-cuda}"   # cuda|cpu here; inside the container the worker wants a CUDA index (WDEV), not the word cuda
if [ -n "${NER_SERVICE_URL:-}" ] || [ "$DEV" = cpu ]; then IMG="${NER_IMAGE:-fortress/ner:dev}"; GPU=(); WDEV=cpu; BATCH="${NER_BATCH_SIZE:-16}"; CPUS="${NER_CPUS:-2}"
else IMG="${NER_IMAGE:-fortress/ner:gpu}"; GPU=(--gpus "device=${NER_GPU:-0}"); WDEV="${NER_GPU:-0}"; BATCH="${NER_BATCH_SIZE:-8}"; CPUS="${NER_CPUS:-2}"; fi
NAME=fc-job-ner-social; fresh_container "$NAME"
# values go through the environment and are passed by NAME only (a password on the command line is visible in `ps`)
export PGDATABASE=landing_social PGUSER="${SOCIAL_PGUSER:-$PGUSER}" PGPASSWORD="${SOCIAL_PGPASSWORD:-$PGPASSWORD}"
export PGOPTIONS="${SOCIAL_PGOPTIONS:--c idle_in_transaction_session_timeout=300000 -c lock_timeout=60000}"
export NER_SINCE NER_DEVICE="$WDEV" NER_BATCH_SIZE="$BATCH" NER_FETCH_ROWS="${NER_FETCH_ROWS:-32}" NER_TABLES="${NER_TABLES:-}" NER_MAX_CHARS="${NER_MAX_CHARS:-3000}"
export NER_SERVICE_URL="${NER_SERVICE_URL:-}" NER_API_KEY="${NER_API_KEY:-}"   # optional remote NER service (PR #8)
exec docker run --rm --name "$NAME" --network host --user 10002 "${GPU[@]}" --cpus "$CPUS" --memory "${NER_MEM:-4g}" -e HF_HUB_OFFLINE=1 \
  -e PGHOST -e PGPORT -e PGDATABASE -e PGUSER -e PGPASSWORD -e PGOPTIONS -e NER_SERVICE_URL -e NER_API_KEY \
  -e NER_SINCE -e NER_DEVICE -e NER_BATCH_SIZE -e NER_FETCH_ROWS -e NER_TABLES -e NER_MAX_CHARS -e PYTORCH_CUDA_ALLOC_CONF=expandable_segments:True \
  "$IMG" python -m ner_pipeline "$CMD" "$@"
