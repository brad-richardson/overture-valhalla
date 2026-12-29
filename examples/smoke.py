"""Check a known trip on a running service before switching clients to it."""

import argparse
import math
import sys
from pathlib import Path

import duckdb

from overture_valhalla.inputs import _METRES
from overture_valhalla.lookup import ValhallaError, _decode, http, map_id, route


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("url", help="candidate Valhalla URL")
    parser.add_argument(
        "build", type=Path, help="build folder or folder containing its way_map.parquet"
    )
    parser.add_argument("points", type=float, nargs=4, metavar="N", help="lon1 lat1 lon2 lat2")
    parser.add_argument("--mode", default="auto")
    parser.add_argument("--max-km", type=float, required=True, help="longest acceptable route")
    parser.add_argument("--max-snap-m", type=float, default=100, help="at each end, default 100 m")
    parser.add_argument("--expect", help="segment ID the route must use")
    args = parser.parse_args()
    points = [args.points[:2], args.points[2:]]
    if any(not (-180 <= x <= 180 and -90 <= y <= 90) for x, y in points):
        parser.error("expected longitude and latitude in degrees")
    if not (0 < args.max_km < math.inf and 0 <= args.max_snap_m < math.inf):
        parser.error("use a positive distance limit and a nonnegative snap limit")
    way_map = args.build / "way_map.parquet"
    if not way_map.exists() and (args.build / "manifest.json").exists():
        way_map = args.build
    try:
        result = route(http(args.url), way_map, points, args.mode)
        if not result["segments"]:
            raise ValhallaError("no segment IDs returned")
        if args.expect and not any(s["id"] == args.expect for s in result["segments"]):
            raise ValhallaError(f"route skips expected segment {args.expect!r}")
        km = result["trip"]["summary"]["length"]
        if not 0 < km <= args.max_km:
            raise ValhallaError(f"route is {km} km, expected over 0 and at most {args.max_km} km")
        line = _decode(result["trip"]["legs"][0]["shape"])
        # Use the same WGS84 distances as connector preparation.
        with duckdb.connect() as con:
            con.execute(_METRES)
            offsets = [
                con.execute("SELECT metres(?, ?, ?, ?)", [*p, *q]).fetchone()[0]
                for p, q in zip(points, [line[0], line[-1]])
            ]
        if max(offsets) > args.max_snap_m:
            raise ValhallaError(f"route snaps {max(offsets):.1f} m away, limit {args.max_snap_m} m")
        print(
            f"OK  {args.url}  build {map_id(way_map)}  {km:.2f} km  max snap {max(offsets):.1f} m"
        )
    except (OSError, ValhallaError) as exc:
        print(f"smoke check failed: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
