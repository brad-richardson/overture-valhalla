"""Make the same trips on two builds, and say which changed and which segments are behind it.

The two builds can be two Overture releases, or your own data before and after an edit. Causes are
read from the files `build` writes, so they are about what Valhalla was given, however the sources
looked.
"""

from __future__ import annotations

import csv
import os
import subprocess
import time
import uuid
from collections import defaultdict
from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from pathlib import Path
from statistics import median
from typing import NamedTuple

import duckdb

from .lookup import Call, NoRoute, ValhallaError, http, ways
from .rules import BIKE, BUS, CAR, FOOT, TRUCK

VERSION = os.environ.get("VALHALLA_VERSION", "3.9.3")
BUILDER, STOCK = f"overture-valhalla-builder:{VERSION}", f"ghcr.io/valhalla/valhalla:{VERSION}"
BIT = {"auto": CAR, "truck": TRUCK, "bus": BUS, "bicycle": BIKE, "pedestrian": FOOT}
# A trip is flagged if it differs by more than both of these.
SHARE, SECONDS, KM = 0.10, 60, 0.5
BROKEN, SLOWER, FASTER, REPAIRED, REROUTED, SAME = (
    "broken", "slower", "faster", "repaired", "rerouted", "same",
)  # fmt: skip


class Trip(NamedTuple):
    id: str
    mode: str
    start: tuple[float, float]
    end: tuple[float, float]


class Made(NamedTuple):
    """A trip on one of the builds."""

    seconds: float
    km: float
    segments: tuple[str, ...]


class Change(NamedTuple):
    trip: Trip
    kind: str
    old: Made | None
    new: Made | None
    causes: tuple[tuple[str, tuple[str, ...]], ...]  # segment id, what changed


def read_trips(path: Path) -> list[Trip]:
    with open(path, newline="", encoding="utf-8") as f:
        return [
            Trip(r["id"], r["mode"], (float(r["from_lon"]), float(r["from_lat"])),
                 (float(r["to_lon"]), float(r["to_lat"])))
            for r in csv.DictReader(f)
        ]  # fmt: skip


def _docker(*args: str | Path) -> str:
    done = subprocess.run(["docker", *map(str, args)], check=False, capture_output=True, text=True)
    if done.returncode:
        raise ValhallaError(f"docker {args[0]} failed:\n{(done.stdout + done.stderr)[-2000:]}")
    return done.stdout.strip()


@contextmanager
def serve(built: Path) -> Iterator[Call]:
    """Make tiles from the files `build` wrote, and run Valhalla on them until done."""
    name = f"overture-valhalla-compare-{uuid.uuid4().hex[:8]}"
    # Trips are made without a time of day, so rules about one do not need time zones.
    make = ["-e", "TIMEZONES=0", "-v", f"{built.resolve()}:/load:ro", BUILDER]
    with _service(name, make) as call:
        yield call


# The same settings as docker/build_tiles.sh, so the two builds differ only in their data. Valhalla
# takes the driving side only from an admin database, so where traffic keeps left, one is built from
# the boundaries in the OSM file. Its country rules for who may use what are left off, as here.
_OSM = """mkdir -p /tiles/graph
valhalla_build_config --mjolnir-tile-dir /tiles/graph --mjolnir-tile-extract '' \\
  --mjolnir-traffic-extract '' --mjolnir-admin {admin} --mjolnir-timezone '' \\
  --mjolnir-data-processing-apply-country-overrides False \\
  --mjolnir-concurrency "$(nproc)" > /tiles/valhalla.json
{admins}valhalla_build_tiles -c /tiles/valhalla.json /osm.pbf"""


@contextmanager
def serve_osm(pbf: Path, drive_on_right: bool = True) -> Iterator[Call]:
    """Make tiles with Valhalla's own build from an OSM file, and run Valhalla on them until done.

    For comparison only: this is how Valhalla is usually built, which Overture data should match.
    Where traffic keeps left, the file needs the country's boundary, complete.
    """
    name = f"overture-valhalla-compare-{uuid.uuid4().hex[:8]}"
    if drive_on_right:
        script = _OSM.format(admin="''", admins="")
    else:
        script = _OSM.format(admin="/tiles/admin.sqlite",
                             admins="valhalla_build_admins -c /tiles/valhalla.json /osm.pbf\n")  # fmt: skip
    make = ["-v", f"{pbf.resolve()}:/osm.pbf:ro", "--entrypoint", "bash", STOCK, "-c", script]
    with _service(name, make) as call:
        yield call


