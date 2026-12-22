"""Compare two Valhalla tile sets edge by edge: Valhalla's own build from OSM, and one from Overture.

    uv run python checks/edges.py OSM_TILES OVERTURE_TILES [--out build/check/edges]

Each folder is one that docker/build_tiles.sh or Valhalla's own build wrote, with valhalla.json
and graph/. Edges are matched by their two ends, to 10 cm, whichever way round, so only edges that
both builds cut at the same places are compared; the report says how much road that is. For each
attribute it gives how much of that road the two disagree on, overall and by road class, with the
most common pairs of values. Weighted by length, so a long motorway counts for more than a short
driveway.

Where the trip comparison in checks/osm.py shows the differences that change routes, this shows
every difference in the data, including those that only change costs, guidance or rarely used
options, such as hazardous loads.

Turn restrictions are compared turn by turn, each given by the last stretch of road before it and the
first one after, so they are compared even where the two builds cut roads in different places. Signs
are compared in the same way, by the first stretch of the road they are on, and signals, stops and
yields by the last stretch before them. Gates, bollards, toll booths and the like are compared by
where they are.

Connectivity: which roads cars cannot reach from the main network, or get back from, in each build,
and whether the other build connects them, with or without a ferry. Turn restrictions and timed
rules are not taken into account here.
"""

import argparse
import json
import subprocess
import time
from pathlib import Path

import duckdb
import numpy as np

from overture_valhalla.compare import BUILDER
from overture_valhalla.loader import cores

HERE = Path(__file__).parent
ROAD_CLASS = ["motorway", "trunk", "primary", "secondary", "tertiary", "unclassified",
              "residential", "service/other"]  # fmt: skip
USE = {0: "road", 1: "ramp", 2: "turn channel", 3: "track", 4: "driveway", 5: "alley",
       6: "parking aisle", 7: "emergency access", 8: "drive-through", 9: "cul-de-sac",
       10: "living street", 11: "service road", 20: "cycleway", 21: "mountain bike",
       24: "sidewalk", 25: "footway", 26: "steps", 27: "path", 28: "pedestrian", 29: "bridleway",
       32: "crossing", 33: "elevator", 34: "escalator", 40: "other", 41: "ferry",
       42: "rail ferry", 43: "construction"}  # fmt: skip
SURFACE = ["paved smooth", "paved", "paved rough", "compacted", "dirt", "gravel", "path",
           "impassable"]  # fmt: skip
CYCLE_LANE = ["none", "shared", "dedicated", "separated"]
LIMIT = {0: "hazmat", 1: "height", 2: "width", 3: "length", 4: "weight", 5: "axle load",
         6: "timed allowed", 7: "timed denied", 8: "destination", 9: "axles"}  # fmt: skip
MODES = {"car": 1, "foot": 2, "bike": 4, "truck": 8, "bus": 64, "motorcycle": 1024}
FLAGS = ["toll", "tunnel", "bridge", "roundabout", "link", "bike_network", "sidewalk_left",
         "sidewalk_right", "destonly", "destonly_hgv", "not_thru", "truck_route", "internal",
         "dismount", "use_sidepath", "lit", "sign", "shoulder", "hov", "indoor",
         "ctry_crossing"]  # fmt: skip
SAME = ["lanes", "cycle_lane", "surface", "density", "speed_limit", "truck_speed", "sac_scale",
        "speed_type", "layer", "conditional_speeds"]  # fmt: skip
SIGN = ["exit number", "exit branch", "exit toward", "exit name", "guide branch", "guide toward",
        "junction name", "guidance view junction", "guidance view signboard", "toll name"]  # fmt: skip
NODE = {1: "gate", 2: "bollard", 3: "toll booth", 8: "parking", 9: "motorway junction",
        10: "border control", 11: "toll gantry", 12: "sump buster", 13: "building entrance",
        14: "elevator"}  # fmt: skip
FERRY = 41
POINTS = [f"{end}_{xy}" for end in ("s0", "s1", "e0", "e1") for xy in ("lon", "lat")]
SIMPLE = 1 | 4 | 8 | 64 | 1024  # the modes a simple restriction applies to: all vehicles


def dump(tiles: Path, out: Path) -> None:
    """Write out/edges.*.tsv from a tile set, with the builder image's edge dumper."""
    out.mkdir(parents=True, exist_ok=True)
    for old in out.glob("*.tsv"):
        old.unlink()
    subprocess.run(
        ["docker", "run", "--rm", "-v", f"{tiles.resolve()}:/tiles:ro", "-v", f"{out.resolve()}:/out",
         "--entrypoint", "overture-valhalla-edges", BUILDER, "/tiles/valhalla.json", "/out",
         str(cores())],
        check=True, capture_output=True,
    )  # fmt: skip


