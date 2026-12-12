"""Flatten Overture road segments into ways, way nodes and turn restrictions for Valhalla.

Each segment is cut at every connector and at every `between` boundary of the rules we use, so
each piece has uniform attributes. A piece becomes one Valhalla way. Segments that list the same
connector id share a node there, whichever source they came from.

Cars only. Anything we drop is recorded with a reason, never silently ignored.
"""

from __future__ import annotations

import math
import struct
from collections.abc import Iterable
from itertools import pairwise
from pathlib import Path

# class: (valhalla road class, valhalla use, default km/h)
DRIVABLE = {
    "motorway": (0, 0, 105),
    "trunk": (1, 0, 90),
    "primary": (2, 0, 75),
    "secondary": (3, 0, 60),
    "tertiary": (4, 0, 50),
    "unclassified": (5, 0, 40),
    "residential": (6, 0, 35),
    "living_street": (6, 10, 35),
    "service": (7, 11, 25),
    "track": (7, 3, 25),
}
SERVICE_USE = {"driveway": 4, "alley": 5, "parking_aisle": 6}
SURFACE = {"paved": 0, "paving_stones": 1, "metal": 1, "unpaved": 4, "dirt": 4, "gravel": 5}
CLOSED = {"is_under_construction", "is_abandoned"}
CAR_MODES = {"vehicle", "motor_vehicle", "car"}
ALL_VEHICLES = 1769
MODE_BITS = {  # valhalla access bits
    "vehicle": ALL_VEHICLES, "motor_vehicle": ALL_VEHICLES, "car": 1 | 32 | 128, "hgv": 8,
    "truck": 8, "bus": 64, "motorcycle": 1024, "moped": 512, "hov": 128, "taxi": 32,
}  # fmt: skip
KMH = {"mph": 1.609344, "km/h": 1.0}
SNAP_M = 1.0  # use an existing vertex when a cut falls within this distance of it
CUT_AT = ("access_restrictions", "speed_limits", "road_flags", "road_surface")

# docker/writer.cc checks these headers, so the two sides cannot drift apart.
WAYS = (
    "way_id name road_class use link auto_f auto_b pedestrian speed speed_f speed_b "
    "speed_limit tagged_f tagged_b surface tunnel bridge dest_only drive_on_right"
).split()
NODES = "way_index shape_index node_id lon lat intersection".split()
RESTRICTIONS = "from_way via_node to_way modes".split()
WAY_MAP = "way_id segment_id source from_frac to_frac".split()
SKIPPED = "segment_id source reason".split()


def covers(between, t: float) -> bool:
    return not between or between[0] <= t <= between[1]


def parse_linestring(wkb: bytes) -> list[tuple[float, float]]:
    """Coordinates of a 2D little-endian WKB LineString, which is what DuckDB writes."""
    order, kind, n = struct.unpack_from("<BII", wkb)
    if order != 1 or kind != 2:
        raise ValueError(f"expected a 2D little-endian LineString, got type {kind}")
    flat = struct.unpack_from(f"<{2 * n}d", wkb, 9)
    return list(zip(flat[::2], flat[1::2]))


def car_access(rules, t: float, heading: str, skip) -> tuple[bool, bool]:
    """(allowed, destination only) for a car at fraction t. The last matching rule wins."""
    allowed, destination = True, False
    for rule in rules or []:
        when = rule["when"] or {}
        if not covers(rule["between"], t) or when.get("heading") not in (None, heading):
            continue
        if when.get("mode") and not CAR_MODES & set(when["mode"]):
            continue
        if when.get("vehicle"):
            skip("access rule: vehicle dimensions")
            continue
        if when.get("during"):
            skip("access rule: time of day")
            continue
        conditional = bool(when.get("using") or when.get("recognized"))
        if rule["access_type"] == "denied":
            if conditional:
                skip("access rule: denied for some users or purposes")
                continue
            allowed = False
        else:
            # A conditional "allowed" (e.g. as_private) does not deny anyone else by itself, but a
            # router should not cut through. Valhalla's destination-only says exactly that.
            allowed = True
            destination = destination or conditional
    return allowed, allowed and destination


