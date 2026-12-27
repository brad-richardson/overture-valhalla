"""Resolve turns and destination signs across the converted road parts."""

from __future__ import annotations

import math
from collections import Counter
from collections.abc import Iterable
from itertools import count, groupby, pairwise
from pathlib import Path
from typing import NamedTuple

from . import records
from .rules import (
    BIKE,
    BUS,
    CAR,
    EMERGENCY,
    FOOT,
    MOPED,
    MOTORCYCLE,
    TAXI,
    TRUCK,
    WHEELCHAIR,
    covers,
    modes_of,
)
from .sql import literal

MAX_VIAS = 31
# Valhalla applies a turn restriction without a mode to these
TURNING = CAR | MOPED | TAXI | BUS | BIKE | TRUCK | EMERGENCY | MOTORCYCLE
WGS84_A, WGS84_E2 = 6378137.0, 0.00669437999014
SHARP = 120  # degrees
# Between the turns from one side and from the other, to tell whose exits they are.
CLEAR = 20  # degrees


class Options(NamedTuple):
    drive_on_right: bool
    cars_on_ferries: bool = False
    alternate_names: bool = False
    roundabouts: bool = True


class Piece(NamedTuple):
    """What `connect` needs to know about a way."""

    way: int
    start: str | None  # connector ids
    end: str | None
    from_frac: float
    to_frac: float
    cars: tuple[bool, bool]  # forward, backward


class Branch(NamedTuple):
    """A way that cars take into or out of a node where the left and right exits have numbers."""

    node: int
    way: int
    leaves: bool
    bearing: float  # of travel
    link: bool
    left: str
    right: str


class Batch(NamedTuple):
    counts: dict[str, int]
    sources: Counter[str]


def _metres(lon0: float, lat0: float, lon1: float, lat1: float) -> float:
    """Length on the WGS84 ellipsoid, which Overture's `at` and `between` are fractions of.

    With a sphere, a connector on a long road lands metres from its vertex, so a second node is
    made beside it, and a gate or signal on the vertex is no longer at the junction.
    """
    sin2 = math.sin(math.radians((lat0 + lat1) / 2)) ** 2
    w = 1 - WGS84_E2 * sin2
    east = WGS84_A / math.sqrt(w)
    north = east * (1 - WGS84_E2) / w
    return math.hypot(math.radians(lon1 - lon0) * east * math.sqrt(1 - sin2),
                      math.radians(lat1 - lat0) * north)  # fmt: skip


def _text(value: str | None) -> str:
    """Normalize whitespace before writing the rule to the graph."""
    return " ".join((value or "").split())


def _name(value: str | None) -> str:
    """A single name. Valhalla would read a semicolon as a separator between names."""
    return _text(value).replace(";", ",")


def _rows(con, query, *paths):
    """Fetch bounded rows even when a rule or junction crosses a fetch boundary."""
    cur = con.execute(query, paths)
    while chunk := cur.fetchmany(512):
        yield from chunk


def _rules(con, rules, pieces, column):
    # The lookup is a left join so a wholly missing path still produces a diagnostic.
    # A turn may visit a segment more than once. Join its pieces only once and let
    # _restrictions walk the original sequence in order.
    if column == "prohibited_transitions":
        wanted = """unnest(list_distinct(list_prepend(id,
                    list_transform(rule.sequence, lambda s: s.segment_id))))"""
        node = "LEFT JOIN turn_nodes n ON n.id = r.rule.sequence[1].connector_id"
        via = "n.node"
    else:
        wanted, node, via = "rule.to_segment_id", "", "NULL"
    rows = _rows(
        con,
        f"""
        WITH expanded AS (
            SELECT part, tile, rank, id, source, unnest({column}) AS rule,
                   generate_subscripts({column}, 1) AS idx
            FROM read_parquet(?, hive_partitioning=false)
        ), targets AS (SELECT *, {wanted} AS target FROM expanded)
        SELECT r.id, r.idx, r.source, r.rule, {via}, p.*
        FROM targets r {node}
        LEFT JOIN read_parquet(?, hive_partitioning=false) p ON r.target = p.segment_id
        ORDER BY r.part, r.tile, r.rank, r.id, r.idx, p.way_id
    """,
        rules,
        pieces,
    )
    for (seg, _), group in groupby(rows, key=lambda row: row[:2]):
        path = {}
        for _, _, source, rule, node_id, target, way, start, end, lo, hi, fwd, rev in group:
            if way is not None:
                path.setdefault(target, []).append(Piece(way, start, end, lo, hi, (fwd, rev)))
        yield seg, source, rule, node_id, path