def load(con, name: str, folder: Path) -> None:
    """A table of edges, each with its ends in a fixed order and whether that turned it round."""
    con.execute(
        f"""CREATE TABLE {name} AS
            SELECT row_number() OVER () AS n, *, (lon1, lat1) < (lon0, lat0) AS flip,
                   round(least(lon0, lon1), 6) AS kx0, round(least(lat0, lat1), 6) AS ky0,
                   round(greatest(lon0, lon1), 6) AS kx1, round(greatest(lat0, lat1), 6) AS ky1
            FROM read_csv('{folder}/edges.*.tsv', delim='\t', header=true, quote='', escape='',
                          types={{'limits': 'VARCHAR', 'name': 'VARCHAR', 'state': 'VARCHAR',
                                  'country': 'VARCHAR', 'refs': 'VARCHAR', 'all_names': 'VARCHAR',
                                  {", ".join(f"'{c}': 'VARCHAR'" for c in POINTS)}}})"""
    )
    # Directed edges with a sign, turn lanes, or a signal, stop or yield at their end
    con.execute(
        f"""CREATE TABLE {name}_directed AS
            SELECT concat_ws(' ', s0_lon, s0_lat, s1_lon, s1_lat) AS first,
                   concat_ws(' ', e0_lon, e0_lat, e1_lon, e1_lat) AS last, way_id, class, use,
                   access, signal::BOOLEAN AS signal, stop::BOOLEAN AS stop,
                   yield::BOOLEAN AS yield, lane_connectivity::BOOLEAN AS lane_connectivity,
                   turn_lanes, signs
            FROM read_csv('{folder}/directed.*.tsv', delim='\t', header=true, quote='', escape='',
                          types={{'turn_lanes': 'VARCHAR', 'signs': 'VARCHAR',
                                  {", ".join(f"'{c}': 'VARCHAR'" for c in POINTS)}}})"""
    )
    # Nodes that are more than a plain intersection, by where they are, and every edge end
    con.execute(
        f"""CREATE TABLE {name}_points AS
            SELECT printf('%.6f %.6f', lon, lat) AS node, max(type) AS type,
                   bit_and(access) AS access, bool_or(signal::BOOLEAN) AS signal, max(signs) AS signs
            FROM read_csv('{folder}/nodes.*.tsv', delim='\t', header=true, quote='', escape='',
                          types={{'signs': 'VARCHAR'}})
            GROUP BY node"""
    )
    con.execute(
        f"""CREATE TABLE {name}_ends AS
            SELECT printf('%.6f %.6f', lon0, lat0) AS node FROM {name}
            UNION SELECT printf('%.6f %.6f', lon1, lat1) FROM {name}"""
    )
    # Each end stretch of each edge, both ways, and whether cars may drive it that way
    con.execute(
        f"""CREATE TABLE {name}_stretches AS
            SELECT stretch, bool_or(car) AS car FROM (
              SELECT concat_ws(' ', e0_lon, e0_lat, e1_lon, e1_lat) AS stretch, fwd & 1 > 0 AS car
              FROM {name}
              UNION ALL SELECT concat_ws(' ', e1_lon, e1_lat, e0_lon, e0_lat), rev & 1 > 0 FROM {name}
              UNION ALL SELECT concat_ws(' ', s0_lon, s0_lat, s1_lon, s1_lat), fwd & 1 > 0 FROM {name}
              UNION ALL SELECT concat_ws(' ', s1_lon, s1_lat, s0_lon, s0_lat), rev & 1 > 0 FROM {name})
            GROUP BY stretch"""
    )
    # Each turn a restriction prohibits, and for which modes, when, and how
    coords = ", ".join(f"'{e}_{xy}': 'VARCHAR'" for e in "pjkq" for xy in ("lon", "lat"))
    con.execute(
        f"""CREATE TABLE {name}_turns AS
            SELECT concat_ws(' ', p_lon, p_lat, j_lon, j_lat, k_lon, k_lat, q_lon, q_lat) AS turn,
                   any_value(concat_ws(' ', p_lon, p_lat, j_lon, j_lat)) AS before,
                   any_value(concat_ws(' ', k_lon, k_lat, q_lon, q_lat)) AS after,
                   bit_or(CASE WHEN kind = 'simple' THEN {SIMPLE} ELSE modes END) AS modes,
                   bit_or(CASE WHEN timed THEN 0 WHEN kind = 'simple' THEN {SIMPLE} ELSE modes END)
                     AS always,
                   bool_or(vias > 0) AS via_way, bool_or(p_lon = q_lon AND p_lat = q_lat) AS u_turn,
                   any_value(j_lon) AS lon, any_value(j_lat) AS lat,
                   any_value(from_way) AS from_way, any_value(to_way) AS to_way
            FROM read_csv('{folder}/restrictions.*.tsv', delim='\t', header=true,
                          types={{{coords}}})
            GROUP BY turn"""
    )


