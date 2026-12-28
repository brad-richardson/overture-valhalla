"""Download public Overture data for a country or a box, and write the config to build it.

    uv run python examples/fetch.py LU                                   # data/lu/ and data/lu.toml
    uv run python examples/fetch.py boston -71.32 42.20 -70.90 42.48     # west south east north
    uv run python examples/fetch.py LU --release 2026-12-16.0

Takes the newest release unless told otherwise. Gets roads, ferries, signals and borders. A country
comes with a strip of land around it, so that routes can cross the border. Existing layers
are verified before reuse. Move the folder aside to fetch a newer release.
"""

import argparse
import re
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import duckdb

from overture_valhalla.extract import download, select
from overture_valhalla.releases import BUCKET, NotOnline, pick
from overture_valhalla.sql import literal, quote

DATA = Path(__file__).parent.parent / "data"
WRONG = {"UK": "GB", "EL": "GR"}


def boxes(con: duckdb.DuckDBPyConnection) -> tuple[float, list[tuple[float, ...]]]:
    """Cover the country with a grid. Fills the table `cell` and returns the cell size and the box
    around each group of cells, so that the US doesn't mean everything between Hawaii and Maine."""
    size = con.execute("SELECT sum(ST_Area(ST_Envelope(g))) FROM part").fetchone()[0]
    step = 0.1 if size < 100 else 0.25
    # Cells the country touches, and their neighbors.
    con.execute(f"""CREATE TABLE cell AS WITH c AS (
            SELECT g, unnest(range(floor(ST_XMin(g) / {step})::INT, floor(ST_XMax(g) / {step})::INT + 1))
                AS x, floor(ST_YMin(g) / {step})::INT AS lo, floor(ST_YMax(g) / {step})::INT AS hi
            FROM part),
        d AS (SELECT g, x, unnest(range(lo, hi + 1)) AS y FROM c),
        hit AS (SELECT DISTINCT x, y FROM d WHERE ST_Intersects(g, ST_MakeEnvelope(
            x * {step}, y * {step}, (x + 1) * {step}, (y + 1) * {step})))
        SELECT DISTINCT x + dx AS x, y + dy AS y FROM hit,
            unnest([-1, 0, 1]) a(dx), unnest([-1, 0, 1]) b(dy)""")
    left = set(con.execute("SELECT x, y FROM cell").fetchall())
    groups = []
    while left:
        todo = [left.pop()]
        group = []
        while todo:
            x, y = todo.pop()
            group.append((x, y))
            near = {(x + i, y + j) for i in (-1, 0, 1) for j in (-1, 0, 1)} & left
            left -= near
            todo += near
        xs, ys = [x for x, _ in group], [y for _, y in group]
        groups.append((min(xs), min(ys), max(xs) + 1, max(ys) + 1))

    # Each box means another read of the release, so join the closest until few are left.
    def joined(a, b):
        return min(a[0], b[0]), min(a[1], b[1]), max(a[2], b[2]), max(a[3], b[3])

    def area(b):
        return (b[2] - b[0]) * (b[3] - b[1])

    groups = sorted(set(groups), key=area)
    while len(groups) > 6:
        a = groups.pop(0)
        b = min(groups, key=lambda b: area(joined(a, b)) - area(b))
        groups.remove(b)
        groups = sorted([*groups, joined(a, b)], key=area)
    # Boxes can overlap, so each cell is read with the first one it is in.
    first = " ".join(
        f"WHEN x >= {w} AND x < {e} AND y >= {s} AND y < {n} THEN {i}"
        for i, (w, s, e, n) in enumerate(groups)
    )
    con.execute(f"ALTER TABLE cell ADD COLUMN box INT; UPDATE cell SET box = CASE {first} END")
    return step, [tuple(v * step for v in g) for g in groups]


