"""Find roundabouts, which the Overture schema has no way to mark.

Valhalla treats a roundabout differently: it is slower, its turns are not charged as turns, and
directions say "take the third exit". Without the mark, a roundabout is a ring of sharp turns
that routes avoid, and directions describe each one.

A roundabout is taken to be a loop of one-way roads that is close to a circle, that turns the
way traffic goes round (left where it drives on the right), with no sharp bend, and that at least
three other roads meet, not counting driveways, parking aisles and service roads. Checked against
OSM's own junction=roundabout tags across the lower 48 states: 84% of the segments this marks are
roundabouts in OSM, and it finds 88% of the one-way ones. A roundabout that the data does not make
one-way, which happens when OSM only implies it, is not found: that is most of those missed.
"""

from __future__ import annotations

import math
from collections import defaultdict
from itertools import pairwise

LONGEST_M = 1200  # around the loop
MOST_SEGMENTS = 16
SHARPEST = math.radians(60)  # bend at any vertex
ROUND = 0.9  # 4πA/P², which is 1 for a circle and about 0.79 for a square
FEWEST_ROADS = 3  # other roads that meet the loop
# A loop through any of these is a drive, a car park or a highway junction.
NOT_THROUGH = ("driveway", "parking_aisle", "link")
# Driveways and the like lead off a loop of houses as often as off a roundabout, so they don't
# count among the roads that meet one, and a loop of service roads is a drive round a building.
MINOR = ("driveway", "parking_aisle")
# Roads that cars can use, which are the ones a roundabout is made of and joined by.
NOT_FOR_CARS = ("footway", "cycleway", "steps", "path", "pedestrian", "bridleway", "track")


def find(con, drive_on_right: bool) -> set[str]:
    """Ids of the segments in the `segments` table that make up roundabouts."""
    con.execute(
        f"""CREATE OR REPLACE TEMP VIEW car_roads AS
            SELECT * FROM segments WHERE subtype = 'road' AND class NOT IN {NOT_FOR_CARS}"""
    )
    # One way for everyone, which is how the conversion from OSM writes oneway=yes and -1. Only
    # what it takes to find the possible loops: the end connectors, the points at each end, and a
    # length no longer than the real one. Most are left out before their shape is read.
    kx = "111320 * cos(radians(greatest(abs(ST_YMin(geometry)), abs(ST_YMax(geometry)))))"
    end_points = ", ".join(f"ST_X(ST_PointN(geometry, {i})), ST_Y(ST_PointN(geometry, {i}))"
                     for i in ("1", "2", "ST_NPoints(geometry)::INT - 1", "ST_NPoints(geometry)::INT"))  # fmt: skip
    con.execute(
        f"""CREATE OR REPLACE TEMP TABLE one_way AS
            WITH ruled AS (
             SELECT id, list_transform(list_sort(list_transform(connectors,
                      lambda c: {{'at': c.at, 'id': c.connector_id}})), lambda c: c.id) AS ends,
                    [{end_points}] AS points, ST_Length(geometry) * least(110540, {kx}) AS shortest,
                    list_filter(access_restrictions,
               lambda r: r.access_type = 'denied' AND r.between IS NULL
                 AND r."when".heading IS NOT NULL AND r."when".mode IS NULL
                 AND r."when".vehicle IS NULL AND r."when"."using" IS NULL
                 AND r."when".recognized IS NULL AND r."when".during IS NULL) AS one_way
             FROM car_roads WHERE len(connectors) >= 2 AND ST_NPoints(geometry) >= 2
               AND coalesce(subclass, '') NOT IN {NOT_THROUGH} AND class <> 'service')
           SELECT id, ends, one_way[1]."when".heading = 'forward' AS backward, points
           FROM ruled WHERE len(one_way) = 1 AND shortest <= {LONGEST_M}"""
    )
    # Each one's first connector, last connector, and two points at each end, the way it goes.
    links = {}
    for sid, connectors, backward, (x1, y1, x2, y2, x3, y3, x4, y4) in con.execute(
        "FROM one_way"
    ).fetchall():
        ends = [(x1, y1), (x2, y2), (x3, y3), (x4, y4)]
        a, b = connectors[0], connectors[-1]
        links[sid] = (b, a, ends[::-1]) if backward else (a, b, ends)
    starting = defaultdict(list)
    for sid, (a, _, _) in links.items():
        starting[a].append(sid)
    # The roads each one may go on to without a sharp bend.
    nexts = {sid: [after for after in starting[b]
                   if abs(_bend(*_metres(p[2], p[3], links[after][2][1]))) <= SHARPEST]
             for sid, (_, b, p) in links.items()}  # fmt: skip
    kept = sorted(_on_loops(nexts))

    con.execute("CREATE OR REPLACE TEMP TABLE kept AS SELECT unnest(?::VARCHAR[]) AS id", [kept])
    rows = con.execute(
        """SELECT id, ends, backward, ST_AsText(ST_Force2D(geometry))
           FROM one_way JOIN kept USING (id) JOIN segments USING (id)"""
    ).fetchall()
    meets = dict(
        con.execute(
            f"""WITH wanted AS (SELECT DISTINCT unnest(ends) AS c FROM one_way JOIN kept USING (id))
               SELECT c.connector_id, count(*) FROM (SELECT unnest(connectors) AS c FROM car_roads
                 WHERE class <> 'service' AND coalesce(subclass, '') NOT IN {MINOR})
               WHERE c.connector_id IN (FROM wanted) GROUP BY 1"""
        ).fetchall()
    )
    for table in ("kept", "one_way"):
        con.execute(f"DROP TABLE {table}")
    con.execute("DROP VIEW car_roads")

    edges: dict[str, tuple[str, str, list[tuple[float, float]], float]] = {}
    on_loop: dict[str, list[str]] = {}
    for sid, connectors, backward, wkt in rows:
        line = _points(wkt)
        if backward:
            line = line[::-1]
        edges[sid] = (links[sid][0], links[sid][1], line, _length(line))
        on_loop[sid] = connectors
    found: set[str] = set()
    for first in kept:
        if first in found:
            continue
        stack = [(first, [first], edges[first][3])]
        while stack:
            sid, path, meters = stack.pop()
            if edges[sid][1] == edges[first][0]:
                if _is_roundabout(path, meters, edges, on_loop, meets, drive_on_right):
                    found.update(path)
                    break
                continue
            for after in nexts[sid]:
                if after not in edges:
                    continue
                more = meters + edges[after][3]
                if after not in path and more <= LONGEST_M and len(path) < MOST_SEGMENTS:
                    stack.append((after, [*path, after], more))
    return found


