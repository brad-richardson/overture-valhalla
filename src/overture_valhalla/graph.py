"""Flatten Overture segments into ways, way nodes, turn restrictions and signs for Valhalla.

Each segment is cut at every connector and wherever a rule starts or ends, so each piece has
uniform attributes. Neighbouring pieces of a segment whose attributes are all the same are then
joined into one Valhalla way, which keeps a node at each connector between them, so Valhalla still
makes an edge from each piece. Segments that list the same connector id share a node there,
whichever source they came from.

`flatten` handles one batch of segments on its own, so batches can run in parallel. `connect`
then adds what links segments together: turn restrictions and signs.

Anything we drop is recorded with a reason, never silently ignored. Defaults that Overture leaves
to the application (who may use a footway, how fast a track is) follow Valhalla's lua/graph.lua.
"""

from __future__ import annotations

import math
import re
import struct
import sys
from bisect import bisect_left, bisect_right
from collections import Counter
from collections.abc import Iterable
from itertools import count, groupby, pairwise
from pathlib import Path
from typing import NamedTuple

from . import records
from .points import Point, read
from .rules import (
    BIKE,
    BUS,
    CAR,
    EMERGENCY,
    EVERYONE,
    FOOT,
    MAX_WEIGHT,
    MOPED,
    MOTORCYCLE,
    TAXI,
    TRUCK,
    WHEELCHAIR,
    Access,
    access,
    covers,
    modes_of,
    speeds,
    value_at,
)  # fmt: skip
from .sql import literal

# Valhalla `use` values
ROAD, TRACK, LIVING_STREET, SERVICE, CYCLEWAY, SIDEWALK, FOOTWAY, STEPS, PATH, PEDESTRIAN = (
    0, 3, 10, 11, 20, 24, 25, 26, 27, 28,
)  # fmt: skip
BRIDLEWAY, CROSSING, OTHER, FERRY, CONSTRUCTION = 29, 32, 40, 41, 43
# class: (valhalla road class, use, default km/h, default modes, default surface)
CLASSES = {
    "motorway": (0, ROAD, 105, EVERYONE & ~(FOOT | BIKE | MOPED), 0),
    "trunk": (1, ROAD, 90, EVERYONE, 0),
    "primary": (2, ROAD, 75, EVERYONE, 0),
    "secondary": (3, ROAD, 60, EVERYONE, 0),
    "tertiary": (4, ROAD, 50, EVERYONE, 0),
    "unclassified": (5, ROAD, 40, EVERYONE, 0),
    "residential": (6, ROAD, 35, EVERYONE, 0),
    "living_street": (7, LIVING_STREET, 25, EVERYONE, 0),
    "service": (7, SERVICE, 25, EVERYONE, 0),
    "track": (7, TRACK, 15, EVERYONE, 4),
    "pedestrian": (7, PEDESTRIAN, 25, FOOT, 3),
    "footway": (7, FOOTWAY, 25, FOOT, 3),
    "steps": (7, STEPS, 25, FOOT | BIKE, 1),
    "path": (7, PATH, 25, FOOT | BIKE, 3),
    "cycleway": (7, CYCLEWAY, 25, BIKE, 1),
    # Nobody by default: only segments whose rules let someone in are used.
    "bridleway": (7, BRIDLEWAY, 25, 0, 3),
    "unknown": (7, OTHER, 25, 0, 1),
}
DRIVEWAY_KMH = 12
KEEP_USE = (TRACK, LIVING_STREET, SERVICE)  # whoever may use them
DRIVES = (4, 5, 6)  # driveway, alley and parking aisle
PRIVATE_USE = ("driveway", "parking_aisle")
SUBCLASS_USE = {
    "driveway": 4, "alley": 5, "parking_aisle": 6, "sidewalk": SIDEWALK, "crosswalk": CROSSING,
    "cycle_crossing": CYCLEWAY,
}  # fmt: skip
SURFACE = {"paved": 0, "metal": 0, "paving_stones": 1, "dirt": 4, "unpaved": 5, "gravel": 5}
MAX_SPEED = 140  # the fastest Valhalla assumes
MAX_VIAS = 31
# Valhalla applies a turn restriction without a mode to these
TURNING = CAR | MOPED | TAXI | BUS | BIKE | TRUCK | EMERGENCY | MOTORCYCLE
SHORT_TON = 0.90718474  # tonnes
WGS84_A, WGS84_E2 = 6378137.0, 0.00669437999014
SNAP_M = 1.0  # use an existing vertex when a cut falls within this distance of it
BRANCH_M = 30.0  # how far past a junction to look, to tell the left exit from the right one
SHARP = 120  # degrees
# Between the turns from one side and from the other, to tell whose exits they are.
CLEAR = 20  # degrees
LINK = 8  # where `link` is in the columns of a way
CUT_AT = ("access_restrictions", "speed_limits", "road_flags", "road_surface", "subclass_rules",
          "level_rules", "routes")  # fmt: skip