def match(con) -> None:
    """Pair edges with the same two ends. Where there are several, as with a road and a path side
    by side, pair those most alike first."""
    con.execute(
        """CREATE TABLE pairs AS
           SELECT o, m FROM (
             SELECT o, m, row_number() OVER (PARTITION BY o ORDER BY score DESC, m) AS r1,
                    row_number() OVER (PARTITION BY m ORDER BY score DESC, o) AS r2
             FROM (SELECT a.n AS o, b.n AS m,
                          (a.class = b.class)::INT + (a.use = b.use)::INT
                          + (abs(a.length - b.length) <= 2)::INT AS score
                   FROM osm a JOIN ours b USING (kx0, ky0, kx1, ky1)))
           WHERE r1 = 1 AND r2 = 1"""
    )
    both = ", ".join(f"o.{c} AS o_{c}, m.{c} AS m_{c}" for c in [*FLAGS, *SAME, "limits", "name",
                                                                  "refs", "all_names", "speed",
                                                                  "class", "use"])  # fmt: skip
    # Turn our edge round where only one of the two was, so forward means the same on both.
    con.execute(
        f"""CREATE TABLE matched AS
            SELECT o.length AS len, o.country, o.state, o.way_id AS o_way, m.way_id AS m_way,
                   o.lon0, o.lat0, o.fwd AS o_fwd, o.rev AS o_rev,
                   CASE WHEN o.flip = m.flip THEN m.fwd ELSE m.rev END AS m_fwd,
                   CASE WHEN o.flip = m.flip THEN m.rev ELSE m.fwd END AS m_rev, {both}
            FROM pairs JOIN osm o ON o.n = pairs.o JOIN ours m ON m.n = pairs.m"""
    )


def checks() -> dict[str, tuple[str, tuple[str, str, str | None] | None]]:
    """name: (SQL true where the two agree, (OSM's value, ours, how to label them) to list)"""
    found = {
        "road class": ("o_class = m_class", ("o_class", "m_class", "class")),
        "use": ("o_use = m_use", ("o_use", "m_use", "use")),
    }
    for mode, bit in MODES.items():
        for way, col in (("forward", "fwd"), ("backward", "rev")):
            o, m = f"o_{col} & {bit} > 0", f"m_{col} & {bit} > 0"
            found[f"{mode} {way}"] = (f"({o}) = ({m})", (o, m, None))
    found["speed (within 10%)"] = ("abs(o_speed - m_speed) <= 0.1 * o_speed",
                                   ("o_speed", "m_speed", None))  # fmt: skip
    found |= {c.replace("_", " "): (f"o_{c} = m_{c}", (f"o_{c}", f"m_{c}", c)) for c in SAME}
    found |= {c.replace("_", " "): (f"o_{c} = m_{c}", None) for c in FLAGS}
    found["size and other limits"] = ("coalesce(o_limits, '') = coalesce(m_limits, '')",
                                      ("o_limits", "m_limits", "limits"))  # fmt: skip
    found["name"] = ("coalesce(o_name, '') = coalesce(m_name, '')", None)
    for c, label_ in (("refs", "route numbers"), ("all_names", "all names")):
        o = f"list_sort(string_split(coalesce(o_{c}, ''), '|'))"
        m = f"list_sort(string_split(coalesce(m_{c}, ''), '|'))"
        found[label_] = (f"{o} = {m}", (f"o_{c}", f"m_{c}", None))
    return found


def label(column: str | None, value):
    if value is None:
        return "none"
    if column == "class":
        return ROAD_CLASS[value] if value < len(ROAD_CLASS) else value
    if column == "use":
        return USE.get(value, value)
    if column == "surface":
        return SURFACE[value] if value < len(SURFACE) else value
    if column == "cycle_lane":
        return CYCLE_LANE[value] if value < len(CYCLE_LANE) else value
    if column == "limits":
        parts = [p.split(":") for p in value.split(";") if p]
        return ", ".join(f"{LIMIT.get(int(t), t)} {v}" for t, v, _ in parts)
    if isinstance(value, bool):
        return "yes" if value else "no"
    return value


def compare(con) -> dict:
    roads = "o_class <= 6 OR o_use IN (0, 11)"  # roads in OSM's build: what most routes use
    total = dict(zip(("osm", "ours", "matched", "matched roads"), con.execute(
        f"""SELECT (SELECT sum(length) FROM osm) / 1000, (SELECT sum(length) FROM ours) / 1000,
                   (SELECT sum(len) FROM matched) / 1000,
                   (SELECT sum(len) FROM matched WHERE {roads}) / 1000"""
    ).fetchone()))  # fmt: skip
    found = {"km": {k: round(v) for k, v in total.items()}, "attributes": {}}
    for name, (same, values) in checks().items():
        km, road_km = con.execute(
            f"""SELECT sum(len) FILTER (NOT ({same})) / 1000,
                       sum(len) FILTER (NOT ({same}) AND ({roads})) / 1000 FROM matched"""
        ).fetchone()
        entry = {"km": round(km or 0), "% of length": round(100 * (km or 0) / total["matched"], 2),
                 "% of road length": round(100 * (road_km or 0) / total["matched roads"], 2)}  # fmt: skip
        if values and km:
            o, m, kind = values
            entry["most often (osm, ours, km)"] = [
                (label(kind, a), label(kind, b), round(k))
                for a, b, k in con.execute(
                    f"""SELECT {o}, {m}, sum(len) / 1000 AS km FROM matched WHERE NOT ({same})
                        GROUP BY ALL ORDER BY km DESC LIMIT 5"""
                ).fetchall()
            ]
        found["attributes"][name] = entry
    found["attributes"] = dict(sorted(found["attributes"].items(), key=lambda kv: -kv[1]["km"]))
    for side, table, key in (("osm", "osm", "o"), ("ours", "ours", "m")):
        found[f"only in {side}'s cuts (km)"] = [
            (ROAD_CLASS[c] if c < len(ROAD_CLASS) else c, USE.get(u, u), round(k))
            for c, u, k in con.execute(
                f"""SELECT class, use, sum(length) / 1000 AS km FROM {table}
                    WHERE n NOT IN (SELECT {key} FROM pairs) GROUP BY ALL ORDER BY km DESC LIMIT 8"""
            ).fetchall()
        ]
    return found