def _on_loops(nexts: dict[str, list[str]]) -> set[str]:
    """The segments that may be on a loop, given the ones each may go on to: leave out, over and
    over, those that nothing left leads into or out of."""
    before = defaultdict(list)
    for sid, afters in nexts.items():
        for after in afters:
            before[after].append(sid)
    ins = {sid: len(before[sid]) for sid in nexts}
    outs = {sid: len(afters) for sid, afters in nexts.items()}
    left = set(nexts)
    stack = [sid for sid in nexts if not ins[sid] or not outs[sid]]
    while stack:
        sid = stack.pop()
        if sid not in left:
            continue
        left.discard(sid)
        for after in nexts[sid]:
            ins[after] -= 1
            if not ins[after]:
                stack.append(after)
        for earlier in before[sid]:
            outs[earlier] -= 1
            if not outs[earlier]:
                stack.append(earlier)
    return left


def _is_roundabout(path, meters, edges, ends, meets, drive_on_right) -> bool:
    ring = [p for sid in path for p in edges[sid][2][:-1]]
    x0, y0 = ring[0]
    kx = 111320 * math.cos(math.radians(y0))
    ring = [((x - x0) * kx, (y - y0) * 110540) for x, y in ring]
    if len(ring) < 3:
        return False
    bends = [_bend(ring[i - 1], ring[i], ring[(i + 1) % len(ring)]) for i in range(len(ring))]
    turned = sum(bends)
    # Going round once turns through 360°, to the left where traffic drives on the right.
    if abs(abs(turned) - 2 * math.pi) > math.radians(45) or (turned > 0) != drive_on_right:
        return False
    if max(abs(b) for b in bends) > SHARPEST:
        return False
    area = abs(sum(x1 * y2 - x2 * y1 for (x1, y1), (x2, y2) in zip(ring, ring[1:] + ring[:1])))
    if 4 * math.pi * area / 2 / meters**2 < ROUND:
        return False
    # Each connector of the loop is where loop segments meet each other: count the rest.
    on_loop: dict[str, int] = defaultdict(int)
    for sid in path:
        for c in ends[sid]:
            on_loop[c] += 1
    return sum(meets[c] - n for c, n in on_loop.items()) >= FEWEST_ROADS


def _metres(*points):
    kx = 111320 * math.cos(math.radians(points[0][1]))
    return [(x * kx, y * 110540) for x, y in points]


def _bend(a, b, c) -> float:
    turn = math.atan2(c[1] - b[1], c[0] - b[0]) - math.atan2(b[1] - a[1], b[0] - a[0])
    return (turn + math.pi) % (2 * math.pi) - math.pi


def _points(wkt: str) -> list[tuple[float, float]]:
    inside = wkt[wkt.index("(") + 1 : wkt.rindex(")")]
    return [(float(x), float(y)) for x, y in (p.split()[:2] for p in inside.split(","))]


def _length(line: list[tuple[float, float]]) -> float:
    return sum(
        math.hypot((b[0] - a[0]) * 111320 * math.cos(math.radians(a[1])), (b[1] - a[1]) * 110540)
        for a, b in pairwise(line)
    )
