#!/bin/bash
# /load (from `overture-valhalla build`) -> /tiles, using Valhalla's own later build stages.
set -euo pipefail
rm -rf /tiles/graph
mkdir -p /tiles/graph
# No admin database, so Valhalla takes the driving side from the data. No timezone database
# either, so requests with a date_time are not supported.
valhalla_build_config --mjolnir-tile-dir /tiles/graph --mjolnir-tile-extract '' \
  --mjolnir-traffic-extract '' --mjolnir-admin '' --mjolnir-timezone '' \
  --mjolnir-concurrency "${THREADS:-4}" > /tiles/valhalla.json
overture-valhalla-writer /load /tiles/graph
valhalla_build_tiles -c /tiles/valhalla.json -s constructedges -e cleanup
