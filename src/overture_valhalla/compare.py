"""Compare the same trips on two builds and find changes along the routes.

The two builds can be two Overture releases, or your own data before and after an edit. Segment differences are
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
from datetime import datetime
from itertools import groupby
from pathlib import Path
from statistics import median
from typing import NamedTuple

import duckdb

from .loader import SchemaError, _quote, cores
from .lookup import Call, NoRoute, ValhallaError, http, map_id, ways
from .rules import BIKE, BUS, CAR, FOOT, TRUCK

VERSION = os.environ.get("VALHALLA_VERSION", "3.9.3")
PREBUILT = os.environ.get("OV_BUILDER_IMAGE")
BUILDER = PREBUILT or f"overture-valhalla-builder:{VERSION}"
STOCK = f"ghcr.io/valhalla/valhalla:{VERSION}"
BIT = {"auto": CAR, "truck": TRUCK, "bus": BUS, "bicycle": BIKE, "pedestrian": FOOT}
# A trip is flagged if it differs by more than both of these.
SHARE, SECONDS, KM = 0.10, 60, 0.5
BROKEN, REPAIRED, NEITHER = "broken", "repaired", "neither"
SLOWER, FASTER, DISTANCE, WITHIN = "slower", "faster", "distance", "within"


class Trip(NamedTuple):
    id: str
    mode: str
    start: tuple[float, float]
    end: tuple[float, float]
    depart: str = ""  # local time at the start, YYYY-MM-DDTHH:MM


class Made(NamedTuple):
    """A trip on one of the builds."""

    seconds: float
    km: float
    segments: tuple[str, ...] | tuple[int, ...]  # segment IDs or OSM way IDs
    shapes: tuple[str, ...]  # original encoded polylines, one per leg


class Change(NamedTuple):
    trip: Trip
    old: Made | None
    new: Made | None
    causes: tuple[tuple[str, tuple[str, ...]], ...] = ()  # segment id, what changed
    matches: tuple[tuple[str, str], ...] = ()  # old and new IDs with overlapping lines

    @property
    def divergence(self):
        """Strip a common prefix and suffix. Keep repeated visits within the changed portion."""
        if not self.old or not self.new:
            return None
        a, b = self.old.segments, self.new.segments
        if a == b:
            return None
        left = right = 0
        while left < min(len(a), len(b)) and a[left] == b[left]:
            left += 1
        while left + right < min(len(a), len(b)) and a[-right - 1] == b[-right - 1]:
            right += 1
        return {
            "index": left,
            "before": a[left : len(a) - right],
            "after": b[left : len(b) - right],
        }

    @property
    def kind(self) -> str:
        """Primary heading for the detailed report. Time takes priority over distance."""
        return kind(self.old, self.new)


def valid_depart(value: str) -> bool:
    """Valhalla expects a local departure at the origin, YYYY-MM-DDTHH:MM."""
    if not isinstance(value, str) or len(value) != 16:
        return False
    try:
        return datetime.fromisoformat(value).isoformat(timespec="minutes") == value
    except ValueError:
        return False


def read_trips(path: Path) -> list[Trip]:
    """Validate before starting Docker. A duplicate key would silently replace another result."""
    required = {"id", "mode", "from_lon", "from_lat", "to_lon", "to_lat"}
    trips = {}
    with path.open(newline="", encoding="utf-8-sig") as f:
        rows = csv.DictReader(f, strict=True)
        fields = rows.fieldnames or []
        if len(fields) != len(set(fields)) or set(fields) - {"depart"} != required:
            raise SchemaError(
                f"{path}: expected columns {', '.join(sorted(required))} and optional depart"
            )
        for row in rows:
            where = f"{path}:{rows.line_num}"
            if None in row or None in row.values():
                raise SchemaError(f"{where}: wrong number of columns")
            key, mode = row["id"].strip(), row["mode"].strip()
            if not key or key in trips or not key.isprintable():
                raise SchemaError(f"{where}: missing, invalid or duplicate trip ID {key!r}")
            if mode not in BIT:
                raise SchemaError(f"{where}: choose a mode from {', '.join(BIT)}")
            coords = []
            for end in ("from", "to"):
                try:
                    x, y = float(row[end + "_lon"]), float(row[end + "_lat"])
                    if not (-180 <= x <= 180 and -90 <= y <= 90):
                        raise ValueError
                except ValueError:
                    raise SchemaError(f"{where}: invalid {end} longitude or latitude") from None
                coords.append((x, y))
            depart = row.get("depart", "").strip()
            if depart and not valid_depart(depart):
                raise SchemaError(f"{where}: depart needs local YYYY-MM-DDTHH:MM")
            trips[key] = Trip(key, mode, *coords, depart)
    if not trips:
        raise SchemaError(f"{path}: no trips")
    return list(trips.values())


def _docker(*args: str | Path) -> str:
    done = subprocess.run(["docker", *map(str, args)], check=False, capture_output=True, text=True)
    if done.returncode:
        raise ValhallaError(f"docker {args[0]} failed:\n{(done.stdout + done.stderr)[-2000:]}")
    return done.stdout.strip()


def build_image() -> str:
    """Use an explicitly selected local image, or build the writer from this checkout."""
    if PREBUILT:
        label = '{{ index .Config.Labels "io.overture-valhalla.valhalla-version" }}'
        version = _docker("image", "inspect", "--format", label, BUILDER)
        if version != VERSION:
            raise ValhallaError(
                f"{BUILDER} needs a tile writer for Valhalla {VERSION}, got {version!r}"
            )
        return BUILDER
    context = Path(__file__).resolve().parents[2] / "docker"
    if not (context / "Dockerfile").exists():
        raise ValhallaError("Run this command from a source checkout with uv run.")
    _docker("build", "-q", "-t", BUILDER, "--build-arg", f"VALHALLA_VERSION={VERSION}", context)
    return BUILDER


@contextmanager
def serve(built: Path, *, timezones: bool = False) -> Iterator[Call]:
    """Make tiles from the files `build` wrote, and run Valhalla on them until done."""
    name = f"overture-valhalla-compare-{uuid.uuid4().hex[:8]}"
    make = ["-e", f"TIMEZONES={int(timezones)}", "-v", f"{built.resolve()}:/load:ro", BUILDER]
    with _service(name, make) as call:
        yield call


# The same settings as docker/build_tiles.sh, so the two builds differ only in their data. The
# admin database, for countries, states and the side traffic keeps to, comes from the boundaries in
# the OSM file. Valhalla's country rules for who may use what are left off, as here.
_OSM = """set -e
mkdir -p /tiles/graph
zones=
if [ "$TIMEZONES" = 1 ]; then
  zones=/tiles/timezones.sqlite
  (cd /tmp && valhalla_build_timezones > "$zones")