CLOSED = Access(0, 0, False, frozenset())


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


def parse_linestring(wkb: bytes) -> list[tuple[float, float]]:
    """Coordinates of a 2D little-endian WKB LineString, which is what DuckDB writes."""
    order, kind, n = struct.unpack_from("<BII", wkb)
    if order != 1 or kind != 2:
        raise ValueError(f"expected a 2D little-endian LineString, got type {kind}")
    flat = struct.unpack_from(f"<{2 * n}d", wkb, 9)
    return list(zip(flat[::2], flat[1::2]))


class Vertex:
    __slots__ = ("frac", "lon", "lat", "connector", "cut", "node", "stop")

    def __init__(self, frac, lon, lat):
        self.frac, self.lon, self.lat = frac, lon, lat
        self.connector, self.cut, self.node = None, False, 0
        self.stop = False  # a node even inside a way: at a connector, or a point such as a gate


class Line:
    """A segment's vertices, with cuts placed by length fraction."""

    def __init__(self, coords):
        dist = [0.0]
        for a, b in pairwise(coords):
            dist.append(dist[-1] + _metres(*a, *b))
        self.length = dist[-1]
        total = self.length or 1.0
        self.vertices = [Vertex(d / total, x, y) for d, (x, y) in zip(dist, coords)]
        self.vertices[0].cut = self.vertices[-1].cut = True
        self.vertices[-1].frac = 1.0
        self.fracs = [v.frac for v in self.vertices]  # kept in step with vertices

    def cut(self, at: float, connector: str | None = None, node: int = 0) -> bool:
        """Cut at `at`. False if a different connector already sits on that exact spot."""
        near = self.vertices[self._nearest(at)]
        taken = connector and near.connector not in (None, connector)
        if abs(near.frac - at) * self.length > SNAP_M or (taken and near.frac != at):
            near = self._insert(at)
        elif taken:
            return False
        near.cut = True
        if connector and near.connector is None:
            near.connector, near.node, near.stop = connector, node, True
        return True

    def _nearest(self, at: float) -> int:
        """The first of the vertices nearest to `at`."""
        fracs = self.fracs
        i = bisect_left(fracs, at)
        best = i if i < len(fracs) else None
        if i > 0:
            j = bisect_left(fracs, fracs[i - 1])
            if best is None or at - fracs[j] <= fracs[best] - at:
                best = j
        return best

    def _insert(self, at: float) -> Vertex:
        i = bisect_right(self.fracs, at)
        a, b = self.vertices[i - 1], self.vertices[i]
        r = (at - a.frac) / (b.frac - a.frac)
        new = Vertex(at, a.lon + (b.lon - a.lon) * r, a.lat + (b.lat - a.lat) * r)
        self.vertices.insert(i, new)
        self.fracs.insert(i, at)
        return new

    def attach(self, points: list[dict]) -> list[tuple[Vertex, Point]]:
        """The vertices that infrastructure points sit on."""
        if not points:
            return []
        at = {(round(p["x"], 7), round(p["y"], 7)): p for p in points}
        found = []
        for v in self.vertices:
            p = at.get((round(v.lon, 7), round(v.lat, 7)))
            if p and (point := read(p["kind"], p["tags"], p["name"])):
                v.cut = v.cut or point.splits
                v.stop = v.stop or point.splits
                found.append((v, point))
        return found

    def bearing(self, v: Vertex, step: int) -> float:
        """Of the line from v to the point BRANCH_M further on (step 1) or back (step -1)."""
        i, reach = self.vertices.index(v), BRANCH_M / (self.length or 1.0)
        last = v
        while 0 <= (i := i + step) < len(self.vertices):
            here, last = last, self.vertices[i]
            if (gone := abs(last.frac - v.frac)) >= reach:
                r = 1 - (gone - reach) / (abs(last.frac - here.frac) or 1.0)
                lon = here.lon + (last.lon - here.lon) * r
                lat = here.lat + (last.lat - here.lat) * r
                return _bearing(v.lon, v.lat, lon, lat)
        return _bearing(v.lon, v.lat, last.lon, last.lat)

    def pieces(self):
        cuts = [i for i, v in enumerate(self.vertices) if v.cut]
        for a, b in pairwise(cuts):
            if self.vertices[a].frac < self.vertices[b].frac:
                yield self.vertices[a : b + 1]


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