@contextmanager
def _service(name: str, make: list[str]) -> Iterator[Call]:
    try:
        _docker("run", "--rm", "--name", name, "-v", f"{name}:/tiles", *make)
        _docker("run", "-d", "--name", name, "-p", "127.0.0.1::8002", "-v", f"{name}:/tiles:ro",
                "--entrypoint", "valhalla_service", STOCK, "/tiles/valhalla.json",
                str(os.cpu_count() or 1))  # fmt: skip
        call = http(f"http://{_docker('port', name, '8002').splitlines()[0]}")
        for _ in range(60):
            try:
                call("status", {})
                break
            except (ValhallaError, OSError):
                time.sleep(0.5)
        else:
            raise ValhallaError(f"Valhalla did not start:\n{_docker('logs', name)[-2000:]}")
        yield call
    finally:
        for what in (["rm", "-f", name], ["volume", "rm", "-f", name]):
            subprocess.run(["docker", *what], check=False, capture_output=True)


def travel(call: Call, way_map: Path, trips: list[Trip]) -> dict[str, Made | None]:
    """Make every trip. None where there is no way to get there."""

    def one(trip: Trip):
        body = {"locations": [{"lon": x, "lat": y} for x, y in (trip.start, trip.end)],
                "costing": trip.mode, "directions_type": "none"}  # fmt: skip
        try:
            found = call("route", body)
        except NoRoute:
            return None
        return found["trip"]["summary"], ways(call, found, trip.mode)

    with ThreadPoolExecutor(os.cpu_count()) as pool:
        made = list(pool.map(one, trips))
    wanted = sorted({w for m in made if m for w in m[1]})
    segment_of = dict(
        duckdb.connect().execute(
            "SELECT way_id, segment_id FROM read_parquet(?) WHERE list_contains(?::BIGINT[], way_id)",
            [str(way_map), wanted],
        ).fetchall()
    )  # fmt: skip
    return {
        t.id: m and Made(m[0]["time"], m[0]["length"], tuple(dict.fromkeys(segment_of[w] for w in m[1])))
        for t, m in zip(trips, made)
    }  # fmt: skip


def kind(old: Made | None, new: Made | None) -> str:
    if not old or not new:
        return SAME if old == new else BROKEN if old else REPAIRED
    for a, b, least, worse, better in (
        (old.seconds, new.seconds, SECONDS, SLOWER, FASTER),
        (old.km, new.km, KM, REROUTED, REROUTED),
    ):
        if abs(b - a) > max(least, SHARE * a):
            return worse if b > a else better
    return SAME


class Segment(NamedTuple):
    """What Valhalla was given for a segment, for one mode."""

    forward: float  # share of its length that is open
    backward: float
    destination: float
    kmh: float
    road_class: int
    use: int
    limits: tuple[str, ...]
    barriers: int  # points that this mode cannot pass
    signals: int  # signals, stops and gates that cost time
    turns: int  # turn restrictions that start here
    joins: int  # places where it meets another segment this mode can use


# The columns used here of the files `build` writes.
TABLES = {
    "ways": ("way_id", "modes_forward", "modes_backward"),
    "waynodes": ("shape_index", "node_id", "lon", "lat"),
    "points": ("node_id", "access"),
    "access": ("way_id", "type", "value", "modes"),
    "restrictions": ("from_way", "via_node", "vias", "to_way"),
}


