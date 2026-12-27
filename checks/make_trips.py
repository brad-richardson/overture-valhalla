"""Choose the trips the release check makes. Run once: the trips must stay the same to be comparable.

    uv run python checks/make_trips.py 2026-12-16.0               # every city
    uv run python checks/make_trips.py 2026-12-16.0 massachusetts

Each trip starts and ends on roads its mode can use, picked at random, and was possible on the
release it was chosen from.
"""

import csv
import math
import random
import sys
from pathlib import Path

import duckdb
from release import HERE, built, regions

from overture_valhalla.compare import BIT, Trip, travel
from overture_valhalla.runtime import build_image, serve
from overture_valhalla.sql import literal

# mode: trips per city, shortest and longest straight line in km. regions.toml can say otherwise.
WANTED = {
    "auto": (200, 2, 15),
    "truck": (60, 3, 15),
    "bicycle": (70, 1, 8),
    "pedestrian": (70, 0.5, 3),
}


def km(a, b):
    x = math.radians(b[0] - a[0]) * math.cos(math.radians((a[1] + b[1]) / 2))
    return 6371 * math.hypot(x, math.radians(b[1] - a[1]))


def candidates(out: Path, mode: str, country: str | None) -> list[tuple[float, float]]:
    """The middle of every way this mode can use in both directions or one, in one country if given."""
    places = duckdb.execute(
        f"""WITH w AS (SELECT * FROM read_csv(?, delim='\t', quote='', escape='',
                       all_varchar=true, header=true, hive_partitioning=false)),
            n AS (SELECT *, sum((shape_index = '0')::INT) OVER (ORDER BY line) AS i FROM (
                    SELECT *, row_number() OVER () AS line FROM read_csv(?,
                    delim='\t', quote='', escape='', all_varchar=true, header=true, hive_partitioning=false)))
            SELECT round(avg(lon::DOUBLE), 6), round(avg(lat::DOUBLE), 6) FROM n
            JOIN (SELECT *, row_number() OVER () AS i FROM w) USING (i)
            WHERE (modes_forward::INT | modes_backward::INT) & {BIT[mode]} > 0 AND ferry = '0'
              AND road_class::INT > 0 GROUP BY i ORDER BY i""",
        [f"{literal(out)}/ways.*.tsv", f"{literal(out)}/waynodes.*.tsv"],
    ).fetchall()
    if not country:
        return places
    con = duckdb.connect()
    con.execute("INSTALL spatial; LOAD spatial")
    con.execute("CREATE TABLE p AS SELECT unnest(?::DOUBLE[]) AS x, unnest(?::DOUBLE[]) AS y, "
                "unnest(range(?)) AS i", [*map(list, zip(*places)), len(places)])  # fmt: skip
    return con.execute(
        """SELECT x, y FROM p WHERE EXISTS (
                SELECT 1 FROM read_parquet(?, hive_partitioning=false) a WHERE a.country = ?
                AND subtype = 'country' AND class = 'land' AND ST_Contains(geometry, ST_Point(x, y)))
            ORDER BY i""",
        [literal(out.parent / "division_areas.parquet"), country],
    ).fetchall()


def main(release: str, cities: list[str]) -> None:
    build_image()
    for city in cities or regions():
        wanted = {m: tuple(v) for m, v in regions()[city].get("trips", WANTED).items()}
        out = built(release, city)
        rng = random.Random(city)
        trips: list[Trip] = []
        for mode, (n, low, high) in wanted.items():
            places = candidates(out, mode, regions()[city].get("country"))
            picked = 0
            while picked < n * 1.5:  # some will not be possible
                a, b = rng.choice(places), rng.choice(places)
                if low <= km(a, b) <= high:
                    trips.append(Trip(f"{city}-{mode}-{picked}", mode, a, b))
                    picked += 1
        with serve(out) as call:
            made = travel(call, out / "way_map.parquet", trips)
        kept = []
        for mode, (n, *_) in wanted.items():
            possible = [t for t in trips if t.mode == mode and made[t.id]]
            print(city, mode, f"{len(possible)} of {sum(t.mode == mode for t in trips)} possible")
            kept += [t._replace(id=f"{city}-{mode}-{i + 1}") for i, t in enumerate(possible[:n])]
        path = HERE / "trips" / f"{city}.csv"
        path.parent.mkdir(exist_ok=True)
        with open(path, "w", newline="", encoding="utf-8") as f:
            w = csv.writer(f, lineterminator="\n")
            w.writerow(("id", "mode", "from_lon", "from_lat", "to_lon", "to_lat"))
            w.writerows((t.id, t.mode, *t.start, *t.end) for t in kept)


if __name__ == "__main__":
    main(sys.argv[1], sys.argv[2:])
