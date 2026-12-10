#!/usr/bin/env bash
# Import (or re-import) one lane's upstream code at a pinned commit. Repeatable: the target dir is replaced.
# usage: tools/import_lane.sh <lane> <name> <git-dir> <ref> <github-url> [path ...]
set -euo pipefail
lane=$1 name=$2 gitdir=$3 ref=$4 url=$5; shift 5
root=$(cd "$(dirname "$0")/.." && pwd)
dest="$root/lanes/$lane/upstream/$name"
sha=$(git -C "$gitdir" rev-parse "$ref^{commit}")
rm -rf "$dest"; mkdir -p "$dest"
git -C "$gitdir" archive --format=tar "$sha" -- "$@" | tar -x -C "$dest"
# normalise text files to LF (upstream repos mix CRLF; shell scripts with CRLF break in Linux containers)
python -I -c "import os,sys
for d,_,fs in os.walk(sys.argv[1]):
  for f in fs:
    p=os.path.join(d,f); b=open(p,'rb').read()
    if b'\0' not in b[:8000] and b'\r\n' in b: open(p,'wb').write(b.replace(b'\r\n',b'\n'))" "$dest"
scrub_args=()
if [ -n "${FC_VAULT_VALUES:-}" ]; then read -r -a vv <<< "$FC_VAULT_VALUES"; scrub_args=(--values "${vv[@]}"); fi
python -I "$root/tools/scrub.py" "$dest" "${scrub_args[@]}"
cat > "$dest/UPSTREAM" <<EOT
repo: $url
ref: $ref
commit: $sha
commit_date: $(git -C "$gitdir" show -s --format=%ci "$sha")
paths: ${*:-<all>}
imported: $(date -u +%Y-%m-%dT%H:%M:%SZ)
scrubbed: see SCRUBBED.txt (credentials blanked at import)
rule: do not edit here; change upstream (or our fork) and re-import. After cutover the upstream becomes read-only.
EOT
# keep upstream's executable bits: on Windows (core.fileMode=false) they are lost, and scripts the pipelines test with
# [ -x ... ] (GDELT's run_daily_pipeline.sh) then fail in a Linux build. Stage the files with their upstream mode.
git -C "$root" add -- "$dest"
git -C "$gitdir" ls-tree -r "$sha" -- "$@" | awk '$1=="100755"{sub(/^[^\t]*\t/,""); print}' | while IFS= read -r p; do
  git -C "$root" update-index --chmod=+x -- "$dest/$p"
done
echo "$lane/$name <- $url @ ${sha:0:7} ($(find "$dest" -type f | wc -l) files, $(git -C "$gitdir" ls-tree -r "$sha" -- "$@" | grep -c '^100755' || true) executable)"