def connect(con, part: int, out: Path) -> dict[str, int]:
    """Resolve one turn, junction or sign at a time. DuckDB can spill joins and sorts."""
    counts = {"turn restrictions": 0, "signs": 0}
    inputs = []

    def paths(table):
        files = [out / f"{table}.{i:04}.parquet" for i in range(part)]
        inputs.extend(files)
        return [literal(path) for path in files]

    with records.Records(
        out, part, (*records.GLOBAL, "skipped"), db=con, scratch=("labels",)
    ) as files:
        if not part:
            return counts
        rules, pieces = paths("rules"), paths("pieces")
        for seg_id, source, rule, node, path in _rules(
            con, rules, pieces, "prohibited_transitions"
        ):
            found = _restrictions(path, seg_id, rule)
            if isinstance(found, str):
                files.emit("skipped", seg_id, source, f"turn restriction: {found}")
                continue
            for from_way, vias, to_way, modes, during in found:
                if not vias and node is None:
                    raise ValueError(f"missing connector for turn from {seg_id}")
                files.emit(
                    "restrictions",
                    from_way,
                    0 if vias else node,
                    ",".join(map(str, vias)),
                    to_way,
                    modes,
                    _text(during),
                )
                counts["turn restrictions"] += 1

        # Multiple parts can contribute labels to one way. Keep the first occurrence
        # of each label in the same order as a single pass through the source rules.
        ordinal = count()

        def label(way, field, text):
            files.emit("labels", way, field, text, next(ordinal))

        for seg_id, source, rule, _, path in _rules(con, rules, pieces, "destinations"):
            if reason := _sign(path, rule, label):
                files.emit("skipped", seg_id, source, f"sign: {reason}")
        rows = _rows(
            con,
            "FROM read_parquet(?, hive_partitioning=false) ORDER BY node_id, way_id",
            paths("branches"),
        )
        for way, number in _exit_numbers(Branch(*row) for row in rows):
            label(way, "number", number)
        files.flush("labels")
        for way, group in groupby(
            _rows(con, "FROM ov_resolution.labels ORDER BY way_id, ordinal"), key=lambda r: r[0]
        ):
            sign = {}
            for _, field, text, _ in group:
                if field == "number":
                    sign[field] = {text: None}
                else:
                    sign.setdefault(field, {})[text] = None
            columns = ("number", "ref", "ref_to", "street", "forward", "backward")
            files.emit("signs", way, *(";".join(sign.get(c, ())) for c in columns))
            counts["signs"] += 1
    for path in inputs:
        path.unlink()
    return counts


def _exit_numbers(branches: Iterable[Branch]) -> Iterable[tuple[int, str]]:
    """(way, exit number) where a point numbers the left and right exits separately.

    Other ways out of the point keep its plain exit number. So does a two-way ramp: Valhalla would
    show a number on it to traffic coming the other way too.
    """
    for _, group in groupby(branches, key=lambda b: b.node):
        at = list(group)
        both_ways = {b.way for b in at if not b.leaves}
        # Traffic may arrive from more than one side, as on a two-way road, and what is left for one is
        # right for the other. The exits are for those who turn least to take them.
        sides: dict[tuple[int, int], tuple[float, Branch]] = {}
        for bearing in {b.bearing for b in at if not b.leaves}:
            # Clockwise from the left. A sharper turn is the other direction of a two-way road.
            turns = [((b.bearing - bearing + 180) % 360 - 180, b) for b in at if b.leaves]
            out = sorted((t, b.way, b) for t, b in turns if abs(t) <= SHARP)
            links = [x for x in out if x[2].link]
            # Two ramps beside a road that carries on: the numbers are for the ramps.
            out = links if len(links) > 1 else out
            if len(out) > 1:
                (t0, left, b), (t1, right, _) = out[0], out[-1]
                turn = max(abs(t0), abs(t1))
                if turn < sides.get((left, right), (360.0, b))[0]:
                    sides[left, right] = turn, b
        if not sides:
            continue
        (turn, (left, right), b), *others = sorted((t, k, b) for k, (t, b) in sides.items())
        if others and others[0][0] - turn < CLEAR:
            continue
        if b.left and left not in both_ways:
            yield left, b.left
        if b.right and right not in both_ways:
            yield right, b.right


