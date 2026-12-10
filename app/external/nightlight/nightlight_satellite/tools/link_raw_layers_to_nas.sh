#!/usr/bin/env bash
# Store the RAW DNB layer images on the NAS, the same way outputs/nightly and outputs/composites are stored:
#   NAS:  .../Night_Light_data/raw/pngs_raw        <- outputs/pngs_raw        (web size, used by the UI)
#   NAS:  .../Night_Light_data/raw/pngs_raw_full   <- outputs/pngs_raw_full   (full size)
# The project keeps using the same outputs/... paths (they become symlinks), so no code change is needed.
# Run it ONCE, while build_raw_dnb_layers.py is NOT running. Safe to run again.
set -e
PROJECT_DIR="/home/keerthana/thrisha/NightLight_JPSS_Live"
NAS="/mnt/satellite_nets_2/Medium_Satellite_Image/Common_Team/Night_Light_data/raw"
cd "$PROJECT_DIR"

if pgrep -f "tools/build_raw_dnb_layers.py" > /dev/null; then
    echo "STOP: build_raw_dnb_layers.py is still running. Press Ctrl+C in its terminal first, then run this again." >&2
    exit 1
fi
[ -w "$NAS" ] || { echo "STOP: $NAS is not writable (is the NAS mounted?)" >&2; exit 1; }

for name in pngs_raw pngs_raw_full; do
    local_path="outputs/$name"
    nas_path="$NAS/$name"
    mkdir -p "$nas_path"
    if [ -L "$local_path" ]; then
        echo "[ok]   $local_path is already a link -> $(readlink "$local_path")"
        continue
    fi
    if [ -d "$local_path" ]; then
        n=$(find "$local_path" -maxdepth 1 -type f | wc -l)
        echo "[move] $n file(s) from $local_path to $nas_path"
        find "$local_path" -maxdepth 1 -type f -name '*.tmp.png' -delete   # half-written leftovers from an interrupted run
        find "$local_path" -maxdepth 1 -type f -exec mv -n {} "$nas_path"/ \;
        rmdir "$local_path"
    fi
    ln -s "$nas_path" "$local_path"
    echo "[link] $local_path -> $nas_path"
done

echo
ls -la outputs | grep "pngs_raw"
echo
echo "Files now on the NAS:"
ls -la "$NAS/pngs_raw" "$NAS/pngs_raw_full" | grep -v "^total"
