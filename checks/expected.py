"""Make the trips in checks/expected.toml, and check each one went the way it should.

    uv run python checks/expected.py                  # the newest Overture release
    uv run python checks/expected.py 2026-11-18.0
    uv run python checks/expected.py --osm            # and on Valhalla built from OSM

With --osm, the same trips also run on tiles Valhalla builds from build/osm/{city}.osm.pbf. A case
that fails there too may be a wrong case rather than a problem in Overture's data. The report goes
to build/check/expected.md. Unexpected failures on Overture's data make the command fail.
"""

import argparse
import json
import math
import sys
import tomllib
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import NamedTuple

import duckdb
from release import WORK, built

from overture_valhalla.compare import valid_depart
from overture_valhalla.lookup import Call, NoRoute, _decode
from overture_valhalla.releases import pick
from overture_valhalla.runtime import VERSION, build_image, serve, serve_osm

HERE = Path(__file__).parent
OSM = HERE.parent / "build" / "osm"
SNAP_M = 5  # how near the trip must start and end to the points asked for
SLACK = 1.1, 20  # how much longer than the way along the segment a trip may be, and still use it


class Section(NamedTuple):
    segment: str
    along: tuple[float, float]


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
    turn: Section | None = None
    depart: str = ""


class Point(NamedTuple):
    start: tuple[float, float]
    end: tuple[float, float]
    meters: float
    interval: bytes


def section(name: str, data: dict) -> Section:
    along = data.get("along")
    if (
        not isinstance(along, list)
        or len(along) != 2
        or along[0] == along[1]
        or not all(type(x) in (int, float) and 0 <= x <= 1 for x in along)
    ):
        raise SystemExit(f"{name}: along needs two distinct fractions between 0 and 1")
    return Section(data["segment"], tuple(along))


def cases() -> list[Case]:
    found = tomllib.loads((HERE / "expected.toml").read_text())["case"]
    result = []
    names = set()
    for c in found:
        if not c["name"].strip() or c["name"] in names:
            raise SystemExit(f"missing or duplicate case name {c['name']!r}")
        names.add(c["name"])
        if c["expect"] not in ("use", "avoid"):
            raise SystemExit(f"{c['name']}: expect must be use or avoid")
        failure = c.get("known_failure")
        if failure and (
            not c.get("issue")
            or failure == c["expect"]
            or failure not in ("use", "avoid", "off_target")
        ):
            raise SystemExit(f"{c['name']}: check known_failure and its issue")
        depart = c.get("depart", "")
        if "depart" in c and not valid_depart(depart):
            raise SystemExit(f"{c['name']}: quote depart as YYYY-MM-DDTHH:MM local time")
        turn = section(c["name"], c["turn"]) if "turn" in c else None
        result.append(Case(c["name"], c["city"], c["mode"], *section(c["name"], c), c["expect"],
                           tuple(c.get("options", {}).items()), c.get("issue", ""), failure or "",
                           turn, depart))  # fmt: skip
    return result


def places(segments: Path, chosen: list[Case]) -> dict[Case, Point]:
    """Clip the road or pair of roads in travel order. A turn needs a shared connector."""
    found = {}
    with duckdb.connect() as con:
        con.execute("LOAD spatial; SET geometry_always_xy = true")
        for case in chosen:
            sections = [Section(case.segment, case.along)]
            if case.turn:
                sections.append(case.turn)
            row = con.execute(
                """WITH wanted AS (
                       SELECT leg.segment AS id, leg.along[1] AS a, leg.along[2] AS b, i
                       FROM unnest(?) WITH ORDINALITY AS t(leg, i)),
                   clipped AS (
                       SELECT i, ST_LineSubstring(geometry, least(a, b), greatest(a, b)) AS part,
                              a > b AS reverse_it,
                              [c.connector_id FOR c IN connectors
                               IF c."at" = IF(i = 1, b, a)] AS junction
                       FROM wanted JOIN read_parquet(?) USING (id)),
                   parts AS (
                       SELECT list(IF(reverse_it, ST_Reverse(part), part) ORDER BY i) AS p,
                              list(junction ORDER BY i) AS j
                       FROM clipped HAVING count(*) = ? AND count(DISTINCT i) = count(*)),
                   path AS (
                       SELECT IF(len(p) = 1, p[1], ST_LineMerge(ST_Collect(p), true)) AS line
                       FROM parts WHERE len(p) = 1 OR (list_has_any(j[1], j[2])
                           AND ST_Equals(ST_EndPoint(p[1]), ST_StartPoint(p[2]))))
                   SELECT ST_X(ST_StartPoint(line)), ST_Y(ST_StartPoint(line)),
                          ST_X(ST_EndPoint(line)), ST_Y(ST_EndPoint(line)),
                          ST_Length_Spheroid(line), ST_AsWKB(line)
                   FROM path WHERE ST_GeometryType(line) = 'LINESTRING'""",
                [[s._asdict() for s in sections], str(segments), len(sections)],
            ).fetchone()
            if row is not None:
                found[case] = Point((row[0], row[1]), (row[2], row[3]), row[4], row[5])
    return found


