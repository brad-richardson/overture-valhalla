"""Make the same trips on Overture's data and on Valhalla built from OSM, and show where they differ.

    uv run python checks/osm.py luxembourg

Needs Docker, osmium (https://osmcode.org/osmium-tool/) and build/osm/{city}.osm.pbf, from close to the
release's date. For Luxembourg, Geofabrik's extract will do as it is:

    mkdir -p build/osm
    curl -L -o build/osm/luxembourg.osm.pbf \\
        https://download.geofabrik.de/europe/luxembourg-latest.osm.pbf

For a city, cut it from the extract of a larger area:

    osmium extract -b -71.25,42.25,-70.95,42.45 --strategy smart \\
        -S types=multipolygon,boundary massachusetts-latest.osm.pbf -o build/osm/boston.osm.pbf

Valhalla's own build needs whole boundaries for the country and state the city is in, which is
what `--strategy smart` keeps. One run can cut several cities: see osmium's `--config`.

The report compares travel times, distances and route shapes. Where available, Overture source
records link segments to OSM ways for investigation. Ways edited in OSM between
the two snapshots are marked, as those differences are expected. The report goes to
build/check/osm-{city}.md.
"""

import argparse
import subprocess
import sys
from pathlib import Path

import duckdb
from release import WORK, built, regions

from overture_valhalla.compare import (
    BROKEN,
    DISTANCE,
    FASTER,
    NEITHER,
    REPAIRED,
    SLOWER,
    WITHIN,
    Build,
    Change,
    Made,
    _link,
    _made,
    comparison_table,
    read_trips,
    trace_trips,
)
from overture_valhalla.releases import pick
from overture_valhalla.runtime import build_image, serve, serve_osm
from overture_valhalla.sql import literal, quote

HERE = Path(__file__).parent
OSM = HERE.parent / "build" / "osm"
HEADINGS = {
    BROKEN: "No route on Overture",
    SLOWER: "Slower on Overture",
    FASTER: "Faster on Overture",
    REPAIRED: "No route on OSM",
    DISTANCE: "Distance changed within the time limit",
}


def overture_ways(folder: Path):
    """For Overture's tiles: OSM ways of each Valhalla way, OSM way versions, road names, and the
    segments made from each OSM way.

    A segment can join several OSM ways end to end, so a Valhalla way maps to those on its part.
    """
    con = duckdb.connect()
    con.execute(f"""CREATE VIEW osm AS SELECT id, names.primary AS name,
        split_part(s.record_id, '@', 1)[2:]::BIGINT AS way, split_part(s.record_id, '@', 2) AS v,
        coalesce(s.between[1], 0) AS lo, coalesce(s.between[2], 1) AS hi
        FROM (SELECT id, names, unnest(sources) AS s
              FROM read_parquet({quote(literal(folder.parent / "segments.parquet"))}, hive_partitioning=false))
        WHERE s.dataset = 'OpenStreetMap' AND s.record_id LIKE 'w%'
          AND coalesce(s.property, '') = ''""")  # fmt: skip
    of: dict[int, list[int]] = {}
    for valhalla, way in con.execute(
        f"""SELECT m.way_id, o.way FROM read_parquet({quote(literal(folder / "way_map.parquet"))}, hive_partitioning=false) m
            JOIN osm o ON o.id = m.segment_id AND o.lo < m.to_frac AND o.hi > m.from_frac
            ORDER BY m.way_id, o.lo"""
    ).fetchall():
        of.setdefault(valhalla, []).append(way)
    versions, names, made = {}, {}, {}
    for way, v, name, ids in con.execute(
        "SELECT way, any_value(v), any_value(name), list(DISTINCT id) FROM osm GROUP BY 1"
    ).fetchall():
        versions[way] = int(v) if v.isdigit() else 0
        names[way] = name or ""
        made[way] = ids
    return of, versions, names, made


def osm_versions(pbf: Path, wanted: set[int]) -> dict[int, int]:
    """The version of each wanted way in the OSM file."""
    found = {}
    with subprocess.Popen(["osmium", "cat", "-t", "way", "-f", "opl", "--no-progress", pbf],
                          stdout=subprocess.PIPE, text=True) as done:  # fmt: skip
        for line in done.stdout:
            way, version = line.split(" ", 2)[:2]
            if (way := int(way[1:])) in wanted:
                found[way] = int(version[1:])
    return found


def both_ways(tags: str, mode: str) -> bool:
    """Whether OSM tags (key=value,...) let this mode travel both ways."""
    found = dict(t.split("=", 1) for t in tags.split(",") if "=" in t)
    key = {"bicycle": "oneway:bicycle", "pedestrian": "oneway:foot"}.get(mode)
    if key and key in found:
        return found[key] == "no"
    if mode == "pedestrian":
        return True  # in OSM, oneway is for vehicles unless it says otherwise
    implied = found.get("highway") == "motorway" or found.get("junction") in (
        "roundabout",
        "circular",
    )
    return found.get("oneway", "yes" if implied else "no") == "no"