def turns(con, out: Path) -> dict:
    """Turns prohibited in each build, by mode, and why some are prohibited in only one."""
    found = {"by mode": {}}
    for mode, bit in MODES.items():
        if mode == "foot":
            continue
        o, m, both = con.execute(
            f"""SELECT (SELECT count(*) FROM osm_turns WHERE modes & {bit} > 0),
                       (SELECT count(*) FROM ours_turns WHERE modes & {bit} > 0),
                       (SELECT count(*) FROM osm_turns a JOIN ours_turns b USING (turn)
                        WHERE a.modes & {bit} > 0 AND b.modes & {bit} > 0)"""
        ).fetchone()
        found["by mode"][mode] = {"osm": o, "ours": m, "both": both}
    # For cars: of the turns only one build prohibits, is the turn there to make in the other?
    for side, other in (("osm", "ours"), ("ours", "osm")):
        con.execute(
            f"""CREATE OR REPLACE TABLE only_{side} AS
                SELECT t.*, b.stretch IS NOT NULL AND a.stretch IS NOT NULL AS roads,
                       coalesce(b.car AND a.car, false) AS drivable,
                       CASE WHEN t.via_way THEN 'through other roads' WHEN t.always & 1 = 0
                            THEN 'at certain times' WHEN t.u_turn THEN 'U-turn' ELSE 'at a junction'
                       END AS how
                FROM {side}_turns t
                LEFT JOIN {other}_stretches b ON b.stretch = t.before
                LEFT JOIN {other}_stretches a ON a.stretch = t.after
                WHERE t.modes & 1 > 0
                  AND t.turn NOT IN (SELECT turn FROM {other}_turns WHERE modes & 1 > 0)"""
        )
        found[f"only {side} (car)"] = {
            how: {
                "open in the other": open_,
                "closed to cars in the other": closed,
                "a road differs": missing,
            }
            for how, open_, closed, missing in con.execute(
                f"""SELECT how, count(*) FILTER (drivable),
                           count(*) FILTER (roads AND NOT drivable), count(*) FILTER (NOT roads)
                    FROM only_{side} GROUP BY how ORDER BY count(*) DESC"""
            ).fetchall()
        }
        con.execute(
            f"""COPY (SELECT how, lon, lat, from_way, to_way FROM only_{side} WHERE drivable
                      ORDER BY how, lat, lon) TO '{out / f"turns-only-{side}.tsv"}'
                (DELIMITER '\t', HEADER)"""
        )
    found["both (car), at different times"] = con.execute(
        """SELECT count(*) FROM osm_turns a JOIN ours_turns b USING (turn)
           WHERE a.modes & 1 > 0 AND b.modes & 1 > 0 AND (a.always & 1) != (b.always & 1)"""
    ).fetchone()[0]
    return found


def signs(con, out: Path) -> dict:
    """Signs by type, and signals, stops, yields and turn lanes, on directed edges both builds have."""
    for name in ("osm", "ours"):
        con.execute(
            f"""CREATE OR REPLACE TABLE {name}_signs AS
                SELECT first, type, list_sort(list_distinct(list(text))) AS texts,
                       any_value(way_id) AS way_id, min(class) AS class
                FROM (SELECT first, way_id, class, regexp_extract(s, '^(\\d+):', 1)::INT AS type,
                             lower(trim(regexp_extract(s, '^\\d+:\\d:(.*)$', 1))) AS text
                      FROM (SELECT first, way_id, class, unnest(string_split(signs, '|')) AS s
                            FROM {name}_directed WHERE signs <> ''))
                GROUP BY first, type"""
        )
    # Only where the other build has the same stretch of road, in either direction
    con.execute(
        """CREATE OR REPLACE TABLE sign_pairs AS
           SELECT type, first, o.texts AS osm, m.texts AS ours, o.way_id AS osm_way,
                  m.way_id AS our_way, coalesce(o.class, m.class) AS class
           FROM (SELECT * FROM osm_signs WHERE first IN (SELECT stretch FROM ours_stretches)) o
           FULL JOIN (SELECT * FROM ours_signs WHERE first IN (SELECT stretch FROM osm_stretches)) m
           USING (first, type)"""
    )
    found = {"by type": {}}
    for t, osm, ours, both, same, some in con.execute(
        """SELECT type, count(osm), count(ours), count(*) FILTER (osm IS NOT NULL AND ours IS NOT NULL),
                  count(*) FILTER (osm = ours), count(*) FILTER (list_has_any(osm, ours))
           FROM sign_pairs GROUP BY type ORDER BY type"""
    ).fetchall():
        found["by type"][SIGN[t] if t < len(SIGN) else str(t)] = {
            "osm": osm, "ours": ours, "both": both, "same text": same, "some text the same": some,
        }  # fmt: skip
    con.execute(
        f"""COPY (SELECT type, first, osm_way, our_way, class, array_to_string(osm, ' | ') AS osm,
                         array_to_string(ours, ' | ') AS ours
                  FROM sign_pairs WHERE osm IS DISTINCT FROM ours ORDER BY type, class, first)
            TO '{out / "signs-differ.tsv"}' (DELIMITER '\t', HEADER)"""
    )
    # Signals, stops and yields at the end of a directed edge, and turn lanes on it
    found["at the end of a road"] = {}
    for kind, last in (("signal", True), ("stop", True), ("yield", True),
                       ("lane_connectivity", False), ("turn_lanes <> ''", False)):  # fmt: skip
        key = "last" if last else "first"
        o, m, both = con.execute(
            f"""WITH o AS (SELECT DISTINCT {key} AS k FROM osm_directed WHERE {kind}
                           AND {key} IN (SELECT stretch FROM ours_stretches)),
                     m AS (SELECT DISTINCT {key} AS k FROM ours_directed WHERE {kind}
                           AND {key} IN (SELECT stretch FROM osm_stretches))
                SELECT (SELECT count(*) FROM o), (SELECT count(*) FROM m),
                       (SELECT count(*) FROM o JOIN m USING (k))"""
        ).fetchone()
        found["at the end of a road"][kind.split(" ")[0]] = {"osm": o, "ours": m, "both": both}
    return found


