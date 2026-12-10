#!/usr/bin/env bash
# Secrets at rest with SOPS + age, one key per zone (see README.md).
#   sops.sh keygen <crawler|app|ops>            new age key in keys/<zone>.txt (private, gitignored); prints the recipient
#   sops.sh encrypt <crawler|app> <plain-file>  -> <zone>/<basename>, encrypted to that zone's + the ops recipient
#   sops.sh decrypt <crawler|app> <out-dir>     every <zone>/* -> <out-dir>/<name>, mode 600 (use a tmpfs)
#   sops.sh rekey <crawler|app>                 re-encrypt <zone>/* to the recipients now in .sops.yaml
# Key for decrypt/rekey: SOPS_AGE_KEY_FILE (default keys/<zone>.txt). Uses `sops`/`age-keygen` when installed,
# else the pinned images below. Never prints a secret value.
set -euo pipefail
cd "$(dirname "$0")"
SOPS_IMAGE=ghcr.io/getsops/sops:v3.9.4-alpine
AGE_IMAGE=alpine:3.20
zone_ok() { [[ "$1" == crawler || "$1" == app ]] || { echo "zone must be crawler or app" >&2; exit 2; }; }
here() { if command -v cygpath >/dev/null; then cygpath -w "$PWD"; else echo "$PWD"; fi; }

run_sops() {   # args after: sops <args>; env SOPS_AGE_KEY_FILE relative to this dir
  if command -v sops >/dev/null; then sops "$@"; return; fi
  MSYS_NO_PATHCONV=1 docker run --rm -i -v "$(here):/w" -w /w ${SOPS_AGE_KEY_FILE:+-e SOPS_AGE_KEY_FILE=/w/$SOPS_AGE_KEY_FILE} \
    "$SOPS_IMAGE" "$@"
}

cmd=${1:-}; shift || true
case "$cmd" in
  keygen)
    z=${1:?zone}; [[ "$z" == crawler || "$z" == app || "$z" == ops ]] || { echo "zone: crawler|app|ops" >&2; exit 2; }
    mkdir -p keys; [[ -e keys/$z.txt ]] && { echo "keys/$z.txt exists; not overwritten" >&2; exit 1; }
    if command -v age-keygen >/dev/null; then (umask 077; age-keygen -o "keys/$z.txt" 2>/dev/null)
    else MSYS_NO_PATHCONV=1 docker run --rm -v "$(here):/w" "$AGE_IMAGE" sh -c \
           "apk add -q age >/dev/null && umask 077 && age-keygen -o /w/keys/$z.txt 2>/dev/null"; fi
    chmod 600 "keys/$z.txt" 2>/dev/null || true
    echo "recipient for $z: $(grep -o 'age1[0-9a-z]*' "keys/$z.txt" | head -1)"
    ;;
  encrypt)
    z=${1:?zone}; f=${2:?plain file}; zone_ok "$z"; [[ -f .sops.yaml ]] || { echo "no .sops.yaml (copy .sops.yaml.example)" >&2; exit 1; }
    mkdir -p "$z"; name=$(basename "$f")
    cp "$f" "$z/$name.plain"          # sops encrypts in the repo dir so the path rule of .sops.yaml applies
    run_sops encrypt --input-type dotenv --output-type dotenv --filename-override "$z/$name" "$z/$name.plain" > "$z/$name.tmp"
    rm -f "$z/$name.plain"; mv "$z/$name.tmp" "$z/$name"
    echo "encrypted -> $z/$name"
    ;;
  decrypt)
    z=${1:?zone}; out=${2:?out dir}; zone_ok "$z"; export SOPS_AGE_KEY_FILE=${SOPS_AGE_KEY_FILE:-keys/$z.txt}
    mkdir -p "$out"; chmod 700 "$out" 2>/dev/null || true; n=0
    for f in "$z"/*; do [[ -f "$f" ]] || continue
      dst="$out/$(basename "$f")"
      if (umask 077; run_sops decrypt --input-type dotenv --output-type dotenv "$f" > "$dst.part"); then mv "$dst.part" "$dst"; n=$((n+1))
      else rm -f "$dst.part"; echo "cannot decrypt $f with this key" >&2; exit 1; fi
    done
    echo "decrypted $n file(s) of $z into $out"
    ;;
  rekey)
    z=${1:?zone}; zone_ok "$z"; export SOPS_AGE_KEY_FILE=${SOPS_AGE_KEY_FILE:-keys/ops.txt}
    for f in "$z"/*; do [[ -f "$f" ]] && run_sops updatekeys -y "$f"; done
    ;;
  *) sed -n '2,8p' "$0"; exit 2 ;;
esac
