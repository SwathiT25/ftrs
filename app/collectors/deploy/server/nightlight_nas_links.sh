#!/bin/sh
# Keeps V.2 Night Light pointed at production's Night Light data on the NAS (read-only), every NL_LINK_EVERY_S seconds.
# Runs in the nightlink service (nightlight.nas.yml), which mounts the NAS read-only at the same path as the backend.
# Only production's folder is read: \\10.10.180.51\nets_2\Medium_Satellite_Image\Common_Team\Night_Light_data (Thrisha, 09/12).
#  1. nights: a link outputs/nightly/<YYYY>/<MM>/vnl_<sat>_<YYYYMMDD>_radiance.tif (the layout the page, timeline and daily
#     check read) for each processed night found in
#       Night_Light_data/years/NOAA21/outputs/data/processed/vnl_<sat>_<YYYYMMDD>_radiance.tif   (production's processed output)
#       Night_Light_data/nights/<YYYY>/<YYYY-MM-DD>/<sat>_<date>_radiance.tif                    (production's nightly store)
#     the first one found wins.
#  2. data/manifest.csv (satellite overpass times per night, the "N passes" line) -> production's copy on the NAS.
# Links that point anywhere else are removed. A real file the app made itself is never touched. Nothing is ever written to
# the NAS (it is mounted read-only). Nights processed only on production's own machine (not on the NAS) cannot appear here.
NAS=/mnt/satellite_nets_2/Medium_Satellite_Image/Common_Team
NLD=$NAS/Night_Light_data
APP=/home/keerthana/thrisha/NightLight_JPSS_Live
PROCESSED=$NLD/years/NOAA21/outputs/data/processed
EVERY=${NL_LINK_EVERY_S:-600}
NL_LINK_OUTPUT_DIRS=${NL_LINK_OUTPUT_DIRS:-"pngs_bright pngs_bright_full pngs_masks pngs_raw pngs_raw_full qa region_quality region_raw reports tifs vnf"}
link() {   # link <source file> <sat> <YYYYMMDD>
  y=$(echo "$3" | cut -c1-4); m=$(echo "$3" | cut -c5-6)
  t="$APP/outputs/nightly/$y/$m/vnl_${2}_${3}_radiance.tif"
  if [ -e "$t" ] || [ -L "$t" ]; then had=$((had+1)); return; fi
  mkdir -p "$APP/outputs/nightly/$y/$m" && ln -s "$1" "$t" && new=$((new+1))
}
once() {
  new=0; had=0; gone=0
  for l in $(find "$APP/outputs/nightly" -type l 2>/dev/null); do        # only links into Night_Light_data may stay
    case "$(readlink "$l")" in "$NLD/"*) ;; *) rm -f "$l"; gone=$((gone+1)) ;; esac
  done
  for f in "$PROCESSED"/vnl_*_radiance.tif; do                          # vnl_noaa21_20261208_radiance.tif
    [ -f "$f" ] || continue
    b=$(basename "$f" _radiance.tif); b=${b#vnl_}; link "$f" "${b%_*}" "${b##*_}"
  done
  for f in "$NLD"/nights/*/*/*_radiance.tif; do                         # noaa21_2026-12-07_radiance.tif
    [ -f "$f" ] || continue
    b=$(basename "$f"); sat=${b%%_*}; d=${b#*_}; d=${d%%_*}; link "$f" "$sat" "$(echo "$d" | tr -d -)"
  done
  # production's ready renders and QA (the page prefers outputs/pngs_bright/<date>.png; without it, it renders a slow,
  # differently styled fallback). Folders the backend writes caches into (pngs, pngs_fallback) stay local.
  for d in $NL_LINK_OUTPUT_DIRS; do
    src="$NLD/outputs/$d"; dst="$APP/outputs/$d"
    [ -d "$src" ] || continue
    [ "$(readlink "$dst" 2>/dev/null)" = "$src" ] && continue
    if [ -e "$dst" ] && [ ! -L "$dst" ]; then
      mkdir -p "$APP/outputs/_ours-before-naslink" && mv "$dst" "$APP/outputs/_ours-before-naslink/$d-$(date +%Y%m%d%H%M)"
    fi
    ln -sfn "$src" "$dst" && echo "outputs/$d -> NAS"
  done
  m="$APP/data/manifest.csv"; src="$NLD/data/manifest.csv"
  if [ -f "$src" ] && [ "$(readlink "$m" 2>/dev/null)" != "$src" ]; then
    [ -f "$m" ] && [ ! -L "$m" ] && mv "$m" "$m.local-$(date +%Y%m%d%H%M)"
    ln -sfn "$src" "$m"; echo "manifest.csv -> NAS"
  fi
  echo "$(date -u +%FT%TZ) linked $new new night file(s), $had present, $gone removed"
}
if [ "${1:-}" = "--once" ]; then once; exit 0; fi
while :; do once; sleep "$EVERY"; done