def points(con) -> dict:
    """Gates, bollards, toll booths and the like, and signals, at nodes both builds have."""
    found = {"by type": {}}
    for t, osm, ours, both, access in con.execute(
        """WITH o AS (SELECT * FROM osm_points WHERE node IN (SELECT node FROM ours_ends)),
                m AS (SELECT * FROM ours_points WHERE node IN (SELECT node FROM osm_ends))
           SELECT type, count(o.node), count(m.node), count(*) FILTER (o.node IS NOT NULL
                  AND m.node IS NOT NULL), count(*) FILTER (o.access = m.access)
           FROM o FULL JOIN m USING (node, type) WHERE type <> 0 GROUP BY type ORDER BY type"""
    ).fetchall():
        found["by type"][NODE.get(t, str(t))] = {
            "osm": osm, "ours": ours, "both": both, "same access": access,
        }  # fmt: skip
    found["signal at the node"] = dict(zip(("osm", "ours", "both"), con.execute(
        """WITH o AS (SELECT node FROM osm_points WHERE signal AND node IN (SELECT node FROM ours_ends)),
                m AS (SELECT node FROM ours_points WHERE signal AND node IN (SELECT node FROM osm_ends))
           SELECT (SELECT count(*) FROM o), (SELECT count(*) FROM m),
                  (SELECT count(*) FROM o JOIN m USING (node))"""
    ).fetchone()))  # fmt: skip
    return found


def reach(n: int, src, dst, root: int):
    """Which of the n nodes can be reached from root along the arcs src -> dst."""
    d = dst[np.argsort(src, kind="stable")]
    start = np.concatenate(([0], np.cumsum(np.bincount(src, minlength=n))))
    seen = np.zeros(n, bool)
    seen[root] = True
    frontier = np.array([root])
    while frontier.size:
        first, count = start[frontier], start[frontier + 1] - start[frontier]
        total = int(count.sum())
        if not total:
            break
        offset = first - np.concatenate(([0], np.cumsum(count)[:-1]))
        at = np.repeat(offset, count) + np.arange(total)
        nxt = d[at]
        nxt = np.unique(nxt[~seen[nxt]])
        seen[nxt] = True
        frontier = nxt
    return seen


def labels(n: int, a, b):
    """A label for each of the n nodes, the same for nodes joined by the pairs (a, b)."""
    label = np.arange(n)
    while True:
        low = np.minimum(label[a], label[b])
        new = label.copy()
        np.minimum.at(new, label[a], low)
        np.minimum.at(new, label[b], low)
        while not np.array_equal(new, new[new]):
            new = new[new]
        if np.array_equal(new, label):
            return label
        label = new