def _bearing(lon0: float, lat0: float, lon1: float, lat1: float) -> float:
    kx = math.cos(math.radians((lat0 + lat1) / 2))
    return math.degrees(math.atan2((lon1 - lon0) * kx, lat1 - lat0))


def flatten(rows: Iterable[dict], out: Path, part: int, first_way: int, first_node: int,
            options: Options) -> Batch:  # fmt: skip
    """Write one batch. Way ids count up from first_way and new node ids from first_node."""
    way, node, restricted = first_way - 1, first_node - 1, 0
    batch = Batch({}, Counter())
    with records.Records(out, part, records.LOCAL + records.REPORTS + records.LINKS) as files:
        emit = files.emit
        for seg in rows:
            reasons: set[str] = set()
            skip = reasons.add
            line = Line(parse_linestring(seg["wkb"]))
            for c, node_id in zip(seg["connectors"], seg["nodes"]):
                if not line.cut(c["at"], c["connector_id"], node_id):
                    skip("connector: another connector is at the same position")
            ranges = []  # of rules for part of the segment
            for rules in (*(seg[prop] for prop in CUT_AT), (seg["names"] or {}).get("rules")):
                for rule in rules or []:
                    if between := rule["between"]:
                        ranges.append(between)
                        for at in between:
                            if 0.0 < at < 1.0:
                                line.cut(at)
            points = line.attach(seg["points"] or [])
            for v in line.vertices:
                if not v.node:
                    node += 1
                    v.node = node
            for v, point in points:
                *numbers, number, name, _, _ = point
                # A semicolon in a number does separate two of them.
                emit("points", v.node, *numbers, _text(number), _name(name))
            # The road past such a point gets a way of its own, to hold the number.
            split = {v: p for v, p in points if p.exit_left or p.exit_right}
            # Turn restrictions and signs name the pieces of the segments they refer to, so those
            # keep a way for each piece.
            join = not seg["referenced"]
            runs: list[tuple[list[Vertex], tuple]] = []
            # Pieces covered by the same rules come out the same, and most segments have no rule
            # for part of them, so each set of rules is worked out once.
            known: dict[tuple[bool, ...], tuple | None] = {}
            for piece in line.pieces():
                t = (piece[0].frac + piece[-1].frac) / 2
                key = tuple(covers(b, t) for b in ranges)
                if key not in known:
                    known[key] = _way(seg, t, options, skip)
                made = known[key]
                if made is None:
                    runs.append(([], ()))  # a gap: nothing joins across it
                elif (join and runs and runs[-1][1] == made and runs[-1][0][-1] is piece[0]
                      and split.keys().isdisjoint((runs[-1][0][0], piece[0], piece[-1]))):  # fmt: skip
                    runs[-1][0].extend(piece[1:])
                else:
                    runs.append((list(piece), made))
            before = way
            for vertices, made in runs:
                if not vertices:
                    continue
                columns, restrictions, timed_speeds, cars = made
                start, end = vertices[0], vertices[-1]
                way += 1
                emit(
                    "ways",
                    way,
                    *columns,
                    int(options.drive_on_right),
                    seg["id"],
                    seg["source"],
                    start.frac,
                    end.frac,
                )
                for k, v in enumerate(vertices):
                    emit("waynodes", way, k, v.node, round(v.lon, 7), round(v.lat, 7),
                         int(v is start or v is end or v.stop))  # fmt: skip
                for index, (direction, r) in enumerate(restrictions):
                    emit("access", way, r.kind, r.value, r.modes, direction,
                         r.except_destination, _text(r.during), index)  # fmt: skip
                    restricted += 1
                for index, (kmh, during) in enumerate(timed_speeds):
                    emit("speeds", way, kmh, _text(during), index)
                for v, step in ((start, 1), (end, -1)):
                    if not (point := split.get(v)):
                        continue
                    away = line.bearing(v, step)
                    for leaves, open_ in ((True, cars[step < 0]), (False, cars[step > 0])):
                        if open_:
                            emit("branches",
                                v.node, way, leaves, away if leaves else away + 180,
                                bool(columns[LINK]), _text(point.exit_left),
                                _text(point.exit_right))  # fmt: skip
                if seg["referenced"]:
                    emit(
                        "pieces",
                        seg["id"],
                        way,
                        start.connector,
                        end.connector,
                        start.frac,
                        end.frac,
                        *cars,
                    )
            if way > before:  # count the segment once even if split into multiple ways
                batch.sources[seg["source"]] += 1
            key = seg["id"], seg["source"]
            for reason in sorted(reasons):
                emit("skipped", *key, reason)
    batch.counts.update({"ways": way - first_way + 1, "size and time limits": restricted})
    return batch