def _leaving(pieces: list[Piece], connector: str, heading: str | None) -> list[int]:
    """Indexes of the pieces a traveller heading that way enters at the connector."""
    found = []
    if heading != "backward":
        found += [i for i, p in enumerate(pieces) if p.start == connector]
    if heading != "forward":
        found += [i for i, p in enumerate(pieces) if p.end == connector]
    return found


def _between(pieces: list[Piece], a: str, b: str) -> list[int] | None:
    """Ways along a segment from connector a to connector b, or None if it is broken."""
    for step in (1, -1):
        for i in _leaving(pieces, a, "forward" if step == 1 else "backward"):
            ways = []
            while 0 <= i < len(pieces):
                ways.append(pieces[i].way)
                if (pieces[i].end if step == 1 else pieces[i].start) == b:
                    return ways
                j = i + step
                first, second = (i, j) if step == 1 else (j, i)
                if not 0 <= j < len(pieces) or pieces[first].to_frac != pieces[second].from_frac:
                    break
                i = j
    return None


def _restrictions(pieces: dict[str, list[Piece]], seg_id: str, rule: dict) -> list[tuple] | str:
    """(from way, via ways, to way, modes, during) for a prohibited transition, or why not."""
    sequence, when = rule["sequence"] or [], rule["when"] or {}
    if not sequence:
        return "empty sequence"
    if any(when.get(k) for k in ("using", "recognized", "vehicle")):
        return "only for some vehicles, purposes or people"
    if seg_id not in pieces or any(s["segment_id"] not in pieces for s in sequence):
        return "segment not in the data"
    modes = TURNING
    if when.get("mode"):
        modes = modes_of(when)
        modes |= WHEELCHAIR if modes & FOOT else 0

    via: list[int] = []
    for here, after in pairwise(sequence):
        ways = _between(pieces[here["segment_id"]], here["connector_id"], after["connector_id"])
        if ways is None:
            return "its middle part is not connected"
        via += ways

    # Entering `from` against the travel direction is leaving it, so look the other way.
    opposite = {"forward": "backward", "backward": "forward"}.get(when.get("heading"))
    own = pieces[seg_id]
    starts = [own[i] for i in _leaving(own, sequence[0]["connector_id"], opposite)]
    starts = [p.way for p in starts if covers(rule["between"], (p.from_frac + p.to_frac) / 2)]
    last = pieces[sequence[-1]["segment_id"]]
    ends = [
        last[i].way for i in _leaving(last, sequence[-1]["connector_id"], rule["final_heading"])
    ]
    if not starts or not ends:
        return "no open road there in that direction"
    # Valhalla's simple restrictions apply to every mode at all times. Anything narrower has to be
    # a "complex" one, where the via list ends with the way turned into.
    simple = not via and not when.get("mode") and not when.get("during")
    found = []
    for a in starts:
        for b in ends:
            vias = [] if simple else via or [b]
            if len(vias) > MAX_VIAS:
                return "too many ways in between for Valhalla"
            found.append((a, vias, b, modes, when.get("during")))
    return found


SIGN_COLUMN = {"route_ref": "ref", "toward_route_ref": "ref_to", "street": "street"}


def _sign(pieces: dict[str, list[Piece]], rule: dict, emit) -> str | None:
    """Add a destination sign to the way it points at. Returns why not, if it cannot."""
    if rule["symbols"]:
        reason = "symbols"  # Valhalla has nowhere to put them
    else:
        reason = None
    if not rule["labels"]:
        return reason
    if rule["to_segment_id"] not in pieces:
        return "segment not in the data"
    target = pieces[rule["to_segment_id"]]
    found = _leaving(target, rule["to_connector_id"], rule["final_heading"])
    if not found:
        # Releases repeat a sign at every connector of the road it belongs to, even its far end.
        return "repeated where the turn it describes is impossible"
    for piece in (target[i] for i in found):
        heading = "forward" if piece.start == rule["to_connector_id"] else "backward"
        for label in rule["labels"]:
            # Valhalla keeps only place names per direction. On a two-way road the rest would also
            # show to traffic coming the other way, so put everything with the place names.
            column = SIGN_COLUMN.get(label["type"], heading) if not all(piece.cars) else heading
            emit(piece.way, column, _name(label["value"]))
    return reason