def drivable(con, name: str, ferries: bool = True) -> None:
    """{name}_main: for each edge cars may use, whether it is in the main network, the part cars
    can reach from a motorway in it and get back from; and if not, which cut off part it is in."""
    no_ferry = "" if ferries else f" AND use <> {FERRY}"
    con.execute(
        f"""CREATE OR REPLACE TABLE {name}_vertex AS
            SELECT row_number() OVER () - 1 AS id, lon, lat FROM (
              SELECT lon0 AS lon, lat0 AS lat FROM {name} WHERE (fwd | rev) & 1 > 0
              UNION SELECT lon1, lat1 FROM {name} WHERE (fwd | rev) & 1 > 0)"""
    )
    e = con.execute(
        f"""SELECT e.n, a.id AS a, b.id AS b, e.fwd & 1 > 0 AS cf, e.rev & 1 > 0 AS cr, e.class,
                   e.length, e.use
            FROM {name} e JOIN {name}_vertex a ON a.lon = e.lon0 AND a.lat = e.lat0
            JOIN {name}_vertex b ON b.lon = e.lon1 AND b.lat = e.lat1
            WHERE (e.fwd | e.rev) & 1 > 0{no_ferry} ORDER BY e.n"""
    ).fetchnumpy()
    n = con.execute(f"SELECT count(*) FROM {name}_vertex").fetchall()[0][0]
    a, b = e["a"].astype(np.int64), e["b"].astype(np.int64)
    cf, cr = e["cf"].astype(bool), e["cr"].astype(bool)
    src, dst = np.concatenate((a[cf], b[cr])), np.concatenate((b[cf], a[cr]))
    # Start from the major roads, longest first, and keep the largest network found. In a city
    # extract the longest motorway may be a one-way stub that runs out of the area, so go on until
    # a network holds most of the nodes, or 50 starts have been tried.
    main, tried = np.zeros(n, bool), np.zeros(n, bool)
    for i in np.lexsort((-e["length"], e["class"]))[:50]:
        root = int(a[i])
        if tried[root]:
            continue
        found = reach(n, src, dst, root) & reach(n, dst, src, root)
        tried |= found
        if found.sum() > main.sum():
            main = found
        if main.sum() > n / 2:
            break
    edge_main = main[a] & main[b]
    cut = ~edge_main
    ja, jb = np.where(main[a], b, a)[cut], np.where(main[b], a, b)[cut]
    part = np.full(len(a), -1)
    part[cut] = labels(n, ja, jb)[ja]
    con.register("main_df", {"n": e["n"], "main": edge_main, "part": part,
                             "a_main": main[a], "b_main": main[b]})  # fmt: skip
    con.execute(f"CREATE OR REPLACE TABLE {name}_main AS SELECT * FROM main_df")
    con.unregister("main_df")