def _text(value: str | None) -> str:
    """Text that is safe in a TSV field."""
    return " ".join((value or "").split())


def _name(value: str | None) -> str:
    """A single name. Valhalla would read a semicolon as a separator between names."""
    return _text(value).replace(";", ",")


def _split(value: str | None) -> str:
    """A road's name, or several with semicolons between them, as OSM and Valhalla have them."""
    return ";".join(dict.fromkeys(n for part in (value or "").split(";") if (n := _text(part))))


def _names(seg: dict, t: float) -> dict[str, str]:
    """Names for the piece around t. Translations are left out: see docs/coverage.md."""
    names = seg["names"] or {}
    found = {"name": names.get("primary") or "", "left": "", "right": "", "official": ""}
    alternate: dict[str, None] = {}
    rules = names.get("rules") or []
    # A primary name that is also given for part of the road does not apply to the rest of it.
    if any(r["variant"] == "common" and r["between"] and r["value"] == found["name"]
           for r in rules):  # fmt: skip
        found["name"] = ""
    # Without a name in OSM, Overture makes an alternate one the primary. It is still an alternate.
    given = {r["variant"] for r in rules if r["value"] == found["name"] and not r["language"]}
    if given and given <= {"alternate", "short"}:
        found["name"] = ""
    for r in rules:
        if not covers(r["between"], t) or r["language"]:
            continue
        if r["variant"] == "common":
            found[r["side"] or "name"] = r["value"]
        elif r["variant"] == "official":
            found["official"] = r["value"]
        else:
            alternate[_split(r["value"])] = None
    found = {k: _split(v) for k, v in found.items()}
    if found["left"] or found["right"]:  # Valhalla wants both sides or neither
        found["left"] = found["left"] or found["name"]
        found["right"] = found["right"] or found["name"]
    if found["official"] == found["name"]:
        found["official"] = ""
    alternate.pop(found["name"], None)
    return {**found, "alternate": ";".join(alternate)}


