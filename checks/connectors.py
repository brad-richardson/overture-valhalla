"""Check the comparison on unchanged data and again after disconnecting road segments."""

import argparse
import sys
from pathlib import Path

import duckdb
from release import HERE, WORK, build_extract, fetch, regions

from overture_valhalla.compare import alarms, compare, read_trips
from overture_valhalla.extract import select
from overture_valhalla.releases import pick
from overture_valhalla.runtime import build_image
from overture_valhalla.sql import literal, quote
from overture_valhalla.validation import metadata, save


def disconnect(source: Path, target: Path) -> int:
    """Isolate about one percent of references. Select by segment and position, not row order."""
    with duckdb.connect() as con:
        con.execute("INSTALL spatial; LOAD spatial")
        con.execute(
            f"""
            COPY (
                SELECT * REPLACE (
                    list_transform(connectors, lambda c, i:
                        IF(md5_number_lower(id || '/' || i) % 100 = 0,
                           struct_update(c, connector_id := 'isolated/' || id || '/' || i), c)
                    ) AS connectors)
                FROM read_parquet(?, hive_partitioning=false)
            ) TO {quote(target)} (FORMAT parquet)
        """,
            [literal(source)],
        )
        return con.execute(
            """
            SELECT count(*) FROM (SELECT unnest(connectors) AS c FROM read_parquet(?, hive_partitioning=false))
            WHERE starts_with(c.connector_id, 'isolated/')
        """,
            [literal(target)],
        ).fetchone()[0]


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--city", choices=regions(), default="boston")
    source = parser.add_mutually_exclusive_group()
    source.add_argument("--release", help="default is the latest Overture release")
    source.add_argument(
        "--extract", type=Path, help="reuse a cached city folder from checks/release.py"
    )
    parser.add_argument("--out", type=Path, default=WORK / "connectors")
    args = parser.parse_args()
    if args.out.exists():
        parser.error("choose a new directory with --out")
    city = args.city
    if args.extract:
        folder = args.extract
        select(folder, None, box=regions()[city]["bbox"])
    else:
        folder = fetch(args.release or pick(), city)
    trips = read_trips(HERE / "trips" / f"{city}.csv")
    build_image()
    original, altered = args.out / "control", args.out / "disconnected"
    for path in (original, altered):
        path.mkdir(parents=True)
        for name in ("points", "divisions", "division_areas"):
            (path / f"{name}.parquet").symlink_to((folder / f"{name}.parquet").resolve(strict=True))
    segments = (folder / "segments.parquet").resolve(strict=True)
    (original / "segments.parquet").symlink_to(segments)
    baseline = build_extract(original, city)
    info = metadata(baseline)
    control = compare(baseline, baseline, trips)
    save(original, {city: control}, {city: (info, info)}, title="# Control with identical inputs")
    if not any(c.old for c in control):
        print("No control trips routed. Check --extract and --city.", file=sys.stderr)
        return 1
    if any(c.old != c.new for c in control):
        print(f"Control differed. Check {original}/report.json.", file=sys.stderr)
        return 1
    print(f"Control matched on {len(trips)} trips.", flush=True)
    count = disconnect(segments, altered / "segments.parquet")
    print(f"Isolated {count:,} connector references.", flush=True)
    candidate = build_extract(altered, city)
    results = {city: compare(baseline, candidate, trips)}
    print(save(altered, results, {city: (info, metadata(candidate))}, title="# Disconnected roads"))
    if not alarms(results):
        print("The changed network did not cross a review threshold.", file=sys.stderr)
        return 1
    print(f"Detected the change. See both reports in {args.out}.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