def connectivity(con, out: Path) -> dict:
    """Roads cars cannot reach from the main network, or get back from, in each build, and what the
    other build has there."""
    for name in ("osm", "ours"):
        drivable(con, name)
        # The ends of each edge cut off from the main network, by the 10 cm key
        con.execute(
            f"""CREATE OR REPLACE TABLE {name}_cut AS
                SELECT e.n, e.length, e.class, e.use, e.state, e.name, e.way_id, m.part,
                       (e.lon0 + e.lon1) / 2 AS lon, (e.lat0 + e.lat1) / 2 AS lat,
                       CASE WHEN NOT m.a_main THEN printf('%.6f %.6f', e.lon0, e.lat0) END AS a,
                       CASE WHEN NOT m.b_main THEN printf('%.6f %.6f', e.lon1, e.lat1) END AS b
                FROM {name} e JOIN {name}_main m USING (n) WHERE NOT m.main"""
        )
        con.execute(
            f"""CREATE OR REPLACE TABLE {name}_main_nodes AS
                SELECT printf('%.6f %.6f', lon0, lat0) AS node FROM {name} JOIN {name}_main m USING (n)
                WHERE m.a_main
                UNION SELECT printf('%.6f %.6f', lon1, lat1) FROM {name} JOIN {name}_main m USING (n)
                WHERE m.b_main"""
        )
    # Which of OSM's main network it reaches only by ferry
    con.execute("CREATE OR REPLACE TABLE osm_main_ferry AS FROM osm_main")
    drivable(con, "osm", ferries=False)
    con.execute(
        """CREATE OR REPLACE TABLE osm_dry_nodes AS
           SELECT printf('%.6f %.6f', lon0, lat0) AS node FROM osm JOIN osm_main m USING (n)
           WHERE m.a_main
           UNION SELECT printf('%.6f %.6f', lon1, lat1) FROM osm JOIN osm_main m USING (n)
           WHERE m.b_main"""
    )
    con.execute("CREATE OR REPLACE TABLE osm_main AS FROM osm_main_ferry")
    found = {}
    for name, other in (("osm", "ours"), ("ours", "osm")):
        found[name] = dict(zip(("km drivable", "km cut off"), (round(v or 0) for v in con.execute(
            f"""SELECT sum(length) FILTER ((fwd | rev) & 1 > 0) / 1000,
                       (SELECT sum(length) FROM {name}_cut) / 1000 FROM {name}"""
        ).fetchone())))  # fmt: skip
        # Each cut off part, and whether the other build connects the same places
        ferry = ", true AS dry"
        if other == "osm":
            ferry = (", bool_or(coalesce(c.a IN (SELECT node FROM osm_dry_nodes), false) "
                     "OR coalesce(c.b IN (SELECT node FROM osm_dry_nodes), false)) AS dry")  # fmt: skip
        con.execute(
            f"""CREATE OR REPLACE TABLE {name}_parts AS
                SELECT part, sum(length) / 1000 AS km, count(*) AS edges, min(class) AS best_class,
                       mode(state) AS state, sum(lon * length) / sum(length) AS lon,
                       sum(lat * length) / sum(length) AS lat,
                       (list(DISTINCT name ORDER BY name) FILTER (WHERE name <> ''))[:3] AS names,
                       bool_or(coalesce(c.a IN (SELECT node FROM {other}_main_nodes), false)
                               OR coalesce(c.b IN (SELECT node FROM {other}_main_nodes), false))
                         AS connected{ferry}
                FROM {name}_cut c GROUP BY part"""
        )
        rows = con.execute(
            f"""SELECT CASE WHEN NOT connected THEN 'cut off in both'
                            WHEN NOT dry THEN 'joined by a car ferry in {other}'
                            ELSE 'joined by road in {other}' END AS how,
                       count(*), round(sum(km), 1)
                FROM {name}_parts GROUP BY how ORDER BY how"""
        ).fetchall()
        found[name]["parts cut off"] = {how: {"parts": k, "km": km} for how, k, km in rows}
        con.execute(
            f"""COPY (SELECT round(km, 2) AS km, edges, best_class, state, round(lat, 5) AS lat,
                             round(lon, 5) AS lon, array_to_string(names, '; ') AS names,
                             CASE WHEN NOT dry THEN 'ferry' ELSE 'road' END AS joined_by
                      FROM {name}_parts WHERE connected ORDER BY km DESC)
                TO '{out / f"cut-off-{name}.tsv"}' (DELIMITER '\t', HEADER)"""
        )
    # Where ours cuts off what OSM joins by road: what ours has on OSM's roads at the cut off ends
    whats = ["construction, closed", "closed to cars", "no edge with the same ends",
             "one-way the other way", "the same"]  # fmt: skip
    found["ours: what is on OSM's joining roads"] = {
        whats[w]: {"parts": k, "km": round(km, 1)}
        for w, k, km in con.execute(
            """WITH ends AS (SELECT DISTINCT part, node FROM (
                               SELECT c.part, unnest([c.a, c.b]) AS node
                               FROM ours_parts p JOIN ours_cut c USING (part)
                               WHERE p.connected AND p.dry) WHERE node IS NOT NULL),
                    osm_end AS (SELECT n, printf('%.6f %.6f', lon0, lat0) AS node FROM osm
                                UNION ALL SELECT n, printf('%.6f %.6f', lon1, lat1) FROM osm),
                    links AS (SELECT DISTINCT e.part, o.* FROM ends e JOIN osm_end k USING (node)
                              JOIN osm o ON o.n = k.n JOIN osm_main om ON om.n = o.n
                              WHERE om.main),
                    what AS (SELECT l.part, CASE
                               WHEN m.n IS NULL THEN 2 WHEN m.use = 43 THEN 0
                               WHEN (m.fwd | m.rev) & 1 = 0 THEN 1
                               WHEN (l.fwd & 1, l.rev & 1) != CASE WHEN l.flip = m.flip
                                    THEN (m.fwd & 1, m.rev & 1) ELSE (m.rev & 1, m.fwd & 1) END THEN 3
                               ELSE 4 END AS what
                             FROM links l LEFT JOIN ours m USING (kx0, ky0, kx1, ky1)),
                    best AS (SELECT part, min(what) AS what FROM what GROUP BY part)
                SELECT what, count(*), sum(p.km) FROM best JOIN ours_parts p USING (part)
                GROUP BY what ORDER BY what"""
        ).fetchall()
    }
    return found