def _refs(routes, t: float) -> str:
    """Route numbers the way Valhalla's guidance expects them, such as `I 95;US 1`."""
    refs: dict[str, None] = {}
    american = True
    for r in routes or []:
        if r["ref"] and covers(r["between"], t):
            network = (r["network"] or "").split(":")
            refs[_route_number(_name(r["ref"]), network)] = None
            american = american and network[0] == "US"
    # The routes come in no set order, but the first number is the one people see. OSM's `ref` in the US mostly
    # has the interstates first, then US, state, county and historic routes, each by number.
    return ";".join(sorted(refs, key=_us_order) if american else refs)


def _us_order(ref: str) -> tuple[int, int]:
    letters = ref.split(" ")[0]
    number = re.search(r"\d+", ref)
    rank = 4 if ref.endswith(" Hist") else {"I": 0, "US": 1, "CR": 3, "CTH": 3}.get(letters, 2)
    return rank, int(number[0]) if number else sys.maxsize


BANNERS = {"Business", "Bypass", "Alternate", "Truck", "Spur", "Loop"}
# What can follow a state in a network's name and isn't a county, in any case: `US:TX:Loop`, but `US:TX:Loving`.
STATEWIDE = {b.lower() for b in BANNERS} | set(
    "beltway byway connector detour express former freeway frontage future historic indian intercounty "
    "legislative link local minimum_maintenance_state_forest named old parkway primary primary_urban rec "
    "recreational rustic scenic secondary supplemental temporary tertiary thruway toll tour town trunk "
    "turnpike unconstructed".split()
)
NOT_COUNTIES = {("TX", "Park"), ("VA", "Herndon")}  # park roads, and a town
COUNTY_LETTERS = {"WI": "CTH", "LA": "PR"}  # elsewhere CR, the most common form in OSM
# The letters OSM puts before the number, where they aren't the state's.
STATE_LETTERS = {
    "FL": "SR", "IN": "SR", "NV": "SR", "OH": "SR", "UT": "SR", "WA": "SR", "MI": "M", "NE": "N-",
}  # fmt: skip
SYSTEM_LETTERS = {
    ("TX", "FM"): "FM", ("TX", "RM"): "RM", ("TX", "Loop"): "Loop", ("TX", "Spur"): "Spur",
    ("TX", "Park"): "PR", ("TX", "Beltway"): "BW", ("VA", "Secondary"): "SR",
    ("TN", "primary"): "SR", ("TN", "secondary"): "SR", ("NE", "Spur"): "S-", ("NE", "Link"): "L-",
    ("UT", "FA"): "FA", ("FL", "FR"): "FR",  # federal aid, frontage roads
}  # fmt: skip
FORESTS = (
    "USFS",
    "NFSR",
    "NSFR",
)  # US:NFSR:Klamath:NF ends with its letters, US:USFS:minor doesn't
FOREST_LETTERS = ("FR", "NF", "NFR", "FS")
ADDED = {**{b: b for b in BANNERS}, "Historic": "Hist", "Toll": "Toll", "Old": "Old"}
# Outside the US the number mostly stands alone. These are where OSM puts letters before it.
OTHER_LETTERS = {
    ("MX", "MX"): "MEX", ("CA", "BC"): "BC", ("CA", "NB"): "NB",
    ("CA", "MB", "PTH"): "PTH", ("CA", "MB", "PR"): "PR",
}  # fmt: skip
HAS_LETTERS = re.compile(r"(CR|CTH|CH|CSAH|PR)[ -]?(?=\d)|(CR|CTH|CH|CSAH|PR) ", re.IGNORECASE)