def run(call: Call, case: Case, point: Point) -> tuple[str, str]:
    """Check the route geometry against the requested interval, including partial segments."""
    body = {"locations": [{"lon": x, "lat": y} for x, y in (point.start, point.end)],
            "costing": case.mode, "directions_type": "none"}  # fmt: skip
    if case.depart:
        body["date_time"] = {"type": 1, "value": case.depart}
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


def evidence(folder: Path, tiles: Path, chosen: list[Case]) -> dict:
    """Retain the ordered source rules, interpretation and native counts for the case roads."""
    segments = {case.segment for case in chosen}
    segments.update(case.turn.segment for case in chosen if case.turn)
    manifest = json.loads((tiles / "graph/manifest.json").read_text())
    inputs = json.loads((folder / "manifest.json").read_text())
    if manifest["build_id"] != inputs["build_id"]:
        raise ValueError("case tiles do not match the build")
    paths = [folder.parent / "segments.parquet", folder / "inferences.parquet"]
    with duckdb.connect() as con:
        rules = dict(
            con.execute(
                "SELECT id, access_restrictions FROM read_parquet(?) WHERE id IN (SELECT unnest(?))",
                [str(paths[0]), sorted(segments)],
            ).fetchall()
        )
        inferred = dict(
            con.execute(
                """SELECT segment_id, list(reason ORDER BY reason) FROM read_parquet(?)
               WHERE segment_id IN (SELECT unnest(?)) GROUP BY segment_id""",
                [str(paths[1]), sorted(segments)],
            ).fetchall()
        )
    return {
        "build_id": manifest["build_id"],
        "coverage": manifest["tiles"]["coverage"],
        "timezone_sha256": manifest["tiles"].get("timezone_sha256"),
        "segments": {
            key: {"access_restrictions": rules[key], "inferences": inferred.get(key, [])}
            if key in rules
            else None
            for key in sorted(segments)
        },
    }


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("release", nargs="?", help="an Overture release, such as 2026-12-16.0")
    parser.add_argument(
        "--evidence",
        action="store_true",
        help="check native tile coverage and save source rules for the cases",
    )
    parser.add_argument("--osm", action="store_true", help="also run on tiles built from OSM")
    parser.add_argument("--city", help="only check this city")
    parser.add_argument("--case", help="only check this case by its exact name")
    args = parser.parse_args()
    every = [c for c in cases() if (args.city is None or c.city == args.city)
             and (args.case is None or c.name == args.case)]  # fmt: skip
    if not every:
        parser.error("no matching cases")
    release = args.release or pick()
    build_image()

    observations = {}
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
            timed = any(c.depart for c in chosen)
            inspect = args.evidence and label == "Overture"
            with TemporaryDirectory() as work:
                tiles = Path(work) / "tiles"
                options = {"coverage": True, "tiles": tiles} if inspect else {}
                with start(what, timezones=timed, **options) as call:
                    if inspect:
                        observations[city] = evidence(folder, tiles, chosen)
                    for case in chosen:
                        if case in where:
                            results[label, case] = run(call, case, where[case])
                        else:
                            detail = f"segment `{case.segment}` missing"
                            if case.turn:
                                detail = (
                                    f"check turn from `{case.segment}` to `{case.turn.segment}`"
                                )
                            results[label, case] = ("stale", detail)

    labels = sorted({label for label, _ in results}, reverse=True)
    lines = [f"# Known-answer trips on {release}", "",
             (f"Use and avoidance are inferred from shape and length with a {SNAP_M} m tolerance. "
              "Nearby roads can share the same geometry."), "",
             "| Case | City | Mode | Local departure | Expect | " + " | ".join(labels) + " |",
             "|---|---|---|---|---|" + "---|" * len(labels)]  # fmt: skip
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
        lines.append(f"| {name} | {case.city} | {case.mode} | {case.depart or '—'} | "
                     f"{case.expect} | " + " | ".join(cells) + " |")  # fmt: skip
    if observations:
        lines.extend(
            [
                "",
                "## Tile coverage",
                "",
                "Counts include node copies at different hierarchy levels. A dash means time zones were disabled.",
                "See `expected.json` for ordered access rules, conversion decisions and time zone hashes.",
                "",
                "| City | Node records | Without admin | Without time zone |",
                "|---|---:|---:|---:|",
            ]
        )
        for city, details in observations.items():
            counts = details["coverage"]
            missing = counts["without_timezone"] if details["timezone_sha256"] else "—"
            lines.append(
                f"| {city} | {counts['node_records']} | {counts['without_admin']} | {missing} |"
            )
        data = {"release": release, "valhalla": VERSION, "areas": observations}
        (WORK / "expected.json").write_text(json.dumps(data, indent=2) + "\n")
    text = "\n".join(lines) + "\n"
    (WORK / "expected.md").write_text(text)
    print(text)
    for name in failed:
        print(f"FAILED: {name}", file=sys.stderr)
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