def car_speed(rules, t: float, heading: str, skip) -> float | None:
    """Speed limit in km/h for a car at fraction t. The last matching rule wins."""
    limit = None
    for rule in rules or []:
        if not covers(rule["between"], t) or not rule["max_speed"]:
            continue
        when = rule["when"] or {}
        if any(v for k, v in when.items() if k != "heading"):
            skip("speed limit: conditional")
            continue
        if when.get("heading") not in (None, heading):
            continue
        unit = rule["max_speed"]["unit"]
        if unit not in KMH:
            skip("speed limit: unknown unit")
            continue
        limit = rule["max_speed"]["value"] * KMH[unit]
    return limit


class Vertex:
    __slots__ = ("frac", "lon", "lat", "connector", "cut", "node")

    def __init__(self, frac, lon, lat):
        self.frac, self.lon, self.lat = frac, lon, lat
        self.connector, self.cut, self.node = None, False, 0


class Line:
    """A segment's vertices, with cuts placed by length fraction."""

    def __init__(self, coords):
        dist = [0.0]
        for (x0, y0), (x1, y1) in pairwise(coords):
            kx = 111320.0 * math.cos(math.radians((y0 + y1) / 2))
            dist.append(dist[-1] + math.hypot((x1 - x0) * kx, (y1 - y0) * 110540.0))
        self.length = dist[-1]
        total = self.length or 1.0
        self.vertices = [Vertex(d / total, x, y) for d, (x, y) in zip(dist, coords)]
        self.vertices[0].cut = self.vertices[-1].cut = True
        self.vertices[-1].frac = 1.0

    def cut(self, at: float, connector: str | None = None) -> bool:
        """Cut at `at`. False if a different connector already sits on that exact spot."""
        near = min(self.vertices, key=lambda v: abs(v.frac - at))
        taken = connector and near.connector not in (None, connector)
        if abs(near.frac - at) * self.length > SNAP_M or (taken and near.frac != at):
            near = self._insert(at)
        elif taken:
            return False
        near.cut = True
        near.connector = near.connector or connector
        return True

    def _insert(self, at: float) -> Vertex:
        i = next(i for i, v in enumerate(self.vertices) if v.frac > at)
        a, b = self.vertices[i - 1], self.vertices[i]
        r = (at - a.frac) / (b.frac - a.frac)
        new = Vertex(at, a.lon + (b.lon - a.lon) * r, a.lat + (b.lat - a.lat) * r)
        self.vertices.insert(i, new)
        return new

    def pieces(self):
        cuts = [i for i, v in enumerate(self.vertices) if v.cut]
        for a, b in pairwise(cuts):
            if self.vertices[a].frac < self.vertices[b].frac:
                yield self.vertices[a : b + 1]


def write_graph(rows: Iterable[dict], out: Path, drive_on_right: bool) -> dict:
    """Write the TSV files docker/writer.cc reads, plus way_map.tsv and skipped.tsv."""
    files = {}
    for name, header in {
        "ways": WAYS, "waynodes": NODES, "restrictions": RESTRICTIONS,
        "way_map": WAY_MAP, "skipped": SKIPPED,
    }.items():  # fmt: skip
        files[name] = open(out / f"{name}.tsv", "w", encoding="utf-8", newline="\n")
        files[name].write("\t".join(header) + "\n")

    def emit(name: str, *values) -> None:
        files[name].write("\t".join(map(str, values)) + "\n")

    nodes: dict[str, int] = {}  # connector id -> node id
    node_count = way_count = restriction_count = 0
    # (segment, connector) -> [way ending there, way starting there], in segment direction
    touching: dict[tuple[str, str], list] = {}
    transitions = []

    def new_node() -> int:
        nonlocal node_count
        node_count += 1
        return node_count

    try:
        for seg in rows:
            reasons: set[str] = set()
            skip = reasons.add
            if seg["class"] in DRIVABLE:
                line = Line(parse_linestring(seg["wkb"]))
                for c in seg["connectors"]:
                    if not line.cut(c["at"], c["connector_id"]):
                        skip("connector: another connector is at the same position")
                for prop in CUT_AT:
                    for rule in seg[prop] or []:
                        for at in rule["between"] or []:
                            if 0.0 < at < 1.0:
                                line.cut(at)
                for v in line.vertices:
                    if v.connector is None:
                        v.node = new_node()
                    elif v.connector in nodes:
                        v.node = nodes[v.connector]
                    else:
                        v.node = nodes[v.connector] = new_node()
                for piece in line.pieces():
                    way = _way(seg, (piece[0].frac + piece[-1].frac) / 2, skip)
                    if way is None:
                        continue
                    way_count += 1
                    emit("ways", way_count, *way, int(drive_on_right))
                    emit("way_map", way_count, seg["id"], seg["source"],
                         piece[0].frac, piece[-1].frac)  # fmt: skip
                    for k, v in enumerate(piece):
                        emit("waynodes", way_count - 1, k, v.node, f"{v.lon:.7f}", f"{v.lat:.7f}",
                             int(k in (0, len(piece) - 1)))  # fmt: skip
                    for side, v in enumerate((piece[-1], piece[0])):
                        if v.connector:
                            key = (seg["id"], v.connector)
                            touching.setdefault(key, [None, None])[side] = way_count
                for pt in seg["prohibited_transitions"] or []:
                    transitions.append((seg["id"], seg["source"], pt))
            else:
                skip("not a car road")
            for reason in sorted(reasons):
                emit("skipped", seg["id"], seg["source"], reason)

        for seg_id, source, pt in transitions:
            found = _restrictions(seg_id, pt, touching)
            if isinstance(found, str):
                emit("skipped", seg_id, source, f"turn restriction: {found}")
                continue
            connector = pt["sequence"][0]["connector_id"]
            for from_way, to_way, modes in found:
                emit("restrictions", from_way, nodes[connector], to_way, modes)
                restriction_count += 1
    finally:
        for f in files.values():
            f.close()
    return {"ways": way_count, "turn restrictions": restriction_count}