def _route_number(ref: str, network: list[str]) -> str:
    """`I 95`, `MA 2A`, `FM 1378`, `CR 7`: the letters come from the network, `US:I`, `US:MA`, `US:TX:FM`
    or `US:MN:Itasca:CSAH`.

    Outside the US the ref is already complete (A 8, M1), but for Mexico and some of Canada.
    """
    if network[0] in ("MX", "CA") and ref[:1].isdigit():
        letters = OTHER_LETTERS.get(tuple(network)) or OTHER_LETTERS.get(tuple(network[:2]))
        if not letters and network[0] == "MX" and len(network) == 2:
            letters = network[1]  # a state's: CHIH 7
        return f"{letters} {ref}" if letters else ref
    if network[0] != "US" or len(network) < 2:
        return ref
    state, *rest = network[1:]
    county = _county(state, rest)
    if county is None:
        # Missouri's lettered routes are signed as MO B, as OSM tags them.
        lettered = rest == ["Supplemental"] and state == "MO"
        if not (ref[:1].isdigit() or lettered):
            return ref
        if letters := SYSTEM_LETTERS.get((state, *rest[:1])):
            rest = rest[1:]  # Loop 360, not Loop 360 Loop
        elif state in FORESTS:
            letters = rest[-1] if rest and rest[-1] in FOREST_LETTERS else "FR"
        else:
            letters = STATE_LETTERS.get(state, state)
        number = letters + ref if letters.endswith("-") else f"{letters} {ref}"
        return " ".join([number, *(ADDED[n] for n in rest[:1] if n in ADDED)])
    if m := HAS_LETTERS.match(ref):  # some refs already say CR 10, or Cr 10
        return m[0].upper() + ref[m.end() :]
    # Michigan's are mostly bare in OSM, as are lettered ones in Illinois (A15) and South Carolina
    # (S-46-159).
    bare = state == "MI" or (state in ("IL", "SC") and not ref[:1].isdigit())
    if not county or bare:
        return ref
    return " ".join([COUNTY_LETTERS.get(state, "CR"), ref, *(n for n in rest if n in BANNERS)])


def _county(state: str, rest: list[str]) -> bool | None:
    """Whether a network is a county's: `US:FL:CR`, `US:WI:Dane`, `US:OH:LUC`, `US:MN:Itasca:CSAH`.

    None for a state's own network, and False for one inside a county, such as a township's.
    """
    if len(state) != 2 or state in ("US", "NF", "FS") or not rest:
        return None
    if {"CR", "CSAH", "County"} & set(rest):
        return True
    place = rest[0]
    named = (
        place.lower() not in STATEWIDE
        and (state, place) not in NOT_COUNTIES
        and not place.isupper()
    )
    if not named and not (state == "OH" and len(place) == 3):  # Ohio's counties go by three letters
        return None
    return all(n in BANNERS for n in rest[1:])


