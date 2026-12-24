#!/bin/bash
# The credit and license that go with the tiles. Usage: write_license.sh ADMIN_DB TIMEZONES > LICENSE.txt
# Either may be empty, if the tiles were built without it.
set -euo pipefail

cat <<'END'
Routing tiles for Valhalla, built with https://github.com/brad-richardson/overture-valhalla

LICENSE

Overture's roads, points and borders are available under the Open Database License (ODbL) 1.0, and we
treat these tiles as covered by it too:
https://opendatacommons.org/licenses/odbl/1-0/

Keep this file with the tiles when you share them.

CREDIT

(c) OpenStreetMap contributors, Overture Maps Foundation
https://www.openstreetmap.org/copyright
https://docs.overturemaps.org/attribution/

Show this credit where people see routes made from the tiles.

SOURCES

- Roads, ferries, signals and signs from Overture: OpenStreetMap, TomTom and others that
  Overture's page names.
END
if [ -n "${1:-}" ]; then
  cat <<'END'
- Borders from Overture: OpenStreetMap, and under CC BY 4.0 (https://creativecommons.org/licenses/by/4.0/):
  geoBoundaries (https://www.geoboundaries.org/),
  Esri Community Maps contributors (https://communitymaps.arcgis.com/home/) and
  Land Information New Zealand (https://www.linz.govt.nz/). Which of them apply depends on the area.
END
fi
if [ -n "${2:-}" ]; then
  cat <<'END'
- Time zones: timezone-boundary-builder, under the ODbL, made from OpenStreetMap
  (https://github.com/evansiroky/timezone-boundary-builder)
END
fi
cat <<'END'

OTHER DATA

The build doesn't know where its input came from. If the tiles have data that isn't from Overture, such as
your own roads or closures, that data has its own license and credit. Add them here.
END
