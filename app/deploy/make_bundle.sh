#!/usr/bin/env bash
# Build ONE encrypted bundle of everything the new server needs, for hand delivery (USB / file transfer).
# Run on the OLD server from teamrepo. Read-only on the old side (docker save, pg_dump, tar read). Never touches
# production databases: it only reads OUR landing-pg container.
#
#   bash deploy/make_bundle.sh <out_dir> <code.gitbundle>
#
# <out_dir> gets (only the .part files carry secrets, and they are encrypted):
#   fortress-v2.tar.zst.enc.part000 ...  4000 MB parts: AES-256 (openssl, pbkdf2) of tar+zstd of
#        fortress-v2/teamrepo.gitbundle       the code (branch v2/gpu-deploy)
#        fortress-v2/_move/fortress.env       the ONE settings file (85 files)
#        fortress-v2/_move/images/            the exact images that run today + SHA256SUMS
#        fortress-v2/_move/db/                fresh dump of our landing DBs + roles + pg_hba
#        fortress-v2/<folders>                social-live-copy news-live-copy nightlight weather tiles GDELT_Topic_Metrics_Pipeline
#   SHA256SUMS            checksums of the parts
#   START_HERE.md         instructions for the person / their Claude Code (no secrets)
#   unpack.sh             verify + decrypt + extract
# The passphrase is written to <out_dir>/../BUNDLE_PASSPHRASE (mode 600), never printed. Send it by a different channel.
set -euo pipefail
REPO=$(cd "$(dirname "$0")/.." && pwd); ROOT=${FORTRESS_ROOT:-$(dirname "$REPO")}
OUT=${1:?output folder}; CODE=${2:?path to the code git bundle}
STAGE=$OUT/.stage; PASS=$(dirname "$OUT")/BUNDLE_PASSPHRASE
FOLDERS=(social-live-copy news-live-copy nightlight weather tiles GDELT_Topic_Metrics_Pipeline)
umask 077; mkdir -p "$OUT" "$STAGE"; chmod 700 "$OUT" "$STAGE"
t0=$(date +%s)

echo "== settings";  python3 "$REPO/deploy/env_collect.py" --root "$ROOT" --out "$STAGE/fortress.env"
echo "== images";    bash "$REPO/deploy/images.sh" save "$STAGE/images"
echo "== databases"; bash "$REPO/deploy/move_data.sh" dbdump "$STAGE/db"
cp "$CODE" "$STAGE/teamrepo.gitbundle"
[ -s "$PASS" ] || { openssl rand -base64 33 | tr -d '\n' > "$PASS"; chmod 600 "$PASS"; }

echo "== pack + encrypt (zstd, AES-256)"
rm -f "$OUT"/fortress-v2.tar.zst.enc.part*
present=(); for f in "${FOLDERS[@]}"; do [ -d "$ROOT/$f" ] && present+=("$f"); done
# tar runs as root inside a local image (no network, read-only mounts): some files belong to container users (uid 10001,
# root) and are unreadable to us; it also records numeric owners, which unpack.sh restores (the containers need them).
# Browser caches are left out (rebuilt by the browser). Exit 1 = "a file changed while read" (live profiles): accepted.
TAR_IMAGE=${TAR_IMAGE:-fortress/news-live:dev}
( docker run -i --rm --network none --user 0 --entrypoint tar -v "$ROOT":/r:ro -v "$OUT":/o:ro "$TAR_IMAGE" \
    -c --numeric-owner --warning=no-file-changed --warning=no-file-removed \
    --exclude=venv --exclude=myenv --exclude=.venv --exclude=bt_env --exclude=__pycache__ \
    --exclude='social_media/logs' --exclude='Cache_Data' --exclude='Code Cache' --exclude='GPUCache' \
    --transform 's,^\.stage/teamrepo\.gitbundle$,fortress-v2/teamrepo.gitbundle,S' \
    --transform 's,^\.stage/,fortress-v2/_move/,S' \
    --transform 's,^(social-live-copy|news-live-copy|nightlight|weather|tiles|GDELT_Topic_Metrics_Pipeline)(/|$),fortress-v2/\1\2,xS' \
    -C /r "${present[@]}" \
    -C /o .stage/teamrepo.gitbundle .stage/fortress.env .stage/images .stage/db || [ $? -eq 1 ] ) |
  zstd -q -T0 -3 |
  openssl enc -aes-256-cbc -pbkdf2 -iter 200000 -salt -pass "file:$PASS" |
  split -b 4000m -d -a 3 - "$OUT/fortress-v2.tar.zst.enc.part"

cp "$REPO/deploy/START_HERE.md" "$REPO/deploy/unpack.sh" "$OUT/"
(cd "$OUT" && sha256sum fortress-v2.tar.zst.enc.part* START_HERE.md unpack.sh > SHA256SUMS)
rm -rf "$STAGE"
echo "== done in $(( $(date +%s) - t0 )) s"; ls -la "$OUT"; du -sh "$OUT" | cut -f1 | sed 's/^/total: /'
echo "passphrase file: $PASS (not printed; send it separately)"
