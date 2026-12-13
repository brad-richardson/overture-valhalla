"""Sanity check: make the same random trips here and on an OSM-built Valhalla of the same area.

OSM is a reference, not the truth. Close agreement says the adapter loses little.

Usage: uv run python tests/compare_osm.py --reference http://127.0.0.1:8191 [--mode pedestrian]
"""

import argparse
import math
import random
from concurrent.futures import ThreadPoolExecutor
from statistics import median

from overture_valhalla.lookup import ValhallaError, http


def trip(call, points, mode):
    body = {
        "locations": [{"lon": x, "lat": y, "radius": 50} for x, y in points],
        "costing": mode,
        "directions_type": "none",
    }
    try:
        summary = call("route", body)["trip"]["summary"]
    except ValhallaError:
        return None
    return summary["time"], summary["length"]


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--url", default="http://127.0.0.1:8190")
    ap.add_argument("--reference", required=True)
    ap.add_argument("--bbox", type=float, nargs=4, default=(-71.20, 42.28, -70.99, 42.42))
    ap.add_argument("--mode", default="auto")
    ap.add_argument("--km", type=float, nargs=2, default=(1.5, 1000), help="straight-line distance")
    ap.add_argument(
        "--worst", type=int, default=0, help="show this many of the biggest differences"
    )
    ap.add_argument("--n", type=int, default=1000)
    args = ap.parse_args()
    rnd = random.Random(7)
    x0, y0, x1, y1 = args.bbox
    trips = []
    while len(trips) < args.n:
        a, b = [(rnd.uniform(x0, x1), rnd.uniform(y0, y1)) for _ in range(2)]
        km = math.hypot((a[0] - b[0]) * 111 * math.cos(math.radians(a[1])), (a[1] - b[1]) * 111)
        if args.km[0] <= km <= args.km[1]:
            trips.append((a, b))
    with ThreadPoolExecutor(8) as pool:
        ours = list(pool.map(lambda t: trip(http(args.url), t, args.mode), trips))
        theirs = list(pool.map(lambda t: trip(http(args.reference), t, args.mode), trips))
    both = [(o, r) for o, r in zip(ours, theirs) if o and r]
    print(
        f"routes found: {sum(map(bool, ours))} here, {sum(map(bool, theirs))} reference, of {args.n}"
    )
    if not both:
        raise SystemExit("nothing to compare")
    for i, what in enumerate(("time", "distance")):
        ratio = [o[i] / r[i] for o, r in both]
        off = [abs(x - 1) for x in ratio]
        print(
            f"{what}: median ratio {median(ratio):.3f}, median difference {median(off):.1%}, "
            f"more than 10% apart {sum(x > 0.1 for x in off) / len(off):.1%}"
        )
    both = [(o[0] / r[0], t) for o, r, t in zip(ours, theirs, trips) if o and r]
    for ratio, t in sorted(both, key=lambda x: -abs(math.log(x[0])))[: args.worst]:
        print(f"{ratio:.2f} times as long:", *(f"{v:.5f}" for point in t for v in point))


if __name__ == "__main__":
    main()
