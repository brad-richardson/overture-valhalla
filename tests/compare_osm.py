"""Sanity check: drive the same random trips here and on an OSM-built Valhalla of the same area.

OSM is a reference, not the truth. Close agreement says the adapter loses little.

Usage: uv run python tests/compare_osm.py --reference http://127.0.0.1:8191
"""

import argparse
import random
from concurrent.futures import ThreadPoolExecutor
from statistics import median

from overture_valhalla.lookup import ValhallaError, http


def trip(call, points):
    body = {
        "locations": [{"lon": x, "lat": y, "radius": 50} for x, y in points],
        "costing": "auto",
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
    ap.add_argument("--n", type=int, default=1000)
    args = ap.parse_args()
    rnd = random.Random(7)
    x0, y0, x1, y1 = args.bbox
    trips = []
    while len(trips) < args.n:
        a, b = [(rnd.uniform(x0, x1), rnd.uniform(y0, y1)) for _ in range(2)]
        if ((a[0] - b[0]) * 82.2) ** 2 + ((a[1] - b[1]) * 111) ** 2 >= 1.5**2:  # km, near 42 N
            trips.append((a, b))
    with ThreadPoolExecutor(8) as pool:
        ours = list(pool.map(lambda t: trip(http(args.url), t), trips))
        theirs = list(pool.map(lambda t: trip(http(args.reference), t), trips))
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


if __name__ == "__main__":
    main()
