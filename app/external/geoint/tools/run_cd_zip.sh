#!/usr/bin/env bash
# Run change detection on a georeferenced before/after pair (PNG + PGW each)
# using the already-running GeoInt backend container, then zip the full output.
#
# Usage:
#   ./run_cd_zip.sh PRE.png PRE.pgw POST.png POST.pgw [run_id] [threshold]
#
# Example:
#   ./run_cd_zip.sh a/khurnak_pre.png a/khurnak_pre.pgw \
#                   b/khurnak_post.png b/khurnak_post.pgw khurnak_2026 0.5
#
# Result: geoint/data/tmp/cd-outputs/<run_id>.zip

set -uo pipefail

PRE_PNG=${1:?usage: run_cd_zip.sh PRE.png PRE.pgw POST.png POST.pgw [run_id] [threshold]}
PRE_PGW=${2:?missing PRE.pgw}
POST_PNG=${3:?missing POST.png}
POST_PGW=${4:?missing POST.pgw}
ID=${5:-cd_$(date +%Y%m%d_%H%M%S)}
THRESHOLD=${6:-0.5}
MODEL=${MODEL:-mccanet}
CONTAINER=${CONTAINER:-geoint-fortress-backend}
GEOINT_DIR=${GEOINT_DIR:-$(cd "$(dirname "$0")/.." && pwd)}

for f in "$PRE_PNG" "$PRE_PGW" "$POST_PNG" "$POST_PGW"; do
  [[ -f "$f" ]] || { echo "missing file: $f" >&2; exit 1; }
done
[[ "$ID" =~ ^[A-Za-z0-9_-]+$ ]] || { echo "run_id may only contain letters, digits, _ and -" >&2; exit 1; }

# The container can only read paths under its mounted folders, so stage the
# pair in the workspace mount (/data/workspace in the container).
HOST_IN="$GEOINT_DIR/data/workspace/cd_runs/$ID"
mkdir -p "$HOST_IN"
cp "$PRE_PNG"  "$HOST_IN/${ID}_pre.png"
cp "$PRE_PGW"  "$HOST_IN/${ID}_pre.pgw"
cp "$POST_PNG" "$HOST_IN/${ID}_post.png"
cp "$POST_PGW" "$HOST_IN/${ID}_post.pgw"

status=0
docker exec -i -u root "$CONTAINER" python - "$ID" "$THRESHOLD" "$MODEL" <<'PY' || status=1
import json, sys, requests

run_id, threshold, model = sys.argv[1], float(sys.argv[2]), sys.argv[3]
resp = requests.post(
    f"http://127.0.0.1:8000/predict_paths/{model}",
    data={
        "pre_path":  f"/data/workspace/cd_runs/{run_id}/{run_id}_pre.png",
        "post_path": f"/data/workspace/cd_runs/{run_id}/{run_id}_post.png",
        "threshold": threshold,
        "window_overlap": 16,
        "generate_outputs": "true",
        "file_id": run_id,
        "output_dir": f"/app/outputs/{run_id}",
    },
    timeout=3600,
)
print("HTTP", resp.status_code)
try:
    d = resp.json()
except ValueError:
    print(resp.text[:1000])
    sys.exit(1)

for key in ("status", "model", "changed_area_pct", "area_changed",
            "total_area", "polygon_count", "file_id"):
    print(f"{key} = {d.get(key)}")
print("features =", len((d.get("geojson") or {}).get("features", [])))
PY

# Zip every artifact the run wrote (images, change mask/overlay/heatmap,
# shapefile, geojson, cloud) rather than the curated review subset.
docker exec -i -u root "$CONTAINER" python - "$ID" <<'PY' || status=1
import shutil, sys
run_id = sys.argv[1]
print("zip:", shutil.make_archive(f"/app/outputs/{run_id}", "zip", "/app/outputs", run_id))
PY

# Hand the files back to the host user instead of leaving them root-owned.
docker exec -u root "$CONTAINER" chown -R "$(id -u):$(id -g)" \
  "/app/outputs/$ID" "/app/outputs/$ID.zip" 2>/dev/null

ZIP="$GEOINT_DIR/data/tmp/cd-outputs/$ID.zip"
if [[ -s "$ZIP" ]]; then
  echo "ZIP: $ZIP"
else
  echo "no zip produced" >&2
  exit 1
fi
exit $status