fi
valhalla_build_config --mjolnir-tile-dir /tiles/graph --mjolnir-tile-extract '' \\
  --mjolnir-traffic-extract '' --mjolnir-admin /tiles/admin.sqlite --mjolnir-timezone "$zones" \\
  --mjolnir-data-processing-apply-country-overrides False \\
  --mjolnir-concurrency "$(nproc)" > /tiles/valhalla.json
valhalla_build_admins -c /tiles/valhalla.json /osm.pbf
valhalla_build_tiles -c /tiles/valhalla.json /osm.pbf"""


@contextmanager
def serve_osm(pbf: Path, *, timezones: bool = False) -> Iterator[Call]:
    """Make tiles with Valhalla's own build from an OSM file, and run Valhalla on them until done.

    For comparison only: this is how Valhalla is usually built, which Overture data should match.
    The file needs whole boundaries for the countries and states it is in.
    """
    name = f"overture-valhalla-compare-{uuid.uuid4().hex[:8]}"
    make = [
        "-e", f"TIMEZONES={int(timezones)}", "-v", f"{pbf.resolve()}:/osm.pbf:ro",
        "--entrypoint", "bash", STOCK, "-c", _OSM,
    ]  # fmt: skip
    with _service(name, make) as call:
        yield call


@contextmanager
def _service(name: str, make: list[str]) -> Iterator[Call]:
    try:
        _docker("run", "--rm", "--name", name, "-v", f"{name}:/tiles", *make)
        _docker("run", "-d", "--name", name, "-p", "127.0.0.1::8002", "-v", f"{name}:/tiles:ro",
                "--entrypoint", "valhalla_service", STOCK, "/tiles/valhalla.json",
                str(cores()))  # fmt: skip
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


def trace_trips(
    call: Call, trips: list[Trip], way_map: Path | None = None
) -> dict[str, Made | None]:
    """Route once per trip. Keep the original geometry separate from the traced way IDs."""

    build_id = map_id(way_map) if way_map else None

    def one(trip: Trip):
        body = {"locations": [{"lon": x, "lat": y} for x, y in (trip.start, trip.end)],
                "costing": trip.mode, "directions_type": "none"}  # fmt: skip
        if trip.depart:
            body["date_time"] = {"type": 1, "value": trip.depart}
        try:
            found = call("route", body)
        except NoRoute:
            return None
        summary = found["trip"]["summary"]
        shapes = tuple(leg["shape"] for leg in found["trip"]["legs"])
        if not shapes or not all(shapes):
            raise ValhallaError(f"{trip.id}: Valhalla returned no route geometry")
        return Made(
            summary["time"],
            summary["length"],
            tuple(ways(call, found, trip.mode, build_id=build_id)),
            shapes,
        )

    with ThreadPoolExecutor(cores()) as pool:
        return dict(zip((t.id for t in trips), pool.map(one, trips)))


def travel(call: Call, way_map: Path, trips: list[Trip]) -> dict[str, Made | None]:
    """Look up all the trips in one pass over the way map."""
    made = trace_trips(call, trips, way_map)
    wanted = {w for m in made.values() if m for w in m.segments}
    if not wanted:
        return made
    with duckdb.connect() as con:
        segment_of = dict(con.execute(
            "SELECT way_id, segment_id FROM read_parquet(?) WHERE list_contains(?::BIGINT[], way_id)",
            [str(way_map), sorted(wanted)],
        ).fetchall())  # fmt: skip
    if unknown := wanted - segment_of.keys():
        raise ValhallaError(f"{len(unknown)} way id(s) are not in {way_map}")
    for key, m in made.items():
        if m:
            # Merge adjacent pieces only. A route can return to a segment later.
            segments = tuple(s for s, _ in groupby(segment_of[w] for w in m.segments))
            made[key] = m._replace(segments=segments)
    return made


def distance_changed(old: Made, new: Made) -> bool:
    return abs(new.km - old.km) > max(KM, SHARE * old.km)


def kind(old: Made | None, new: Made | None) -> str:
    if not old or not new:
        return NEITHER if old == new else BROKEN if old else REPAIRED
    if abs(new.seconds - old.seconds) > max(SECONDS, SHARE * old.seconds):
        return SLOWER if new.seconds > old.seconds else FASTER
    return DISTANCE if distance_changed(old, new) else WITHIN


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
    "access": ("way_id", "type", "value", "modes", "direction", "during", "except_destination"),
    "restrictions": ("from_way", "via_node", "vias", "to_way", "modes"),
}


class Build:
    """The files `build` wrote, ready to ask about segments."""

    def __init__(self, built: Path):
        self.built = built
        self.con = duckdb.connect()
        for table, columns in TABLES.items():
            # A build without, say, turn restrictions has no file for them.
            files = ", ".join(_quote(f) for f in sorted(built.glob(f"{table}.*.tsv")))
            self.con.execute(
                f"""CREATE VIEW {table} AS SELECT * FROM read_csv([{files}], delim='\t', header=true,
                    quote='', escape='', all_varchar=true)"""
                if files
                else f"CREATE TABLE {table} ({', '.join(f'{c} VARCHAR' for c in columns)})"
            )
        self.con.execute(
            f"""CREATE VIEW way_map AS SELECT way_id::VARCHAR AS way_id, segment_id,
                to_frac - from_frac AS part FROM read_parquet({_quote(built / "way_map.parquet")})"""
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
            "WHERE segment_id IN (SELECT unnest(?::VARCHAR[]))",
            [sorted(ids)],
        )
        rows = self.con.execute(
            f"""WITH
                limits AS (
                  SELECT segment_id, list_sort(list(DISTINCT
                    concat_ws(':',type,value,direction,except_destination,during))) l
                  FROM access JOIN mine USING (way_id) WHERE modes::INT & {bit} > 0 GROUP BY 1),
                turns AS (
                  SELECT segment_id, count(DISTINCT (via_node, vias, to_way)) t
                  FROM restrictions r JOIN mine m ON m.way_id = r.from_way WHERE modes::INT & {bit} > 0 GROUP BY 1),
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
                       sum(part * {"destination_truck" if mode == "truck" else "destination"}::INT) / sum(part),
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
                    FROM read_parquet({_quote(self.built / "skipped.parquet")})
                    WHERE segment_id IN (SELECT unnest(?::VARCHAR[]))
                    AND segment_id NOT IN (SELECT segment_id FROM way_map) GROUP BY 1""",
                [sorted(ids)],
            ).fetchall()
        )

    def pieces(self, ids: set[str]) -> list[tuple[str, str, str]]:
        """The straight pieces segments are made of, whichever way they are drawn."""
        return self.con.execute(
            "SELECT DISTINCT segment_id, least(here, before), greatest(here, before) FROM nodes "
            "WHERE before IS NOT NULL AND segment_id IN (SELECT unnest(?::VARCHAR[]))",
            [sorted(ids)],
        ).fetchall()

    def matching_lines(self, other: Build, ids: set[str]) -> dict[str, tuple[str, ...]]:
        """Find IDs here covering each full line in other, even if the vertices changed."""
        if not ids or not (pieces := other.pieces(ids)):
            return {}
        self.con.execute("LOAD spatial")
        # Intersecting at a corner does not count. Require positive shared length and
        # full coverage of the original. Never infer connectivity or direction from this.
        rows = self.con.execute(
            """
            WITH wanted AS (
              SELECT id, ST_Collect(list(ST_GeomFromText('LINESTRING(' || a || ',' || b || ')'))) AS line
              FROM (SELECT unnest(?) id, unnest(?) a, unnest(?) b)
              WHERE a <> b GROUP BY id),
            candidates AS (
              SELECT segment_id, ST_GeomFromText('LINESTRING(' || here || ',' || before || ')') AS piece
              FROM nodes WHERE before IS NOT NULL AND before <> here),
            shared_pieces AS (
              SELECT id, segment_id, line, piece
              FROM candidates JOIN wanted ON ST_Intersects(piece, line)
              WHERE ST_Length(ST_Intersection(piece,line)) > 0)
            SELECT id, list(DISTINCT segment_id ORDER BY segment_id)
            FROM shared_pieces GROUP BY id HAVING ST_CoveredBy(any_value(line), ST_Union_Agg(piece))
        """,
            [list(col) for col in zip(*pieces)],
        ).fetchall()
        return {key: tuple(values) for key, values in rows}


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
    """Every trip, with possible explanations for changes in reachability, time or distance."""
    made = []
    for built in (old_dir, new_dir):
        with serve(built, timezones=any(t.depart for t in trips)) as call:
            made.append(travel(call, built / "way_map.parquet", trips))
    return explain(old_dir, new_dir, trips, *made)


def explain(old_dir: Path, new_dir: Path, trips: list[Trip], old: dict, new: dict) -> list[Change]:
    """Investigate changes even when a different path takes the same time."""
    changed_trips = [t for t in trips if old[t.id] != new[t.id]]

    if not changed_trips:
        return [Change(t, old[t.id], new[t.id]) for t in trips]
    causes: dict[str, list[tuple[str, tuple[str, ...]]]] = defaultdict(list)
    matches = {}
    builds = Build(old_dir), Build(new_dir)
    for mode in sorted({t.mode for t in trips}):
        changed = [t for t in changed_trips if t.mode == mode]
        used = {s for t in changed for m in (old[t.id], new[t.id]) if m for s in m.segments}
        if not used:
            continue
        before, after = (b.segments(used, mode) for b in builds)
        gone, added = used - after.keys(), used - before.keys()
        covered = builds[1].matching_lines(builds[0], gone)
        reverse = builds[0].matching_lines(builds[1], added)
        # The detour may avoid the replacement entirely. Check the reverse direction
        # for those IDs too. Only compare rules on lines with the same full extent.
        old_extra = {v[0] for v in reverse.values() if len(v) == 1} - used
        new_extra = {v[0] for v in covered.values() if len(v) == 1} - used
        if old_extra:
            covered.update(builds[1].matching_lines(builds[0], old_extra))
            before.update(builds[0].segments(old_extra, mode))
        if new_extra:
            reverse.update(builds[0].matching_lines(builds[1], new_extra))
            after.update(builds[1].segments(new_extra, mode))
        reasons = builds[1].left_out(gone)
        what: dict[str, tuple[str, ...]] = {}
        for s in used:
            if (s in gone and s in covered) or (s in added and s in reverse):
                continue
            if s in gone:
                what[s] = (
                    f"left out: {reasons[s]}"
                    if s in reasons
                    else "segment ID absent from the new build",
                )
            elif s in added:
                what[s] = ("segment ID only in the new build",)
            elif words := differences(before[s], after[s], mode):
                what[s] = tuple(words)
        for t in changed:
            a, b = (m.segments if m else () for m in (old[t.id], new[t.id]))
            relevant = {(s, u) for s in a for u in covered.get(s, ())}
            relevant.update((s, u) for u in b for s in reverse.get(u, ()))
            matches[t.id] = tuple(sorted(relevant))
            # Break ties in favor of segments used by only one route.
            shared = set(a) & set(b)
            known = [s for s in dict.fromkeys((*a, *b)) if s in what]
            known.sort(key=lambda s: (-_seriousness(before.get(s), after.get(s)), s in shared))
            causes[t.id] = [(s, what[s]) for s in known]
            for s, u in matches[t.id]:
                if covered.get(s) != (u,) or reverse.get(u) != (s,):
                    continue
                left, right = before[s], after[u]
                notes = []
                # Segment direction can flip when IDs change.
                if sorted(left[:2]) != sorted(right[:2]):
                    notes.append(f"{mode} access differs")
                if left.destination != right.destination:
                    notes.append("destination access differs")
                if left.limits != right.limits:
                    notes.append("size, weight or time limits differ")
                if abs(left.kmh - right.kmh) >= 1:
                    notes.append(f"average speed {left.kmh:g} to {right.kmh:g} km/h")
                if notes:
                    causes[t.id].append((s, (f"overlap with {u} · " + ", ".join(notes),)))
    for network in builds:
        network.con.close()
    return [
        Change(t, old[t.id], new[t.id], tuple(causes[t.id]), matches.get(t.id, ())) for t in trips
    ]


def summary(changes: list[Change]) -> list[dict]:
    rows = []
    for mode in sorted({c.trip.mode for c in changes}):
        mine = [c for c in changes if c.trip.mode == mode]
        both = [(c.old, c.new) for c in mine if c.old and c.new]
        times = [abs(b.seconds / a.seconds - 1) for a, b in both if a.seconds > 0]
        rows.append({
            "mode": mode, "trips": len(mine), "both": len(both),
            **{k: sum(c.kind == k for c in mine)
               for k in (BROKEN, REPAIRED, NEITHER, SLOWER, FASTER, WITHIN)},
            DISTANCE: sum(distance_changed(a, b) for a, b in both),
            "shape": sum(a.shapes != b.shapes for a, b in both),
            "median_time_difference": median(times) if times else None,
        })  # fmt: skip
    return rows


def comparison_table(results: dict[str, list[Change]]) -> list[str]:
    """Use the same thresholds and denominators for release and OSM comparisons."""
    keys = ("trips", "both", BROKEN, REPAIRED, NEITHER, WITHIN, SLOWER, FASTER, DISTANCE, "shape")
    lines = [
        (
            "| Area | Mode | Trips | Both | Broken | Repaired | Neither | Within limits | "
            "Slower | Faster | Distance changed | Shape changed | Median time difference |"
        ),
        "|---|---|--:|--:|--:|--:|--:|--:|--:|--:|--:|--:|--:|",
    ]
    for city, changes in results.items():
        for r in summary(changes):
            counts = " | ".join(str(r[k]) for k in keys)
            diff = r["median_time_difference"]
            value = "—" if diff is None else f"{diff:.1%}"
            lines.append(f"| {city} | {r['mode']} | {counts} | {value} |")
    lines += [
        "",
        "Broken trips routed only on the baseline. Repaired trips routed only on the second build.",
        (
            f"For trips that routed on both, the time limit is the larger of {SHARE:.0%} "
            f"of the baseline and {SECONDS} seconds. The distance limit is the larger of "
            f"{SHARE:.0%} and {KM} km. A trip within both limits counts once under **Within limits**."
        ),
        "",
        (
            "Changes in time, distance and shape can overlap. Shape compares the returned "
            "coordinates in order. Even a change in the spacing of points counts."
        ),
    ]
    return lines


def _link(trip: Trip) -> str:
    (x1, y1), (x2, y2) = trip.start, trip.end
    return f"lon, lat {x1:.5f},{y1:.5f} to {x2:.5f},{y2:.5f}"


def _made(made: Made | None) -> str:
    return f"{made.seconds / 60:.0f} min, {made.km:.1f} km" if made else "no route"


def report(
    old: str,
    new: str,
    results: dict[str, list[Change]],
    most: int = 10,
    *,
    title: str | None = None,
) -> str:
    """The results in Markdown, with the trips that need a look first."""
    every = [c for changes in results.values() for c in changes]
    flagged = [c for c in every if c.kind in (BROKEN, SLOWER)]
    count = "1 trip" if len(every) == 1 else f"{len(every):,} trips"
    lines = [
        title or f"# Routing on Overture {new} compared with {old}",
        "",
        (
            f"Compared {count}. "
            f"{sum(c.kind == BROKEN for c in every)} became unreachable and "
            f"{sum(c.kind == SLOWER for c in every)} exceeded the slowdown threshold."
        ),
        "",
        *comparison_table(results),
    ]
    # The same kind of change is often behind many trips.
    behind: dict[str, tuple[set[str], set[str]]] = defaultdict(lambda: (set(), set()))
    for c in flagged:
        for segment, changes in c.causes:
            for what in changes:
                behind[what][0].add(c.trip.id)
                behind[what][1].add(segment)
    if behind:
        lines += ["", "## What changed along broken and slower trips", "",
                  "These observations can help explain the route changes. Check each one against the trip.", "",
                  "| Change | Trips | Segments | For example |", "|---|--:|--:|---|"]  # fmt: skip
        ranked = sorted(behind.items(), key=lambda x: (-len(x[1][0]), -len(x[1][1]), x[0]))
        for what, (trips, segments) in ranked[:most]:
            lines.append(f"| {what} | {len(trips)} | {len(segments)} | `{min(segments)}` |")
    for heading, name in (("Broken", BROKEN), ("Slower", SLOWER)):
        mine = [c for c in every if c.kind == name]
        if not mine:
            continue
        mine.sort(key=lambda c: (c.old.seconds - c.new.seconds) if c.new else -c.old.seconds)
        shown = f", the {most} largest of {len(mine)}" if len(mine) > most else ""
        lines += ["", f"## {heading}{shown}", ""]
        for c in mine[:most]:
            lines.append(f"- **{c.trip.id}** ({_link(c.trip)}): {_made(c.old)} to {_made(c.new)}")
            if section := c.divergence:
                left, right = (
                    f"`{ids[0]}`" if ids else "no extra segment"
                    for ids in (section["before"], section["after"])
                )
                lines.append(
                    f"  - First different segment at position {section['index'] + 1} · "
                    f"{left} → {right}"
                )
            lines += [f"  - Shared geometry · `{s}` → `{u}`" for s, u in c.matches[:3]]
            lines += [f"  - `{s}` {', '.join(what)}" for s, what in c.causes[:3]]
            if not c.causes:
                lines.append("  - No further rule or network change identified on these routes.")
    return "\n".join(lines) + "\n"


def alarms(results: dict[str, list[Change]]) -> list[str]:
    """Where so many trips broke or got slower that the release needs a look."""
    return [
        f"{city}, {r['mode']}: {r[name]} of {r['trips']} {'trip' if r['trips'] == 1 else 'trips'} {name}"
        for city, changes in results.items()
        for r in summary(changes)
        for name, share in ((BROKEN, 0.02), (SLOWER, 0.05))
        if r[name] > share * r["trips"]
    ]