class Build:
    """The files `build` wrote, ready to ask about segments."""

    def __init__(self, built: Path):
        self.built = built
        self.con = duckdb.connect()
        for table, columns in TABLES.items():
            # A build without, say, turn restrictions has no file for them.
            files = sorted(str(f) for f in built.glob(f"{table}.*.tsv"))
            self.con.execute(
                f"""CREATE VIEW {table} AS SELECT * FROM read_csv({files}, delim='\t', header=true,
                    quote='', escape='', all_varchar=true)"""
                if files
                else f"CREATE TABLE {table} ({', '.join(f'{c} VARCHAR' for c in columns)})"
            )
        self.con.execute(
            f"""CREATE VIEW way_map AS SELECT way_id::VARCHAR AS way_id, segment_id,
                to_frac - from_frac AS part FROM read_parquet('{built}/way_map.parquet')"""
        )
        # Way nodes have no way id. They come in the order of the ways, each starting at index 0.
        self.con.execute(
            """CREATE TABLE nodes AS
               SELECT segment_id, node_id, modes, here,
                      lag(here) OVER (PARTITION BY i ORDER BY line) AS before
               FROM (
                 SELECT line, node_id, lon || ' ' || lat AS here,
                        sum((shape_index = '0')::INT) OVER (ORDER BY line) AS i
                 FROM (SELECT *, row_number() OVER () AS line FROM waynodes))
               JOIN (SELECT way_id, modes_forward::INT | modes_backward::INT AS modes,
                            row_number() OVER () AS i FROM ways) USING (i)
               JOIN way_map USING (way_id)"""
        )

    def segments(self, ids: set[str], mode: str) -> dict[str, Segment]:
        bit = BIT.get(mode, CAR)
        self.con.execute(
            "CREATE OR REPLACE TEMP TABLE mine AS SELECT * FROM way_map "
            "WHERE list_contains(?::VARCHAR[], segment_id)",
            [sorted(ids)],
        )
        rows = self.con.execute(
            f"""WITH
                limits AS (
                  SELECT segment_id, list(DISTINCT type || ':' || value ORDER BY type || ':' || value) l
                  FROM access JOIN mine USING (way_id) WHERE modes::INT & {bit} > 0 GROUP BY 1),
                turns AS (
                  SELECT segment_id, count(DISTINCT (via_node, vias, to_way)) t
                  FROM restrictions r JOIN mine m ON m.way_id = r.from_way GROUP BY 1),
                stops AS (
                  SELECT segment_id, count(DISTINCT node_id) FILTER (access::INT & {bit} = 0) b,
                         count(DISTINCT node_id) FILTER (access::INT & {bit} > 0) c
                  FROM nodes JOIN points USING (node_id)
                  WHERE segment_id IN (SELECT segment_id FROM mine) GROUP BY 1),
                meets AS (
                  SELECT segment_id, count(DISTINCT node_id) j FROM nodes n
                  WHERE segment_id IN (SELECT segment_id FROM mine) AND EXISTS (
                    FROM nodes o WHERE o.node_id = n.node_id AND o.segment_id <> n.segment_id
                    AND o.modes & {bit} > 0) GROUP BY 1)
                SELECT segment_id,
                       sum(part * (modes_forward::INT & {bit} > 0)::INT) / sum(part),
                       sum(part * (modes_backward::INT & {bit} > 0)::INT) / sum(part),
                       sum(part * destination::INT) / sum(part),
                       sum(part * speed::DOUBLE) / sum(part),
                       arg_max(road_class::INT, part), arg_max("use"::INT, part),
                       any_value(l), any_value(b), any_value(c), any_value(t),
                       any_value(j)
                FROM mine JOIN ways USING (way_id) LEFT JOIN limits USING (segment_id)
                LEFT JOIN stops USING (segment_id) LEFT JOIN turns USING (segment_id)
                LEFT JOIN meets USING (segment_id) GROUP BY 1"""
        ).fetchall()
        return {
            r[0]: Segment(*(round(x, 2) for x in r[1:5]), *r[5:7], tuple(r[7] or ()),
                          *(x or 0 for x in r[8:]))
            for r in rows
        }  # fmt: skip

    def left_out(self, ids: set[str]) -> dict[str, str]:
        """Why segments that were in the data did not become roads."""
        return dict(
            self.con.execute(
                f"""SELECT segment_id, string_agg(DISTINCT reason, '; ')
                    FROM read_parquet('{self.built}/skipped.parquet')
                    WHERE list_contains(?::VARCHAR[], segment_id)
                    AND segment_id NOT IN (SELECT segment_id FROM way_map) GROUP BY 1""",
                [sorted(ids)],
            ).fetchall()
        )

    def pieces(self, ids: set[str]) -> list[tuple[str, str, str]]:
        """The straight pieces segments are made of, whichever way they are drawn."""
        return self.con.execute(
            "SELECT DISTINCT segment_id, least(here, before), greatest(here, before) FROM nodes "
            "WHERE before IS NOT NULL AND list_contains(?::VARCHAR[], segment_id)",
            [sorted(ids)],
        ).fetchall()

    def on_same_line(self, other: Build, ids: set[str]) -> set[str]:
        """Segments of `other` whose line is still here, under another id."""
        # Not just the points: a removed straight road has two, and its neighbours still have them.
        pieces = other.pieces(ids)
        self.con.execute("CREATE OR REPLACE TEMP TABLE line (id VARCHAR, a VARCHAR, b VARCHAR)")
        if pieces:
            self.con.executemany("INSERT INTO line VALUES (?, ?, ?)", pieces)
        return {
            r[0]
            for r in self.con.execute(
                """SELECT id FROM line GROUP BY id HAVING count(*) FILTER (
                     (a, b) IN (SELECT (least(here, before), greatest(here, before)) FROM nodes)
                   ) >= 0.9 * count(*)"""
            ).fetchall()
        }


