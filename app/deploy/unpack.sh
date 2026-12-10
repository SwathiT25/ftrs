#!/usr/bin/env bash
# Verify, decrypt and extract the Fortress V.2 bundle on the NEW server.
#   bash unpack.sh <bundle_dir> <passphrase_file> <target_parent>     e.g.  bash unpack.sh ~/bundle ~/pass.txt /srv
# Result: <target_parent>/fortress-v2/{teamrepo, _move/{fortress.env,images,db}, social-live-copy, ...}
# The passphrase file holds the passphrase on one line (chmod 600). Never paste the passphrase into a chat.
set -euo pipefail
B=${1:?bundle folder}; P=${2:?passphrase file}; T=${3:?target parent, e.g. /srv}
for t in openssl zstd tar sha256sum git; do command -v $t >/dev/null || { echo "missing tool: $t (sudo apt install $t)"; exit 2; }; done
echo "== checksums"; (cd "$B" && sha256sum -c --quiet SHA256SUMS) && echo "all parts OK"
sudo mkdir -p "$T"
free=$(df -Pk "$T" | awk 'NR==2{print int($4/1048576)}'); echo "free on $T: ${free} GB (need ~110 GB: bundle + unpacked)"
[ "$free" -ge 60 ] || { echo "not enough disk on $T"; exit 2; }
echo "== decrypt + extract (takes a while; sudo keeps the files' owners, which the containers need)"
sudo -v
umask 077; sudo mkdir -p "$T"
cat "$B"/fortress-v2.tar.zst.enc.part* | openssl enc -d -aes-256-cbc -pbkdf2 -iter 200000 -pass "file:$P" | zstd -dq |
  sudo tar -x --same-owner --numeric-owner --same-permissions -C "$T"
me="$(id -u):$(id -g)"
sudo chown "$me" "$T/fortress-v2"; sudo chown -R "$me" "$T/fortress-v2/_move" "$T/fortress-v2/teamrepo.gitbundle"
# the data folders keep the old server's owners (uid 1001, a few 10001/root). The GTM pipeline runs as YOU on the host:
[ "$(id -u)" = 1001 ] || { echo "note: your uid is $(id -u), not 1001: GTM folder handed to you"; sudo chown -R "$me" "$T/fortress-v2/GDELT_Topic_Metrics_Pipeline"; }
cd "$T/fortress-v2"
echo "== code"; [ -d teamrepo ] || git clone -q -b v2/gpu-deploy teamrepo.gitbundle teamrepo
git -C teamrepo remote set-url origin https://github.com/Thiruvikramanpravartak/Fortress-Crawler-Revamp.git
git -C teamrepo log --oneline -1
echo "== checks"; (cd _move/images && sha256sum -c --quiet SHA256SUMS) && echo "images OK"; (cd _move/db && sha256sum -c --quiet SHA256SUMS) && echo "db dump OK"
chmod 700 _move; chmod 600 _move/fortress.env
du -sh "$T/fortress-v2" | cut -f1 | sed 's/^/unpacked: /'
echo "next: START_HERE.md step 3 (settings)"