def markdown(found: dict) -> str:
    km = found["km"]
    lines = [
        "# Overture's tiles against OSM's, edge by edge",
        "",
        (
            f"OSM's build has {km['osm']:,} km of edges and ours {km['ours']:,} km. Of OSM's, "
            f"{km['matched']:,} km ({100 * km['matched'] / km['osm']:.0f}%) have an edge with the same "
            f"two ends in ours, {km['matched roads']:,} km of them roads, and are compared here."
        ),
        "",
        "| Attribute | Differs (km) | % of length | % of roads | Most often (OSM → ours, km) |",
        "|---|---|---|---|---|",
    ]
    for name, e in found["attributes"].items():
        top = "; ".join(f"{a} → {b} ({k:,})" for a, b, k in e.get("most often (osm, ours, km)", []))
        lines.append(f"| {name} | {e['km']:,} | {e['% of length']} | {e['% of road length']} "
                     f"| {top} |")  # fmt: skip
    for side, whose in (("osm", "OSM's"), ("ours", "our")):
        rows = found[f"only in {side}'s cuts (km)"]
        lines += ["", f"Not compared, cut differently in {whose} build: "
                  + ", ".join(f"{u} ({c}) {k:,} km" for c, u, k in rows) + "."]  # fmt: skip
    t = found["turns"]
    lines += ["", "## Turn restrictions", "",
              "Turns that restrictions prohibit, by mode: in OSM's build, in ours, and in both.", "",
              "| Mode | OSM | Ours | Both |", "|---|---|---|---|"]  # fmt: skip
    lines += [f"| {mode} | {v['osm']:,} | {v['ours']:,} | {v['both']:,} |"
              for mode, v in t["by mode"].items()]  # fmt: skip
    for side, whose, other in (("osm", "OSM's build", "ours"), ("ours", "ours", "OSM's")):
        lines += ["", (f"Turns prohibited for cars only in {whose}, and whether cars can make "
                       f"them in {other} (listed in turns-only-{side}.tsv):"), "",
                  (f"| Restriction | Open to cars in {other} | Closed to cars there anyway "
                   "| A road differs |"), "|---|---|---|---|"]  # fmt: skip
        lines += [f"| {how} | {v['open in the other']:,} | {v['closed to cars in the other']:,} "
                  f"| {v['a road differs']:,} |" for how, v in t[f"only {side} (car)"].items()]  # fmt: skip
    lines += ["", ("Prohibited for cars in both, but at all times in one and at certain times "
                   f"in the other: {t['both (car), at different times']:,}.")]  # fmt: skip
    g = found["signs"]
    lines += ["", "## Signs", "",
              ("Directed edges with a sign of each type, where both builds have the same first "
               "stretch of road (differences in signs-differ.tsv). Text is compared ignoring case."),
              "", "| Type | OSM | Ours | Both | Same text | Some text the same |",
              "|---|---|---|---|---|---|"]  # fmt: skip
    lines += [f"| {t_} | {v['osm']:,} | {v['ours']:,} | {v['both']:,} | {v['same text']:,} "
              f"| {v['some text the same']:,} |" for t_, v in g["by type"].items()]  # fmt: skip
    lines += ["", ("Directed edges with a signal, stop or yield at their end, or turn lanes or lane "
                   "connectivity on them, where both builds have the same stretch of road:"), "",
              "| | OSM | Ours | Both |", "|---|---|---|---|"]  # fmt: skip
    lines += [f"| {k.replace('_', ' ')} | {v['osm']:,} | {v['ours']:,} | {v['both']:,} |"
              for k, v in g["at the end of a road"].items()]  # fmt: skip
    p = found["points"]
    lines += ["", "## Nodes", "", "Nodes of each type that both builds have a node at:", "",
              "| Type | OSM | Ours | Both | Same access |", "|---|---|---|---|---|"]  # fmt: skip
    lines += [f"| {t_} | {v['osm']:,} | {v['ours']:,} | {v['both']:,} | {v['same access']:,} |"
              for t_, v in p["by type"].items()]  # fmt: skip
    v = p["signal at the node"]
    lines += ["", f"Nodes with a signal: OSM {v['osm']:,}, ours {v['ours']:,}, both {v['both']:,}."]
    c = found["connectivity"]
    lines += ["", "## Connectivity", "",
              ("Roads cars cannot reach from the main network, or cannot get back from, and what "
               "the other build has there (listed in cut-off-osm.tsv and cut-off-ours.tsv)."), "",
              ("| Build | Drivable (km) | Cut off (km) | Cut off in both | Joined by road in the "
               "other | Joined by a car ferry in the other |"), "|---|---|---|---|---|---|"]  # fmt: skip
    for name, other in (("osm", "ours"), ("ours", "osm")):
        parts = c[name]["parts cut off"]

        def cell(how, parts=parts):
            v = parts.get(how, {"parts": 0, "km": 0})
            return f"{v['km']:,} km in {v['parts']:,} parts"

        lines.append(f"| {name} | {c[name]['km drivable']:,} | {c[name]['km cut off']:,} "
                     f"| {cell('cut off in both')} | {cell(f'joined by road in {other}')} "
                     f"| {cell(f'joined by a car ferry in {other}')} |")  # fmt: skip
    lines += ["", "Where ours cuts off what OSM's build joins by road, what ours has on OSM's road "
              "at the cut: " + "; ".join(f"{w} ({v['parts']:,} parts, {v['km']:,} km)"
                                          for w, v in c["ours: what is on OSM's joining roads"].items())
              + "."]  # fmt: skip
    return "\n".join(lines) + "\n"


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("osm", type=Path, help="tiles from Valhalla's own build from OSM")
    parser.add_argument("overture", type=Path, help="tiles from Overture data")
    parser.add_argument("--out", type=Path, default=HERE.parent / "build" / "check" / "edges")
    parser.add_argument("--memory", default="12GB", help="for DuckDB")
    parser.add_argument("--dumped", action="store_true", help="reuse the edge dumps in --out")
    args = parser.parse_args()
    start = time.monotonic()
    for name, tiles in (("osm", args.osm), ("ours", args.overture)):
        if not args.dumped:
            dump(tiles, args.out / name)
    db = args.out / "edges.duckdb"
    db.unlink(missing_ok=True)
    con = duckdb.connect(db)
    con.execute(f"SET memory_limit = '{args.memory}'; SET preserve_insertion_order = false")
    load(con, "osm", args.out / "osm")
    load(con, "ours", args.out / "ours")
    match(con)
    found = compare(con)
    found["turns"] = turns(con, args.out)
    found["signs"] = signs(con, args.out)
    found["points"] = points(con)
    found["connectivity"] = connectivity(con, args.out)
    (args.out / "edges.json").write_text(json.dumps(found, indent=1))
    (args.out / "edges.md").write_text(markdown(found))
    print(f"{args.out / 'edges.md'} in {time.monotonic() - start:.0f} s; the edges are in {db}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
