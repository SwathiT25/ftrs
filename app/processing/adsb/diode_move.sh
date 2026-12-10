#!/bin/sh
# One-way mover between the crawler zone's spool (/out) and the processing zone's spool (/in). Runs with NO network.
# Only finished batches move (names without a leading dot: the collector writes .tmp_* then renames). Each file is
# copied to /in/inbox/.part_<name>, synced, renamed (the consumer skips dot-files, so it never sees half a file), then
# the source is deleted. Nothing ever travels back. A hardware diode later replaces this container, nothing else.
set -eu
OUT=${DIODE_OUT:-/out/inbox}; IN=${DIODE_IN:-/in/inbox}; EVERY=${DIODE_EVERY_SEC:-1}
mkdir -p "$OUT" "$IN"
echo "[adsb-diode] moving $OUT -> $IN every ${EVERY}s"
while :; do
  for f in "$OUT"/*; do
    [ -f "$f" ] || continue
    n=$(basename "$f"); case "$n" in .*) continue;; esac
    if cp "$f" "$IN/.part_$n"; then
      sync "$IN/.part_$n" 2>/dev/null || sync
      mv "$IN/.part_$n" "$IN/$n" && rm -f "$f"
    else
      echo "[adsb-diode] copy failed for $n, kept in $OUT" >&2; rm -f "$IN/.part_$n"
    fi
  done
  sleep "$EVERY"
done
