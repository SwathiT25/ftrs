#!/usr/bin/env bash
# Proof that every crawler runs the TEAM'S frozen code: re-import each lane from its pinned commit and check the tree
# in this repo is byte-identical (only the import timestamp may differ), then list what we changed on top of the
# team's commit (our fork commits, if any). Prints a markdown table. Read-only for the source repos; the lane trees here
# are rewritten by the import and must come out unchanged (the script refuses to start on a dirty tree).
# usage: FC_VAULT_VALUES="<vault files>" bash tools/verify_preserved.sh [BUILD_DIR]
#   BUILD_DIR holds _upstream/*.git, forks/News_Media and fortress-app (default: the parent of this repo).
set -uo pipefail
root=$(cd "$(dirname "$0")/.." && pwd); build=${1:-$(dirname "$root")}
U=$build/_upstream
cd "$root"
if [ -n "$(git status --porcelain -- lanes)" ]; then echo "refused: lanes/ has uncommitted changes" >&2; exit 2; fi
[ -n "${FC_VAULT_VALUES:-}" ] || echo "warning: FC_VAULT_VALUES unset: the scrub may differ from the committed tree" >&2

# lane name git-dir ref team-commit (frozen) our-fork-range-base
LANES=(
  "news gdelt $build/forks/News_Media sep/v1.0-gdelt-pazil 33f34b5 33f34b5"
  "news satp $U/News_Media.git refs/remotes/origin/SATP - -"
  "news trusted $U/News_Media.git refs/remotes/origin/news-media-dev - -"
  "social social-media-centralization $U/Social-Media-Centralization.git refs/remotes/origin/main - -"
  "adsb adsb-backend $build/fortress-app sep/v1.0-airgap 60e8a84 60e8a84"
  "imagery sicd-ingestion $U/Fotress_SICD.git refs/remotes/origin/Dev - -"
)
echo "| Lane | Team code (frozen) | Tree in this repo = that commit | Our changes on top |"
echo "|---|---|---|---|"
fail=0
for l in "${LANES[@]}"; do
  set -- $l; lane=$1 name=$2 gd=$3 ref=$4 base=$5
  up=lanes/$lane/upstream/$name/UPSTREAM
  repo=$(sed -n 's/^repo: //p' "$up"); paths=$(sed -n 's/^paths: //p' "$up"); [ "$paths" = "<all>" ] && paths=""
  pinned=$(sed -n 's/^commit: //p' "$up")
  got=$(git -C "$gd" rev-parse "$ref" 2>/dev/null)
  if [ "$got" != "$pinned" ]; then
    # the source moved on since the import: verify against the pinned commit, not the moving branch
    ref=$pinned
  fi
  bash tools/import_lane.sh "$lane" "$name" "$gd" "$ref" "$repo" $paths >/dev/null 2>&1
  # compare with what is committed, ignoring line endings (the import normalises CRLF to LF)
  st=$(git diff HEAD --ignore-cr-at-eol --name-status -- "lanes/$lane/upstream/$name" | grep -v "	$up\$")
  changed=$(echo "$st" | grep -v '^D' | grep -v '^$' | cut -f2 | while read -r f; do git diff HEAD --ignore-cr-at-eol --quiet -- "$f" || echo "$f"; done)
  added=$(echo "$st" | grep '^D' | cut -f2 | sed "s#lanes/$lane/upstream/$name/##")   # in this repo, not in the team's commit
  upd=$(git diff HEAD -- "$up" | grep '^[-+][a-z]' | grep -v '^[-+]imported:' | grep -v '^[-+]ref:')
  git reset -q HEAD -- "lanes/$lane/upstream/$name"; git checkout -q HEAD -- "lanes/$lane/upstream/$name"; git clean -fdq -- "lanes/$lane/upstream/$name"
  if [ -z "$changed" ] && [ -z "$upd" ]; then same="✓ identical"; else same="✕ differs: $(echo "$changed" | grep -c .) path(s): $(echo $changed)"; fail=1; fi
  [ -n "$added" ] && same="$same; files we added: $(echo $added)"
  if [ "$base" != "-" ]; then
    ours=$(git -C "$gd" log --format='%h %s' "$base..$pinned" | sed 's/|/\//g' | awk '{printf "%s<br>", $0}')
    team="\`$base\` (+ ${pinned:0:7} = ours)"
  else
    ours="none (team commit imported as is; credentials blanked, see SCRUBBED.txt)"; team="\`${pinned:0:7}\`"
  fi
  echo "| $lane/$name | $team $repo | $same | $ours |"
done
# leave the tree exactly as committed
git reset -q HEAD -- lanes; git checkout -q HEAD -- lanes; git clean -fdq -- lanes/*/upstream
exit $fail
