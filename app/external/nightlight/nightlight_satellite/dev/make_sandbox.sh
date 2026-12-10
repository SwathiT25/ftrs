#!/usr/bin/env bash
# Builds the sandbox: a private, writable copy of the small working data, so the split stack can be tested without
# ever writing to the live data. Big folders are NOT copied; docker-compose.split.yml mounts them read-only.
# Safe to re-run: it only reads the live NAS and only writes inside the sandbox folder (never deletes anything).
set -euo pipefail

NAS=${NAS:-/mnt/satellite_nets_2/Medium_Satellite_Image/Common_Team/Night_Light_data}
# The private copy lives on the NAS too (a separate folder, never the live data/ or outputs/), so disk-space checks and
# everything the stack writes measure the NAS, exactly as in production.
SB=${SANDBOX_DIR:-/mnt/satellite_nets_2/Medium_Satellite_Image/Common_Team/Night_Light_split_sandbox}

mkdir -p "$SB/data" "$SB/outputs"

# data/: everything except the big folders and the dated manifest backups
rsync -a --exclude economic_boom --exclude change_pixel --exclude patterns --exclude reference \
      --exclude 'manifest.csv.bak_*' "$NAS/data/" "$SB/data/"

# outputs/: everything except the big folders and the four folders that live in raw/ on the NAS
rsync -a --exclude economic_boom --exclude region_raw --exclude nightly --exclude composites \
      --exclude pngs_raw --exclude pngs_raw_full "$NAS/outputs/" "$SB/outputs/"

# empty mount points for the read-only mounts (docker would otherwise create them as root)
mkdir -p "$SB"/data/{economic_boom,change_pixel,patterns,reference}
mkdir -p "$SB"/outputs/{economic_boom,region_raw,nightly,composites,pngs_raw,pngs_raw_full}

echo "sandbox ready: $SB ($(du -sh "$SB" | cut -f1))"
