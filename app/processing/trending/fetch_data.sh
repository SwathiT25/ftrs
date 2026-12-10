#!/usr/bin/env bash
# Unpack the Natural Earth geography the engine needs (offline, ~54 MB, gitignored) from MetricsCritique.zip and verify its checksums.
#   processing/trending/fetch_data.sh [path/to/MetricsCritique.zip]
set -euo pipefail
cd "$(dirname "$0")"
ZIP="${1:-${METRICS_CRITIQUE_ZIP:-$HOME/Sharan/Crawler_original_Preprocessing/MetricsCritique.zip}}"
DEST=data/geo/natural_earth_v5.1.2
[ -f "$ZIP" ] || { echo "MetricsCritique.zip not found: $ZIP (pass the path or set METRICS_CRITIQUE_ZIP)"; exit 2; }
mkdir -p "$DEST"
for f in ne_10m_admin_0_countries.geojson ne_10m_admin_1_states_provinces.geojson; do
  [ -s "$DEST/$f" ] || unzip -p "$ZIP" "MetricsCritique/data/geo/natural_earth_v5.1.2/$f" > "$DEST/$f"
done
cp data/SHA256SUMS "$DEST/SHA256SUMS"
(cd "$DEST" && sha256sum -c SHA256SUMS)