def _way(seg: dict, t: float, options: Options, skip):
    """(columns, restrictions, timed speeds, car directions) for the piece around t, or None."""
    flags = {
        f for r in seg["road_flags"] or [] if covers(r["between"], t) for f in r["values"] or []
    }
    ferry = seg["subtype"] == "water"
    if ferry:
        # Releases do not say whether a ferry takes cars, so assume it does not.
        default = EVERYONE if options.cars_on_ferries else FOOT | BIKE
        road_class, use, kmh, surface = 2, FERRY, 0, 0
    else:
        road_class, use, kmh, default, surface = CLASSES[seg["class"]]
    subclass = value_at(seg["subclass_rules"], t, default=seg["subclass"])
    use = SUBCLASS_USE.get(subclass, use)
    if use == CROSSING:
        surface = 1  # paved, as in Valhalla, where a footway is compacted
    if subclass == "driveway":
        kmh = DRIVEWAY_KMH
    surface = SURFACE.get(value_at(seg["road_surface"], t), surface)

    both = [access(seg["access_restrictions"], default, t, h, skip, seg["class"])
            for h in ("forward", "backward")]  # fmt: skip
    forward, backward = both
    modes = forward.modes | backward.modes
    if not modes:
        if default:
            skip("closed to everyone")
        else:
            skip(f"{seg['class']}: no rule says who may use it")
        return None
    if use not in (FERRY, STEPS) and not ferry:  # as Valhalla does for roads left to one mode
        if not modes & (FOOT | CAR) and modes & BIKE and use not in KEEP_USE:
            use = CYCLEWAY
        elif modes == FOOT and use in (ROAD, BRIDLEWAY, *DRIVES):
            use = PEDESTRIAN
    cycle_lane = 0
    if use in (CYCLEWAY, FOOTWAY, PATH) and modes & BIKE:  # separated, dedicated or shared
        cycle_lane = 3 if not modes & FOOT else 2 if use == CYCLEWAY else 1
    if "is_under_construction" in flags:
        # As in Valhalla: nobody may use it, unless a request says to ignore construction.
        use, forward, backward = CONSTRUCTION, CLOSED, CLOSED

    if seg.get("short_tons"):
        # Valhalla takes every weight in these countries to be in short tons, and converts it.
        forward, backward = (a._replace(restrictions=frozenset(
            r._replace(value=round(r.value / SHORT_TON)) if r.kind == MAX_WEIGHT else r
            for r in a.restrictions)) for a in (forward, backward))  # fmt: skip
    restrictions = [(0, r) for r in sorted(forward.restrictions & backward.restrictions)]
    restrictions += [(1, r) for r in sorted(forward.restrictions - backward.restrictions)]
    restrictions += [(2, r) for r in sorted(backward.restrictions - forward.restrictions)]

    ahead, back = [speeds(seg["speed_limits"], t, h, skip) for h in ("forward", "backward")]
    timed = {s.timed for s, a in ((ahead, forward), (back, backward)) if a.modes & CAR}
    if len(timed) > 1:
        skip("speed limit: timed, different in each direction")
        timed = set()
    tagged = [min(s.car, MAX_SPEED) if s.car else 0 for s in (ahead, back)]
    refs = _refs(seg["routes"], t)
    names = _names(seg, t)
    numbers = refs.split(";")
    for k in ("name", "official", "alternate"):  # AL 181 once, as in Valhalla
        names[k] = ";".join(n for n in names[k].split(";") if n not in numbers)
    if names["alternate"] and not options.alternate_names:
        names["alternate"] = ""
    # On a way with no cars, it's walkers and bikes that Valhalla keeps from cutting through.
    users = CAR if modes & CAR else modes
    private = (forward.destination | backward.destination) & users == users
    columns = [
        names["name"], names["left"], names["right"], names["official"], names["alternate"],
        refs, road_class, use,
        int(subclass == "link" or "is_link" in flags), forward.modes, backward.modes,
        # Valhalla's own build keeps through traffic off driveways and parking aisles.
        int(private or subclass in PRIVATE_USE),
        int(bool((forward.destination | backward.destination) & TRUCK) or subclass in PRIVATE_USE),
        int(forward.truck_route or backward.truck_route),
        # Whole km/h, as Valhalla rounds them: 50 mph is 80, where 80.5 would become 81.
        round(tagged[0] or tagged[1] or kmh), round(tagged[0]), round(tagged[1]),
        round(max(ahead.car or 0, back.car or 0)),
        round(ahead.truck or 0), round(back.truck or 0),
        surface, int("is_tunnel" in flags), int("is_bridge" in flags), int("is_indoor" in flags),
        value_at(seg["level_rules"], t, default=0), cycle_lane, int(ferry),
        int(bool(seg.get("roundabout"))),
    ]  # fmt: skip
    cars = bool(forward.modes & CAR), bool(backward.modes & CAR)
    return columns, restrictions, sorted(timed.pop()) if timed else [], cars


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