def _way(seg: dict, t: float, skip) -> list | None:
    """Attributes of the piece around fraction t, in WAYS order without id and driving side."""
    flags = {
        f for r in seg["road_flags"] or [] if covers(r["between"], t) for f in r["values"] or []
    }
    if flags & CLOSED:
        skip("road closed: under construction or abandoned")
        return None
    road_class, use, default = DRIVABLE[seg["class"]]
    if seg["class"] == "service":
        use = SERVICE_USE.get(seg["subclass"], use)
    surface = 0
    for r in seg["road_surface"] or []:
        if covers(r["between"], t):
            surface = SURFACE.get(r["value"], 0)
    forward, dest_f = car_access(seg["access_restrictions"], t, "forward", skip)
    backward, dest_b = car_access(seg["access_restrictions"], t, "backward", skip)
    speed_f = car_speed(seg["speed_limits"], t, "forward", skip)
    speed_b = car_speed(seg["speed_limits"], t, "backward", skip)
    speed = speed_f or speed_b or default
    return [
        " ".join((seg["name"] or "").split()),
        road_class, use, int(seg["subclass"] == "link" or "is_link" in flags),
        int(forward), int(backward), int(seg["class"] != "motorway"),
        round(speed, 1), round(speed_f or speed, 1), round(speed_b or speed, 1),
        round(max(speed_f or 0, speed_b or 0), 1), int(bool(speed_f)), int(bool(speed_b)),
        surface, int("is_tunnel" in flags), int("is_bridge" in flags), int(dest_f or dest_b),
    ]  # fmt: skip


def _restrictions(seg_id: str, pt: dict, touching: dict) -> list[tuple] | str:
    """(from way, to way, modes) for a prohibited transition, or why it cannot be used."""
    sequence, when = pt["sequence"] or [], pt["when"] or {}
    if len(sequence) != 1:
        return "more than one connector"
    if any(when.get(k) for k in ("during", "using", "recognized", "vehicle")):
        return "conditional"
    if pt["between"]:
        return "applies to part of a segment"
    modes = ALL_VEHICLES
    if when.get("mode"):
        modes = 0
        for m in when["mode"]:
            modes |= MODE_BITS.get(m, 0)
        if not modes:
            return "not for motor vehicles"
    connector = sequence[0]["connector_id"]
    source = touching.get((seg_id, connector))
    target = touching.get((sequence[0]["segment_id"], connector))
    if not source or not target:
        return "segment not in the data"
    ends = {"forward": source[:1], "backward": source[1:]}.get(when.get("heading"), source)
    starts = {"forward": target[1:], "backward": target[:1]}.get(pt["final_heading"], target)
    found = [(a, b, modes) for a in ends for b in starts if a and b]
    return found or "headings do not meet at the connector"
