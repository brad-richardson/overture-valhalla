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
first one after, so they are compared even where the two builds cut roads in different places.
"""

import argparse
import json
import subprocess
import time
from pathlib import Path

import duckdb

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
         "dismount", "use_sidepath", "lit", "sign"]  # fmt: skip
SAME = ["lanes", "cycle_lane", "surface", "density", "speed_limit", "truck_speed"]
POINTS = [f"{end}_{xy}" for end in ("s0", "s1", "e0", "e1") for xy in ("lon", "lat")]
SIMPLE = 1 | 4 | 8 | 64 | 1024  # the modes a simple restriction applies to: all vehicles


def dump(tiles: Path, out: Path) -> None:
    """Write out/edges.*.tsv from a tile set, with the builder image's edge dumper."""
    out.mkdir(parents=True, exist_ok=True)
    for old in out.glob("edges.*.tsv"):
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
                                  'country': 'VARCHAR', {", ".join(f"'{c}': 'VARCHAR'" for c in POINTS)}}})"""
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
                                                                  "speed", "class", "use"])  # fmt: skip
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
    return "\n".join(lines) + "\n"


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("osm", type=Path, help="tiles from Valhalla's own build from OSM")
    parser.add_argument("overture", type=Path, help="tiles from Overture data")
    parser.add_argument("--out", type=Path, default=HERE.parent / "build" / "check" / "edges")
    parser.add_argument("--memory", default="12GB", help="for DuckDB")
    args = parser.parse_args()
    start = time.monotonic()
    for name, tiles in (("osm", args.osm), ("ours", args.overture)):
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
    (args.out / "edges.json").write_text(json.dumps(found, indent=1))
    (args.out / "edges.md").write_text(markdown(found))
    print(f"{args.out / 'edges.md'} in {time.monotonic() - start:.0f} s; the edges are in {db}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
