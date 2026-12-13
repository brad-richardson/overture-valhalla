#!/bin/bash
# /load (from `overture-valhalla build`) -> /tiles, using Valhalla's own later build stages.
set -euo pipefail
rm -rf /tiles/graph
mkdir -p /tiles/graph

# Rules that depend on the time of day need time zones, which Overture does not have. Valhalla's
# script downloads them once. Set TIMEZONES=0 to do without: time rules are then ignored.
zones=/tiles/timezones.sqlite
if [ "${TIMEZONES:-1}" = 0 ]; then
  zones=
elif [ ! -s "$zones" ]; then
  (cd "$(mktemp -d)" && valhalla_build_timezones > "$zones.new" && mv "$zones.new" "$zones")
fi

# No admin database, so Valhalla takes the driving side from the data.
valhalla_build_config --mjolnir-tile-dir /tiles/graph --mjolnir-tile-extract '' \
  --mjolnir-traffic-extract '' --mjolnir-admin '' --mjolnir-timezone "$zones" \
  --mjolnir-concurrency "${THREADS:-$(nproc)}" > /tiles/valhalla.json
overture-valhalla-writer /load /tiles/graph
valhalla_build_tiles -c /tiles/valhalla.json -s constructedges -e cleanup
