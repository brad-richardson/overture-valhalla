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

Both builds use the same Valhalla settings, so differences come from the data. Routes are compared
as OSM ways, since each Overture segment names the OSM way it came from. Ways edited in OSM between
the two snapshots are marked, as those differences are expected. The report goes to
build/check/osm-{city}.md.
"""

import argparse
import os
import subprocess
import sys
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import duckdb
from release import WORK, built, image, regions

from overture_valhalla.compare import (
    BROKEN,
    FASTER,
    REPAIRED,
    REROUTED,
    SAME,
    SLOWER,
    Build,
    Made,
    Trip,
    _link,
    _made,
    kind,
    read_trips,
    serve,
    serve_osm,
)
from overture_valhalla.lookup import Call, NoRoute, ways
from overture_valhalla.releases import pick

HERE = Path(__file__).parent
OSM = HERE.parent / "build" / "osm"
KINDS = [BROKEN, SLOWER, FASTER, REPAIRED, REROUTED, SAME]
SAID = {BROKEN: "no route on Overture", REPAIRED: "no route on OSM",
        SLOWER: "slower on Overture", FASTER: "faster on Overture"}  # fmt: skip


def travel(call: Call, trips: list[Trip]) -> dict[str, tuple[float, float, list[int]] | None]:
    """Seconds, km and the Valhalla way ids of each trip. None where there is no way there."""

    def one(trip: Trip):
        body = {"locations": [{"lon": x, "lat": y} for x, y in (trip.start, trip.end)],
                "costing": trip.mode, "directions_type": "none"}  # fmt: skip
        try:
            found = call("route", body)
        except NoRoute:
            return None
        summary = found["trip"]["summary"]
        return summary["time"], summary["length"], ways(call, found, trip.mode)

    with ThreadPoolExecutor(os.cpu_count()) as pool:
        return dict(zip((t.id for t in trips), pool.map(one, trips)))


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
              FROM read_parquet('{folder.parent / "segments.parquet"}'))
        WHERE s.dataset = 'OpenStreetMap' AND s.record_id LIKE 'w%'
          AND coalesce(s.property, '') = ''""")  # fmt: skip
    of: dict[int, list[int]] = {}
    for valhalla, way in con.execute(
        f"""SELECT m.way_id, o.way FROM read_parquet('{folder / "way_map.parquet"}') m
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
    image()

    folder = built(release, args.city)
    trips = read_trips(HERE / "trips" / f"{args.city}.csv")
    with serve(folder) as call:
        ours = travel(call, trips)
    with serve_osm(pbf) as call:
        theirs = travel(call, trips)

    of, versions, names, made_from = overture_ways(folder)
    build = Build(folder)

    def made(found, convert) -> Made | None:
        if found is None:
            return None
        seconds, km, ids = found
        return Made(seconds, km, tuple(dict.fromkeys(w for i in ids for w in convert(i))))

    results = []
    for trip in trips:
        osm = made(theirs[trip.id], lambda w: [w])
        ovt = made(ours[trip.id], lambda w: of.get(w, []))
        results.append((trip, kind(osm, ovt), osm, ovt))

    shown = [r for r in results if r[1] != SAME]
    wanted = {w for _, _, a, b in shown for m in (a, b) if m for w in m.segments}
    current = osm_versions(pbf, wanted)

    # Why Overture's route left out a way OSM's took: what our build gave its segments, per mode.
    why: dict[tuple[str, int], str] = {}
    newest = max(versions)
    for mode in {t.mode for t, _, _, _ in shown}:
        left = {w for t, _, osm, ovt in shown if t.mode == mode and osm
                for w in set(osm.segments) - set(ovt.segments if ovt else ())}  # fmt: skip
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
        only = [w for w in a.segments if w not in rest]
        only.sort(key=lambda w: (mode, w) not in why)  # those with a reason first
        out = []
        for way in only[:8]:
            notes = [why[mode, way]] if (mode, way) in why else []
            if way in versions and current.get(way, versions[way]) != versions[way]:
                notes.append("edited since")
            out.append(f"[{names.get(way) or way}](https://www.openstreetmap.org/way/{way})"
                       + (f" ({', '.join(notes)})" if notes else ""))  # fmt: skip
        return ", ".join(out) + (f" and {len(only) - 8} more" if len(only) > 8 else "")

    count = Counter((t.mode, k) for t, k, _, _ in results)
    modes = sorted({t.mode for t in trips})
    lines = [f"# Overture {release} against OSM, {args.city}", "",
             f"{len(trips)} trips. Times compare Overture's route to the route on OSM.", "",
             "| Mode | " + " | ".join(KINDS) + " |", "|---|" + "---|" * len(KINDS)]  # fmt: skip
    for mode in modes:
        lines.append(f"| {mode} | " + " | ".join(str(count[mode, k]) for k in KINDS) + " |")
    for k in KINDS[:-1]:
        group = sorted((r for r in results if r[1] == k),
                       key=lambda r: -abs((r[3].seconds if r[3] else 0) - (r[2].seconds if r[2] else 0)))  # fmt: skip
        if not group:
            continue
        lines += ["", f"## {k.capitalize()}: {SAID.get(k, k)} ({len(group)})", ""]
        for trip, _, osm, ovt in group[: args.most]:
            lines.append(
                f"- **{trip.id}** ({_link(trip)}): OSM {_made(osm)}, Overture {_made(ovt)}"
            )
            if only := ways_only(osm, ovt, trip.mode):
                lines.append(f"  - only on OSM's route: {only}")
            if only := ways_only(ovt, osm, trip.mode):
                lines.append(f"  - only on Overture's route: {only}")
    text = "\n".join(lines) + "\n"
    (WORK / f"osm-{args.city}.md").write_text(text)
    for trip, _, osm, ovt in (r for r in results if r[0].id in args.trip):
        sides = [("OSM", osm, ovt), ("Overture", ovt, osm)]
        only = [(side, w) for side, a, b in sides if a for w in a.segments
                if w not in (set(b.segments) if b else set())]  # fmt: skip
        tags = osm_tags(pbf, {w for _, w in only})
        rows = [f"{side}\t{w}\t{names.get(w, '')}\t{tags.get(w, '(not in the OSM file)')}"
                for side, w in only]  # fmt: skip
        (WORK / f"osm-{args.city}-{trip.id}.tsv").write_text("\n".join(rows) + "\n")
    print(text)
    return 0


if __name__ == "__main__":
    sys.exit(main())