def differences(old: Segment, new: Segment, mode: str) -> list[str]:
    """What changed on a segment, in words. The first is the most likely to matter."""
    found = []
    for way, a, b in (
        ("forward", old.forward, new.forward),
        ("backward", old.backward, new.backward),
    ):
        if a != b:
            found.append(
                f"{mode} {'opened' if b > a else 'closed'} {way}"
                + ("" if {a, b} == {0.0, 1.0} else f" on part of it ({a:.0%} to {b:.0%} open)")
            )
    if new.joins != old.joins:
        found.append(f"{'fewer' if new.joins < old.joins else 'more'} joins with other roads")
    if new.barriers != old.barriers:
        found.append(f"barriers {old.barriers} to {new.barriers}")
    if new.destination != old.destination:
        found.append(f"destination traffic only on {old.destination:.0%} to {new.destination:.0%}")
    if new.limits != old.limits:
        found.append("size, weight or time limits")
    if new.turns != old.turns:
        found.append(f"turn restrictions {old.turns} to {new.turns}")
    if (new.road_class, new.use) != (old.road_class, old.use):
        found.append("road class or use")
    if abs(new.kmh - old.kmh) >= 1:
        found.append(f"speed {old.kmh:.0f} to {new.kmh:.0f} km/h")
    if new.signals != old.signals:
        found.append(f"signals, stops and gates {old.signals} to {new.signals}")
    return found  # fmt: skip


def _seriousness(old: Segment | None, new: Segment | None) -> float:
    """Orders causes. Anything that can stop a trip comes before speed, and large speed changes first."""
    if not old or not new:
        return 2
    can_stop = ("forward", "backward", "destination", "limits", "barriers", "turns", "joins")
    if any(getattr(old, f) != getattr(new, f) for f in can_stop):
        return 2
    return abs(new.kmh - old.kmh) / max(new.kmh, old.kmh, 1)


def compare(old_dir: Path, new_dir: Path, trips: list[Trip]) -> list[Change]:
    """Every trip, with the segments that explain the ones that changed."""
    made = []
    for built in (old_dir, new_dir):
        with serve(built) as call:
            made.append(travel(call, built / "way_map.parquet", trips))
    old, new = made
    kinds = {t.id: kind(old[t.id], new[t.id]) for t in trips}

    causes: dict[str, list[tuple[str, tuple[str, ...]]]] = defaultdict(list)
    builds = Build(old_dir), Build(new_dir)
    for mode in sorted({t.mode for t in trips}):
        changed = [t for t in trips if t.mode == mode and kinds[t.id] != SAME]
        used = {s for t in changed for m in (old[t.id], new[t.id]) if m for s in m.segments}
        if not used:
            continue
        before, after = (b.segments(used, mode) for b in builds)
        gone, added = used - after.keys(), used - before.keys()
        renamed = builds[1].on_same_line(builds[0], gone) | builds[0].on_same_line(builds[1], added)
        reasons = builds[1].left_out(gone)
        what: dict[str, tuple[str, ...]] = {}
        for s in used:
            if s in renamed:
                continue
            if s in gone:
                what[s] = (f"left out: {reasons[s]}" if s in reasons else "no longer in the data",)
            elif s in added:
                what[s] = ("new in the data",)
            elif words := differences(before[s], after[s], mode):
                what[s] = tuple(words)
        for t in changed:
            a, b = (m.segments if m else () for m in (old[t.id], new[t.id]))
            # Segments only one of the two routes uses come first: that is where they part.
            apart = [s for s in (*a, *b) if (s in a) != (s in b)]
            shared = [s for s in a if s in b]
            known = [s for s in (*apart, *shared) if s in what]
            known.sort(key=lambda s: -_seriousness(before.get(s), after.get(s)))
            causes[t.id] = [(s, what[s]) for s in known]
    return [Change(t, kinds[t.id], old[t.id], new[t.id], tuple(causes[t.id])) for t in trips]


