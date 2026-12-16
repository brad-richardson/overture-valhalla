"""Make the trips in checks/expected.toml, and check each one went the way it should.

    uv run python checks/expected.py                  # the newest Overture release
    uv run python checks/expected.py 2026-11-18.0
    uv run python checks/expected.py --osm            # and on Valhalla built from OSM

With --osm, the same trips also run on tiles Valhalla builds from build/osm/{city}.osm.pbf. A case
that fails there too may be a wrong case rather than a problem in Overture's data. The report goes
to build/check/expected.md. Fails if a case without an `issue` fails on Overture's data.
"""

import argparse
import math
import sys
import tomllib
from functools import partial
from pathlib import Path
from typing import NamedTuple

import duckdb
from release import WORK, built, image, newest, regions

from overture_valhalla.compare import serve, serve_osm
from overture_valhalla.lookup import Call, NoRoute

HERE = Path(__file__).parent
OSM = HERE.parent / "build" / "osm"
SNAP_M = 5  # how near the trip must start and end to the points asked for
SLACK = 1.1, 20  # how much longer than the way along the segment a trip may be, and still use it


class Case(NamedTuple):
    name: str
    city: str
    mode: str
    segment: str
    along: tuple[float, float]
    expect: str
    options: tuple[tuple[str, float], ...]
    issue: str


class Point(NamedTuple):
    start: tuple[float, float]
    end: tuple[float, float]
    meters: float


def cases() -> list[Case]:
    found = tomllib.loads((HERE / "expected.toml").read_text())["case"]
    return [Case(c["name"], c["city"], c["mode"], c["segment"], tuple(c["along"]), c["expect"],
                 tuple(c.get("options", {}).items()), c.get("issue", "")) for c in found]  # fmt: skip


def places(segments: Path, chosen: list[Case]) -> dict[Case, Point]:
    """Where each case starts and ends, and how far that is along its segment."""
    con = duckdb.connect()
    con.execute("LOAD spatial; SET geometry_always_xy = true")
    found = {}
    for case in chosen:
        a, b = case.along
        row = con.execute(
            "SELECT ST_X(p), ST_Y(p), ST_X(q), ST_Y(q), ST_Length_Spheroid(ST_LineSubstring(g, ?, ?))"
            " FROM (SELECT geometry g, ST_LineInterpolatePoint(g, ?) p, ST_LineInterpolatePoint(g, ?) q"
            " FROM read_parquet(?) WHERE id = ?)",
            [min(a, b), max(a, b), a, b, str(segments), case.segment],
        ).fetchone()  # fmt: skip
        if row is None:
            raise SystemExit(f"{case.name}: segment {case.segment} is not in {segments}")
        found[case] = Point((row[0], row[1]), (row[2], row[3]), row[4])
    return found


def _decode(shape: str) -> list[tuple[float, float]]:
    """Valhalla's encoded shape (polyline, six decimals) as (lon, lat) points."""
    points, at, lat, lon = [], 0, 0, 0
    while at < len(shape):
        pair = []
        for _ in range(2):
            value = shift = 0
            while True:
                byte = ord(shape[at]) - 63
                at += 1
                value |= (byte & 0x1F) << shift
                shift += 5
                if byte < 0x20:
                    break
            pair.append(~(value >> 1) if value & 1 else value >> 1)
        lat, lon = lat + pair[0], lon + pair[1]
        points.append((lon / 1e6, lat / 1e6))
    return points


def _meters(a: tuple[float, float], b: tuple[float, float]) -> float:
    kx = 111320 * math.cos(math.radians((a[1] + b[1]) / 2))
    return math.hypot((a[0] - b[0]) * kx, (a[1] - b[1]) * 110540)


def run(call: Call, case: Case, point: Point) -> tuple[bool, str]:
    """Whether the trip stayed on the segment, and what it did."""
    body = {"locations": [{"lon": x, "lat": y} for x, y in (point.start, point.end)],
            "costing": case.mode, "directions_type": "none"}  # fmt: skip
    if case.options:
        body["costing_options"] = {case.mode: dict(case.options)}
    try:
        trip = call("route", body)["trip"]
    except NoRoute:
        return False, "no route"
    shape = [p for leg in trip["legs"] for p in _decode(leg["shape"])]
    off = max(_meters(shape[0], point.start), _meters(shape[-1], point.end))
    meters = trip["summary"]["length"] * 1000
    used = off <= SNAP_M and meters <= point.meters * SLACK[0] + SLACK[1]
    return used, f"{meters:,.0f} m for {point.meters:,.0f} m along it" + (
        f", starting or ending {off:,.0f} m away" if off > SNAP_M else ""
    )


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("release", nargs="?", help="an Overture release, such as 2026-11-18.0")
    parser.add_argument("--osm", action="store_true", help="also run on tiles built from OSM")
    args = parser.parse_args()
    release = args.release or newest()[-1]
    image()

    every = cases()
    results: dict[tuple[str, Case], tuple[bool, str]] = {}
    for city in sorted({c.city for c in every}):
        chosen = [c for c in every if c.city == city]
        folder = built(release, city)
        where = places(folder.parent / "segments.parquet", chosen)
        builds = [("Overture", serve, folder)]
        pbf = OSM / f"{city}.osm.pbf"
        if args.osm and pbf.exists():
            right = regions()[city]["driving_side"] == "right"
            builds.append(("OSM", partial(serve_osm, drive_on_right=right), pbf))
        elif args.osm:
            print(f"{city}: no {pbf}, so no OSM comparison", file=sys.stderr)
        for label, start, what in builds:
            with start(what) as call:
                for case in chosen:
                    results[label, case] = run(call, case, where[case])

    labels = sorted({label for label, _ in results}, reverse=True)
    lines = [f"# Known-answer trips on {release}", "",
             "| Case | Mode | Expect | " + " | ".join(labels) + " |",
             "|---|---|---|" + "---|" * len(labels)]  # fmt: skip
    failed = []
    for case in every:
        cells = []
        for label in labels:
            used, said = results[label, case]
            ok = used == (case.expect == "use")
            cells.append(f"{'pass' if ok else '**FAIL**'}: {said}")
            if label == "Overture" and not ok and not case.issue:
                failed.append(case.name)
        known = f"[known issue]({case.issue})" if case.issue.startswith("http") else case.issue
        name = case.name + (f" ({known})" if known else "")
        lines.append(f"| {name} | {case.mode} | {case.expect} | " + " | ".join(cells) + " |")
    text = "\n".join(lines) + "\n"
    (WORK / "expected.md").write_text(text)
    print(text)
    for name in failed:
        print(f"FAILED: {name}", file=sys.stderr)
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