def osm_tags(pbf: Path, wanted: set[int]) -> dict[int, str]:
    """The tags of each wanted way in the OSM file, as key=value pairs."""
    if not wanted:
        return {}
    done = subprocess.run(["osmium", "getid", "-f", "opl", "--no-progress", pbf,
                           *(f"w{w}" for w in wanted)], check=False, capture_output=True, text=True)  # fmt: skip
    found = {}
    for line in done.stdout.splitlines():
        fields = {f[0]: f[1:] for f in line.split(" ")}
        found[int(fields["w"])] = fields.get("T", "").replace("%20%", " ")
    return found


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("city", nargs="?", default="luxembourg", choices=sorted(regions()))
    parser.add_argument(
        "--release", help="an Overture release, such as 2026-12-16.0. Default: newest"
    )
    parser.add_argument("--most", type=int, default=15, help="trips to show in each kind")
    parser.add_argument("--trip", action="append", default=[],
                        help="also write every way only one route uses, with its OSM tags")  # fmt: skip
    args = parser.parse_args()
    pbf = OSM / f"{args.city}.osm.pbf"
    if not pbf.exists():
        raise SystemExit(f"no {pbf}: see the top of {__file__}")
    release = args.release or pick()
    build_image()

    folder = built(release, args.city)
    trips = read_trips(HERE / "trips" / f"{args.city}.csv")
    timed = any(t.depart for t in trips)
    with serve(folder, timezones=timed) as call:
        ours = trace_trips(call, trips, folder / "way_map.parquet")
    with serve_osm(pbf, timezones=timed) as call:
        theirs = trace_trips(call, trips)

    of, versions, names, made_from = overture_ways(folder)
    build = Build(folder)

    results = []
    for trip in trips:
        ovt = ours[trip.id]
        if ovt:
            ids = tuple(w for i in ovt.segments for w in of.get(i, []))
            ovt = ovt._replace(segments=ids)
        results.append(Change(trip, theirs[trip.id], ovt))

    shown = [c for c in results if c.kind not in (WITHIN, NEITHER)]
    wanted = {w for c in shown for m in (c.old, c.new) if m for w in m.segments}
    current = osm_versions(pbf, wanted)

    # Why Overture's route left out a way OSM's took: what our build gave its segments, per mode.
    why: dict[tuple[str, int], str] = {}
    newest = max(versions)
    for mode in {c.trip.mode for c in shown}:
        left = {w for c in shown if c.trip.mode == mode and c.old
                for w in set(c.old.segments) - set(c.new.segments if c.new else ())}  # fmt: skip
        given = build.segments({i for w in left for i in made_from.get(w, [])}, mode)
        tags = osm_tags(pbf, left)
        for way in left:
            parts = [given[i] for i in made_from.get(way, []) if i in given]
            if way not in made_from:
                # Ids only grow, so a way newer than every one Overture has was added since.
                why[mode, way] = "added to OSM since" if way > newest else "not in Overture"
            elif not parts:
                why[mode, way] = "left out of our build"
            elif all(p.forward == 0 and p.backward == 0 for p in parts):
                why[mode, way] = f"closed to {mode}"
            elif any(p.forward == 0 or p.backward == 0 for p in parts) and both_ways(
                tags.get(way, ""), mode
            ):
                why[mode, way] = f"one way for {mode}, both ways in OSM"
            elif any(p.destination > 0 for p in parts):
                why[mode, way] = "destination only"

    def ways_only(a: Made | None, b: Made | None, mode: str) -> str:
        if not a:
            return ""
        rest = set(b.segments) if b else set()
        only = [w for w in dict.fromkeys(a.segments) if w not in rest]
        only.sort(key=lambda w: (mode, w) not in why)  # those with a reason first
        out = []
        for way in only[:8]:
            notes = [why[mode, way]] if (mode, way) in why else []
            if way in versions and current.get(way, versions[way]) != versions[way]:
                notes.append("edited since")
            out.append(f"[{names.get(way) or way}](https://www.openstreetmap.org/way/{way})"
                       + (f" ({', '.join(notes)})" if notes else ""))  # fmt: skip
        return ", ".join(out) + (f" and {len(only) - 8} more" if len(only) > 8 else "")

    lines = [
        f"# Overture {release} against OSM, {args.city}",
        "",
        "The baseline is Valhalla built from OSM. The second build uses Overture.",
        "",
        *comparison_table({args.city: results}),
        "",
        "Each trip is listed under at most one heading below. Time takes priority over distance.",
    ]
    for k, heading in HEADINGS.items():
        group = sorted(
            (c for c in shown if c.kind == k),
            key=lambda c: -abs((c.new.seconds if c.new else 0) - (c.old.seconds if c.old else 0)),
        )
        if not group:
            continue
        lines += ["", f"## {heading} ({len(group)})", ""]
        for trip, osm, ovt, _ in group[: args.most]:
            lines.append(
                f"- **{trip.id}** ({_link(trip)}): OSM {_made(osm)}, Overture {_made(ovt)}"
            )
            if only := ways_only(osm, ovt, trip.mode):
                lines.append(f"  - only on OSM's route: {only}")
            if only := ways_only(ovt, osm, trip.mode):
                lines.append(f"  - only on Overture's route: {only}")
    text = "\n".join(lines) + "\n"
    (WORK / f"osm-{args.city}.md").write_text(text)
    for trip, osm, ovt, _ in (c for c in results if c.trip.id in args.trip):
        sides = [("OSM", osm, ovt), ("Overture", ovt, osm)]
        only = [(side, w) for side, a, b in sides if a for w in dict.fromkeys(a.segments)
                if w not in (set(b.segments) if b else set())]  # fmt: skip
        tags = osm_tags(pbf, {w for _, w in only})
        rows = [f"{side}\t{w}\t{names.get(w, '')}\t{tags.get(w, '(not in the OSM file)')}"
                for side, w in only]  # fmt: skip
        (WORK / f"osm-{args.city}-{trip.id}.tsv").write_text("\n".join(rows) + "\n")
    print(text)
    return 0


if __name__ == "__main__":
    sys.exit(main())
