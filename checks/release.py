"""Make the same trips on two Overture releases, and report the ones that changed.

    uv run python checks/release.py                              # the two newest releases
    uv run python checks/release.py 2026-10-21.0 2026-11-18.0

Needs Docker and the internet. Data and tiles go to build/check, the report to build/check/report.md.
Fails if more than 2% of a city's trips by one mode broke, or more than 5% got slower.
"""

import argparse
import json
import subprocess
import sys
import tomllib
import urllib.request
from pathlib import Path

import duckdb

from overture_valhalla.compare import BUILDER, VERSION, Change, alarms, compare, read_trips, report
from overture_valhalla.loader import build

HERE = Path(__file__).parent
WORK = HERE.parent / "build" / "check"
BUCKET = "s3://overturemaps-us-west-2/release"
CATALOG = "https://stac.overturemaps.org/catalog.json"


def image() -> None:
    """Build the tile builder, as `docker compose up` does."""
    subprocess.run(
        ["docker", "build", "-q", "-t", BUILDER, "--build-arg", f"VALHALLA_VERSION={VERSION}",
         HERE.parent / "docker"], check=True, stdout=subprocess.DEVNULL,
    )  # fmt: skip


def regions() -> dict[str, dict]:
    return tomllib.loads((HERE / "regions.toml").read_text())


def newest() -> list[str]:
    """The releases that are online, oldest first. Overture keeps about two."""
    with urllib.request.urlopen(CATALOG, timeout=30) as reply:
        links = json.load(reply)["links"]
    return sorted(x["href"].split("/")[-2] for x in links if x["rel"] == "child")


def fetch(release: str, city: str) -> Path:
    """Download a city's roads, points and the countries and states around them, once."""
    folder = WORK / release / city
    folder.mkdir(parents=True, exist_ok=True)
    west, south, east, north = regions()[city]["bbox"]
    inside = (
        f"bbox.xmin <= {east} AND bbox.xmax >= {west} "
        f"AND bbox.ymin <= {north} AND bbox.ymax >= {south}"
    )
    con = duckdb.connect()
    con.execute("INSTALL spatial; LOAD spatial; INSTALL httpfs; LOAD httpfs")
    con.execute("SET s3_region = 'us-west-2'")
    for name, columns, files, wanted in (
        ("segments", "*", "theme=transportation/type=segment", "subtype IN ('road', 'water')"),
        ("points", "id, class, names, source_tags, geometry", "theme=base/type=infrastructure",
         "subtype IN ('transportation', 'barrier')"),
        ("division_areas", "*", "theme=divisions/type=division_area",
         "subtype IN ('country', 'dependency', 'region')"),
        # Divisions are points, so find them by the areas above.
        ("divisions", "id, subtype, country, region, norms", "theme=divisions/type=division",
         f"id IN (SELECT division_id FROM '{folder / 'division_areas.parquet'}') AND true"),
    ):  # fmt: skip
        path = folder / f"{name}.parquet"
        if not path.exists():
            part = path.with_suffix(".part")
            con.execute(
                f"""COPY (SELECT {columns} FROM read_parquet('{BUCKET}/{release}/{files}/*')
                    WHERE {wanted} AND {"true" if name == "divisions" else inside})
                    TO '{part}' (FORMAT parquet)"""
            )
            part.rename(path)
    return folder


def built(release: str, city: str) -> Path:
    folder = fetch(release, city)
    config = folder / "build.toml"
    config.write_text(
        f"""driving_side = "{regions()[city]["driving_side"]}"
[[source]]
name = "overture"
path = "segments.parquet"
[[source]]
name = "overture-points"
type = "infrastructure"
path = "points.parquet"
[[source]]
name = "overture-division-areas"
type = "division_area"
path = "division_areas.parquet"
[[source]]
name = "overture-divisions"
type = "division"
path = "divisions.parquet"
"""
    )
    build(config, folder / "out")
    return folder / "out"


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    parser.add_argument(
        "releases", nargs="*", metavar="RELEASE", help="the old one and the new one"
    )
    parser.add_argument("--city", action="append", help="only this city. Can be repeated.")
    args = parser.parse_args()
    if len(args.releases) not in (0, 2):
        parser.error("give two releases, or none for the two newest")
    releases = args.releases or newest()[-2:]
    if len(releases) < 2:
        parser.error(f"only {releases} is online")
    old, new = releases
    image()
    results: dict[str, list[Change]] = {}
    checked = [c for c, r in regions().items() if r.get("release_check", True)]
    for city in args.city or checked:
        print(f"{city}: {old} and {new}", file=sys.stderr, flush=True)
        results[city] = compare(
            built(old, city), built(new, city), read_trips(HERE / "trips" / f"{city}.csv")
        )
    text = report(old, new, results)
    (WORK / "report.md").write_text(text)
    print(text)
    for alarm in (found := alarms(results)):
        print(f"needs a look: {alarm}", file=sys.stderr)
    return 1 if found else 0


if __name__ == "__main__":
    sys.exit(main())
