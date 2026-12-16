"""Find roundabouts, which the Overture schema has no way to mark.

Valhalla treats a roundabout differently: it is slower, its turns are not charged as turns, and
directions say "take the third exit". Without the mark, a roundabout is a ring of sharp turns
that routes avoid, and directions describe each one.

A roundabout is taken to be a loop of one-way roads that is close to a circle, that turns the
way traffic goes round (left where it drives on the right), with no sharp bend, and that at least
three other roads meet. Checked against OSM's own junction=roundabout tags in Boston: 92% of what
this finds is a roundabout in OSM, most of the rest are traffic circles OSM does not tag, and it
finds 93% of the one-way roundabouts. A roundabout that the data does not make one-way, which
happens when OSM only implies it, is not found.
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
# Roads that cars can use, which are the ones a roundabout is made of and joined by.
NOT_FOR_CARS = ("footway", "cycleway", "steps", "path", "pedestrian", "bridleway", "track")


def find(con, drive_on_right: bool) -> set[str]:
    """Ids of the segments in the `segments` table that make up roundabouts."""
    con.execute(
        f"""CREATE OR REPLACE TEMP TABLE car_roads AS
            SELECT id, subclass, connectors, geometry, access_restrictions FROM segments
            WHERE subtype = 'road' AND class NOT IN {NOT_FOR_CARS}"""
    )
    meets = dict(
        con.execute(
            """SELECT c.connector_id, count(*) FROM
               (SELECT unnest(connectors) AS c FROM car_roads) GROUP BY 1"""
        ).fetchall()
    )
    # One way for everyone, which is how the conversion from OSM writes oneway=yes and -1.
    rows = con.execute(
        """WITH ruled AS (
             SELECT id, subclass, connectors, geometry, list_filter(access_restrictions,
               lambda r: r.access_type = 'denied' AND r.between IS NULL
                 AND r."when".heading IS NOT NULL AND r."when".mode IS NULL
                 AND r."when".vehicle IS NULL AND r."when"."using" IS NULL
                 AND r."when".recognized IS NULL AND r."when".during IS NULL) AS one_way
             FROM car_roads WHERE len(connectors) >= 2)
           SELECT id, subclass, connectors, one_way[1]."when".heading,
                  ST_AsText(ST_Force2D(geometry))
           FROM ruled WHERE len(one_way) = 1"""
    ).fetchall()
    con.execute("DROP TABLE car_roads")

    edges: dict[str, tuple[str, str, list[tuple[float, float]], float]] = {}
    starting: dict[str, list[str]] = defaultdict(list)
    ends: dict[str, list[str]] = {}
    avoid = set()
    for sid, subclass, connectors, denied, wkt in rows:
        line = _points(wkt)
        connectors = [c["connector_id"] for c in sorted(connectors, key=lambda c: c["at"])]
        start, end = connectors[0], connectors[-1]
        if denied == "forward":
            line, start, end = line[::-1], end, start
        edges[sid] = (start, end, line, _length(line))
        starting[start].append(sid)
        ends[sid] = connectors
        if subclass in NOT_THROUGH:
            avoid.add(sid)

    found: set[str] = set()
    for first in edges:
        if first in found or first in avoid:
            continue
        stack = [(first, [first], edges[first][3])]
        while stack:
            sid, path, meters = stack.pop()
            if edges[sid][1] == edges[first][0]:
                if _is_roundabout(path, meters, edges, ends, meets, drive_on_right):
                    found.update(path)
                    break
                continue
            line = edges[sid][2]
            for after in starting[edges[sid][1]]:
                more = meters + edges[after][3]
                if (after not in path and after not in avoid and more <= LONGEST_M
                        and len(path) < MOST_SEGMENTS
                        and abs(_bend(*_metres(line[-2], line[-1], edges[after][2][1]))) <= SHARPEST):  # fmt: skip
                    stack.append((after, [*path, after], more))
    return found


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
