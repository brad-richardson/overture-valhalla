#!/bin/bash
# /load (from `overture-valhalla build`) -> /tiles, using Valhalla's own later build stages.
set -euo pipefail
if [ "${EXPECTED_VALHALLA_VERSION:-$VALHALLA_VERSION}" != "$VALHALLA_VERSION" ]; then
  echo "Tile writer is for Valhalla $VALHALLA_VERSION, service expects $EXPECTED_VALHALLA_VERSION." >&2
  exit 1
fi
# Opt-in wall clock markers share the UTC time base of Valhalla's stage logs.
mark() {
  if [ "${OV_TIMINGS:-0}" = 1 ]; then
    date -u "+%F %T.%N [OV] $1"
  fi
}
mark start
work=$(mktemp -d /tiles/.writer.XXXXXXXX)
trap 'rm -rf "$work"' EXIT

# Rules that depend on the time of day need time zones, which Overture does not have. Valhalla's
# script downloads them once. Set TIMEZONES=0 to do without: time rules are then ignored.
zones=/tiles/timezones.sqlite
if [ "${TIMEZONES:-1}" = 0 ]; then
  zones=
elif [ ! -s "$zones" ]; then
  (cd "$(mktemp -d)" && valhalla_build_timezones > "$zones.new" && mv "$zones.new" "$zones")
fi

# Countries and states, if the build had Overture's divisions. Without them, Valhalla must be told
# not to look for an admin database: if it does, it finds none and keeps left everywhere, instead of
# taking the driving side from the data.
admin= use_admin=False
if [ -s /load/admins.parquet ]; then
  admin=/tiles/admin.sqlite use_admin=True
fi

valhalla_build_config --mjolnir-tile-dir /tiles/graph --mjolnir-tile-extract '' \
  --mjolnir-traffic-extract '' --mjolnir-admin "$admin" --mjolnir-timezone "$zones" \
  --mjolnir-data-processing-use-admin-db "$use_admin" \
  --mjolnir-concurrency "${THREADS:-$(nproc)}" > "$work/valhalla.json"
# Stage the native files until both ends of the pipe and the diagnostics have succeeded.
mark writer
python3 /usr/local/bin/build_manifest.py /load "$work/valhalla.json" "$work/manifest.json" --stream |
  overture-valhalla-writer "$work/graph" "$work/rejected"
mark diagnostics
python3 /usr/local/bin/build_manifest.py --rejected "$work/rejected" "$work/manifest.json" /load
if [ -n "$admin" ]; then
  build_admins.py /load/admins.parquet "$work/admin.sqlite"
  mv "$work/admin.sqlite" "$admin"
fi
rm -rf /tiles/graph
mv "$work/graph" /tiles/graph
mv "$work/valhalla.json" /tiles/valhalla.json
mark valhalla
valhalla_build_tiles -c /tiles/valhalla.json -s constructedges -e cleanup

mark finalize
# Off unless asked for: count stop signs and signals in the turns of the drivers who meet them.
if [ "${SIGNS:-0}" = 1 ]; then
  overture-valhalla-signs /tiles/valhalla.json "${THREADS:-$(nproc)}"
fi

# An optional read-only scan of actual assignments, after hierarchy construction.
if [ "${CHECK_COVERAGE:-0}" = 1 ]; then
  overture-valhalla-edges /tiles/valhalla.json --coverage "$work/coverage.json"
  python3 /usr/local/bin/build_manifest.py --coverage "$work/manifest.json" "$work/coverage.json"
fi

# In the tile folder itself, so that it goes along when someone copies the tiles.
write_license.sh "$admin" "$zones" > /tiles/graph/LICENSE.txt
mv "$work/manifest.json" /tiles/graph/manifest.json
mark complete
