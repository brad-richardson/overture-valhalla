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

# Countries and states, if the build had Overture's divisions. Without them, Valhalla must be told
# not to look for an admin database: if it does, it finds none and keeps left everywhere, instead of
# taking the driving side from the data.
admin= use_admin=False
if [ -s /load/admins.tsv ]; then
  admin=/tiles/admin.sqlite use_admin=True
  rm -f "$admin"
  build_admins.py /load/admins.tsv "$admin"
fi

valhalla_build_config --mjolnir-tile-dir /tiles/graph --mjolnir-tile-extract '' \
  --mjolnir-traffic-extract '' --mjolnir-admin "$admin" --mjolnir-timezone "$zones" \
  --mjolnir-data-processing-use-admin-db "$use_admin" \
  --mjolnir-concurrency "${THREADS:-$(nproc)}" > /tiles/valhalla.json
overture-valhalla-writer /load /tiles/graph
valhalla_build_tiles -c /tiles/valhalla.json -s constructedges -e cleanup

# Off unless asked for: count stop signs and signals in the turns of the drivers who meet them.
if [ "${SIGNS:-0}" = 1 ]; then
  overture-valhalla-signs /tiles/valhalla.json "${THREADS:-$(nproc)}"
fi

# In the tile folder itself, so that it goes along when someone copies the tiles.
write_license.sh "$admin" "$zones" > /tiles/graph/LICENSE.txt
