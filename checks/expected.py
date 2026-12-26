"""Make the trips in checks/expected.toml, and check each one went the way it should.

    uv run python checks/expected.py                  # the newest Overture release
    uv run python checks/expected.py 2026-11-18.0
    uv run python checks/expected.py --osm            # and on Valhalla built from OSM

With --osm, the same trips also run on tiles Valhalla builds from build/osm/{city}.osm.pbf. A case
that fails there too may be a wrong case rather than a problem in Overture's data. The report goes
to build/check/expected.md. Unexpected failures on Overture's data make the command fail.
"""

import argparse
import math
import sys
import tomllib
from pathlib import Path
from typing import NamedTuple

import duckdb
from release import WORK, built

from overture_valhalla.compare import build_image, serve, serve_osm
from overture_valhalla.lookup import Call, NoRoute, _decode
from overture_valhalla.releases import pick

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
    known_failure: str = ""


class Point(NamedTuple):
    start: tuple[float, float]
    end: tuple[float, float]
    meters: float
    interval: bytes


def cases() -> list[Case]:
    found = tomllib.loads((HERE / "expected.toml").read_text())["case"]
    for c in found:
        if c["expect"] not in ("use", "avoid"):
            raise SystemExit(f"{c['name']}: expect must be use or avoid")
        failure = c.get("known_failure")
        if failure and (
            not c.get("issue")
            or failure == c["expect"]
            or failure not in ("use", "avoid", "off_target")
        ):
            raise SystemExit(f"{c['name']}: check known_failure and its issue")
    return [Case(c["name"], c["city"], c["mode"], c["segment"], tuple(c["along"]), c["expect"],
                 tuple(c.get("options", {}).items()), c.get("issue", ""), c.get("known_failure", ""))
            for c in found]  # fmt: skip


def places(segments: Path, chosen: list[Case]) -> dict[Case, Point]:
    """Where each case starts and ends, and how far that is along its segment."""
    con = duckdb.connect()
    con.execute("LOAD spatial; SET geometry_always_xy = true")
    found = {}
    for case in chosen:
        a, b = case.along
        row = con.execute(
            """WITH section AS (
                   SELECT ST_LineSubstring(geometry, ?, ?) part FROM read_parquet(?) WHERE id = ?)
               SELECT ST_X(ST_StartPoint(line)), ST_Y(ST_StartPoint(line)),
                      ST_X(ST_EndPoint(line)), ST_Y(ST_EndPoint(line)),
                      ST_Length_Spheroid(line), ST_AsWKB(line)
               FROM (SELECT IF(?, ST_Reverse(part), part) line FROM section)""",
            [min(a, b), max(a, b), str(segments), case.segment, a > b],
        ).fetchone()
        if row is not None:
            found[case] = Point((row[0], row[1]), (row[2], row[3]), row[4], row[5])
    return found


def run(call: Call, case: Case, point: Point) -> tuple[str, str]:
    """Check the route geometry against the requested interval, including partial segments."""
    body = {"locations": [{"lon": x, "lat": y} for x, y in (point.start, point.end)],
            "costing": case.mode, "directions_type": "none"}  # fmt: skip
    if case.options:
        body["costing_options"] = {case.mode: dict(case.options)}
    try:
        trip = call("route", body)["trip"]
    except NoRoute:
        return "no_route", "no route"
    shape = [p for leg in trip["legs"] for p in _decode(leg["shape"])]
    if len(shape) < 2:
        return "unclear", "missing route shape"

    # These are short trips. Scale degrees to local meters around the requested segment.
    # A detour can start and end on that same segment, so compare the interval in between.
    kx = 111320 * math.cos(math.radians((point.start[1] + point.end[1]) / 2))
    with duckdb.connect() as con:
        con.execute("LOAD spatial")
        off, stayed, covered = con.execute(
            """WITH lines AS (
                   SELECT ST_Scale(ST_MakeLine([ST_Point(p[1], p[2]) FOR p IN ?]), ?, 110540) route,
                          ST_Scale(ST_GeomFromWKB(?), ?, 110540) part)
               SELECT greatest(ST_Distance(ST_StartPoint(route), ST_StartPoint(part)),
                               ST_Distance(ST_EndPoint(route), ST_EndPoint(part))),
                      ST_CoveredBy(route, ST_Buffer(part, ?)),
                      ST_CoveredBy(part, ST_Buffer(route, ?))
               FROM lines""",
            [shape, kx, point.interval, kx, SNAP_M, SNAP_M],
        ).fetchone()
    meters = trip["summary"]["length"] * 1000
    detail = f"{meters:,.0f} m for {point.meters:,.0f} m along it"
    if off > SNAP_M:
        return "off_target", f"{detail}, starting or ending {off:,.0f} m away"
    short = meters <= point.meters * SLACK[0] + SLACK[1]
    if stayed and covered and short:
        return "use", detail
    if not stayed and not covered and not short:
        return "avoid", detail
    return "unclear", f"{detail}, inconclusive shape or length"


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("release", nargs="?", help="an Overture release, such as 2026-12-16.0")
    parser.add_argument("--osm", action="store_true", help="also run on tiles built from OSM")
    args = parser.parse_args()
    release = args.release or pick()
    build_image()

    every = cases()
    results: dict[tuple[str, Case], tuple[str, str]] = {}
    for city in sorted({c.city for c in every}):
        chosen = [c for c in every if c.city == city]
        folder = built(release, city)
        where = places(folder.parent / "segments.parquet", chosen)
        builds = [("Overture", serve, folder)]
        pbf = OSM / f"{city}.osm.pbf"
        if args.osm and pbf.exists():
            builds.append(("OSM", serve_osm, pbf))
        elif args.osm:
            print(f"{city}: no {pbf}, so no OSM comparison", file=sys.stderr)
        for label, start, what in builds:
            with start(what) as call:
                for case in chosen:
                    if case in where:
                        results[label, case] = run(call, case, where[case])
                    else:
                        results[label, case] = ("stale", f"segment `{case.segment}` missing")

    labels = sorted({label for label, _ in results}, reverse=True)
    lines = [f"# Known-answer trips on {release}", "",
             (f"Use and avoidance are inferred from shape and length with a {SNAP_M} m tolerance. "
              "Nearby roads can share the same geometry."), "",
             "| Case | Mode | Expect | " + " | ".join(labels) + " |",
             "|---|---|---|" + "---|" * len(labels)]  # fmt: skip
    failed = []
    for case in every:
        cells = []
        for label in labels:
            if (label, case) not in results:
                cells.append("not run")
                continue
            outcome, said = results[label, case]
            if outcome == case.expect:
                status = "pass"
                if label == "Overture" and case.known_failure:
                    status = "unexpected pass"
            elif label == "Overture" and outcome == case.known_failure:
                status = "known failure"
            else:
                status = "**FAIL**"
                if label == "Overture":
                    failed.append(case.name)
            cells.append(f"{status} ({outcome}): {said}")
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