def main() -> None:
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    parser.add_argument("name", help="a country's two-letter code, or any name for a box")
    parser.add_argument("box", type=float, nargs="*", help="west south east north, in degrees")
    parser.add_argument("--release", help="default: the newest")
    args = parser.parse_args()
    name, country = args.name.lower(), args.name.upper()
    if not re.fullmatch(r"[a-z0-9_-]+", name):
        parser.error("use only letters, digits, - and _ in the name")
    if args.box:
        if len(args.box) != 4 or args.box[0] >= args.box[2] or args.box[1] >= args.box[3]:
            parser.error("a box is west south east north, such as -71.32 42.20 -70.90 42.48")
    elif country in WRONG:
        parser.error(f"{country} is not a country code: use {WRONG[country]}")
    elif len(country) != 2:
        parser.error(f"{args.name} is not a two-letter country code. For a box, add its four sides")

    folder, config = DATA / name, DATA / f"{name}.toml"
    note = folder / "release.txt"
    have = note.read_text() if note.exists() else None
    if have and args.release and args.release != have:
        parser.error(f"{folder} has release {have}. Delete it to fetch {args.release}")
    area = {"box": args.box} if args.box else {"country": country}
    missing = select(folder, have, **area) if have else None
    if have and config.exists() and not missing:
        print(f"{folder} already has Overture {have}. Delete it to fetch it again")
        return
    try:
        release = pick(have or args.release)
    except NotOnline as exc:
        parser.error(str(exc) + (f" Delete {folder} and start again" if have else ""))
    root = f"{BUCKET}/{release}"
    con = duckdb.connect()
    con.execute("INSTALL spatial; LOAD spatial; INSTALL httpfs; LOAD httpfs")
    con.execute("SET s3_region = 'us-west-2'; SET parquet_metadata_cache = true")

    print(f"Overture {release}, {name if args.box else country}", flush=True)
    if args.box:
        step, found = None, [tuple(args.box)]
    else:
        con.execute(f"""CREATE TABLE part AS
            SELECT ST_Simplify(unnest(ST_Dump(geometry)).geom, 0.005) AS g
            FROM read_parquet('{root}/theme=divisions/type=division_area/*')
            WHERE country = '{country}' AND subtype IN ('country', 'dependency')
              AND class = 'land'""")
        con.execute("DELETE FROM part WHERE ST_IsEmpty(g)")
        if not con.execute("SELECT count(*) FROM part").fetchone()[0]:
            parser.error(f"Overture has no country with the code {country}")
        step, found = boxes(con)
    if missing is None:
        missing = select(folder, release, **area)
        note.write_text(release)

    def save(name: str, query: str) -> None:
        path = folder / f"{name}.parquet"
        if name in missing:
            download(con.cursor(), folder, name, query)
        rows = (
            con.cursor()
            .execute("SELECT count(*) FROM read_parquet(?)", [literal(path)])
            .fetchone()[0]
        )
        print(f"{name:<16}{rows:>12,}  {path.stat().st_size / 1e6:>8,.1f} MB", flush=True)

    def inside(files: str, columns: str, wanted: str) -> str:
        """The rows in the area. For a country: those whose middle is in one of its cells."""
        # A box takes every road that touches it.
        if not step:
            w, s, e, n = found[0]
            return f"""SELECT {columns} FROM read_parquet('{root}/{files}/*') WHERE {wanted}
                AND bbox.xmin <= {e} AND bbox.xmax >= {w} AND bbox.ymin <= {n} AND bbox.ymax >= {s}"""
        x, y = (f"floor((bbox.{a}min + bbox.{a}max) / 2 / {step})::INT" for a in "xy")
        parts = (
            f"""SELECT {columns} FROM read_parquet('{root}/{files}/*') WHERE {wanted}
                AND bbox.xmin <= {e} AND bbox.xmax >= {w} AND bbox.ymin <= {n} AND bbox.ymax >= {s}
                AND ({x}, {y}) IN (SELECT (x, y) FROM cell WHERE box = {i})"""
            for i, (w, s, e, n) in enumerate(found)
        )
        return " UNION ALL ".join(parts)

    pool = ThreadPoolExecutor()
    waiting = [
        pool.submit(save, "segments", inside("theme=transportation/type=segment", "*",
                                             "subtype IN ('road', 'water')")),
        pool.submit(save, "points", inside("theme=base/type=infrastructure",
                                           "id, class, names, source_tags, geometry",
                                           "subtype IN ('transportation', 'barrier')")),
    ]  # fmt: skip
    # Borders of every country and state that touches the area, whole.
    around = " OR ".join(f"(bbox.xmin <= {e} AND bbox.xmax >= {w} AND bbox.ymin <= {n} AND bbox.ymax >= {s})"
                         for w, s, e, n in found)  # fmt: skip
    save(
        "division_areas",
        f"""SELECT * FROM read_parquet('{root}/theme=divisions/type=division_area/*')
        WHERE subtype IN ('country', 'dependency', 'region') AND ({around})""",
    )
    areas = quote(literal(folder / "division_areas.parquet"))
    save(
        "divisions",
        f"""SELECT id, subtype, country, region, norms
        FROM read_parquet('{root}/theme=divisions/type=division/*')
        WHERE id IN (SELECT division_id FROM read_parquet({areas}, hive_partitioning=false))""",
    )
    for done in waiting:
        done.result()

    where = f"country = '{country}'"
    if args.box:  # the country in the middle of it
        w, s, e, n = args.box
        where = f"""id IN (SELECT division_id FROM read_parquet({areas}, hive_partitioning=false)
            WHERE ST_Contains(geometry, ST_Point({(w + e) / 2}, {(s + n) / 2})))"""
    side = con.execute(f"""SELECT any_value(norms.driving_side)
        FROM read_parquet({quote(literal(folder / "divisions.parquet"))}, hive_partitioning=false)
        WHERE {where} AND subtype IN ('country', 'dependency')""").fetchone()[0]
    if not side:
        print("Overture doesn't say which side traffic keeps to. The config says right: check it.")
    if not config.exists():
        lines = [f"# {args.name}, Overture {release}. Written by examples/fetch.py.",
                 f'driving_side = "{side or "right"}"',
                 '# infer_roundabouts = true  # Opt in to detecting roundabouts from geometry.']  # fmt: skip
        for file, kind in (("segments", "segment"), ("points", "infrastructure"),
                           ("division_areas", "division_area"), ("divisions", "division")):  # fmt: skip
            label = "overture" if kind == "segment" else f"overture-{file.replace('_', '-')}"
            lines += ["", "[[source]]", f'name = "{label}"', f'type = "{kind}"',
                      f'path = "{name}/{file}.parquet"']  # fmt: skip
        config.write_text("\n".join(lines) + "\n")
    print(f"Next: uv run overture-valhalla build data/{config.name}")


if __name__ == "__main__":
    main()