def summary(changes: list[Change]) -> list[dict]:
    rows = []
    for mode in sorted({c.trip.mode for c in changes}):
        mine = [c for c in changes if c.trip.mode == mode]
        both = [(c.old.seconds, c.new.seconds) for c in mine if c.old and c.new]
        rows.append({
            "mode": mode, "trips": len(mine),
            **{k: sum(c.kind == k for c in mine)
               for k in (BROKEN, REPAIRED, SLOWER, FASTER, REROUTED)},
            "median_time_difference": median(abs(b / a - 1) for a, b in both) if both else 0.0,
        })  # fmt: skip
    return rows


def _link(trip: Trip) -> str:
    (x1, y1), (x2, y2) = trip.start, trip.end
    return f"{y1:.5f},{x1:.5f} to {y2:.5f},{x2:.5f}"


def _made(made: Made | None) -> str:
    return f"{made.seconds / 60:.0f} min, {made.km:.1f} km" if made else "no route"


def report(old: str, new: str, results: dict[str, list[Change]], most: int = 10) -> str:
    """The results in Markdown, with the trips that need a look first."""
    every = [c for changes in results.values() for c in changes]
    flagged = [c for c in every if c.kind in (BROKEN, SLOWER)]
    lines = [
        f"# Routing on Overture {new} compared with {old}",
        "",
        (
            f"{len(every):,} trips were made on both. {sum(c.kind == BROKEN for c in every)} are no "
            f"longer possible and {sum(c.kind == SLOWER for c in every)} take at least {SHARE:.0%} and "
            f"{SECONDS} seconds longer."
        ),
        "",
        "| City | Mode | Trips | Broken | Repaired | Slower | Faster | Rerouted | Median time difference |",
        "|---|---|--:|--:|--:|--:|--:|--:|--:|",
    ]
    for city, changes in results.items():
        for r in summary(changes):
            counts = " | ".join(str(r[k]) for k in (BROKEN, REPAIRED, SLOWER, FASTER, REROUTED))
            lines.append(
                f"| {city} | {r['mode']} | {r['trips']} | {counts} "
                f"| {r['median_time_difference']:.1%} |"
            )
    # The same kind of change is often behind many trips.
    behind: dict[str, tuple[set[str], set[str]]] = defaultdict(lambda: (set(), set()))
    for c in flagged:
        for segment, changes in c.causes:
            for what in changes:
                behind[what][0].add(c.trip.id)
                behind[what][1].add(segment)
    if behind:
        lines += ["", "## What changed along broken and slower trips", "",
                  "These changes are on the old or the new route. Not every one is a reason.", "",
                  "| Change | Trips | Segments | For example |", "|---|--:|--:|---|"]  # fmt: skip
        ranked = sorted(behind.items(), key=lambda x: (-len(x[1][0]), -len(x[1][1]), x[0]))
        for what, (trips, segments) in ranked[:most]:
            lines.append(f"| {what} | {len(trips)} | {len(segments)} | `{min(segments)}` |")
    for title, name in (("Broken", BROKEN), ("Slower", SLOWER)):
        mine = [c for c in every if c.kind == name]
        if not mine:
            continue
        mine.sort(key=lambda c: (c.old.seconds - c.new.seconds) if c.new else -c.old.seconds)
        shown = f", the {most} largest of {len(mine)}" if len(mine) > most else ""
        lines += ["", f"## {title}{shown}", ""]
        for c in mine[:most]:
            lines.append(f"- **{c.trip.id}** ({_link(c.trip)}): {_made(c.old)} to {_made(c.new)}")
            lines += [f"  - `{s}` {', '.join(what)}" for s, what in c.causes[:3]]
            if not c.causes:
                lines.append("  - No change found on the segments either route uses.")
    return "\n".join(lines) + "\n"


def alarms(results: dict[str, list[Change]]) -> list[str]:
    """Where so many trips broke or got slower that the release needs a look."""
    return [
        f"{city}, {r['mode']}: {r[name]} of {r['trips']} trips {name}"
        for city, changes in results.items()
        for r in summary(changes)
        for name, share in ((BROKEN, 0.02), (SLOWER, 0.05))
        if r[name] > share * r["trips"]
    ]
