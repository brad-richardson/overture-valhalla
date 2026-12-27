"""Route around a four-road block before and after a motor vehicle closure."""

import json
import tempfile
from pathlib import Path

import duckdb

from .loader import build
from .lookup import _decode, route
from .runtime import VERSION, build_image, serve
from .sql import literal

# Start and finish on the south and north roads, closer to the west end of each.
START, END = (10.002, 1.0), (10.002, 1.01)
BASE = """driving_side = "right"

[[source]]
name = "block"
path = "roads.parquet"
"""
CLOSURE = """
[[source]]
name = "closure"
type = "overlay"
path = "closure.parquet"
"""


def _inputs(work: Path) -> dict:
    """Write two ordinary build configs and their inputs. Draw the roads from the same rows."""
    (work / "before.toml").write_text(BASE)
    (work / "after.toml").write_text(BASE + CLOSURE)
    with duckdb.connect() as con:
        con.execute("INSTALL spatial; LOAD spatial")
        con.execute("""
            CREATE TABLE roads AS
            WITH corners(node, x, y) AS (VALUES
                ('a', 10.00, 1.00), ('b', 10.01, 1.00),
                ('d', 10.00, 1.01), ('c', 10.01, 1.01)),
            sides(id, first_node, last_node) AS (VALUES
                ('south', 'a', 'b'), ('east', 'b', 'c'),
                ('north', 'd', 'c'), ('west', 'a', 'd'))
            SELECT id, 'residential' AS class,
                   [{'connector_id': a.node, 'at': 0.0}, {'connector_id': b.node, 'at': 1.0}]
                       AS connectors,
                   ST_MakeLine(ST_Point(a.x, a.y), ST_Point(b.x, b.y)) AS geometry
            FROM sides JOIN corners a ON first_node = a.node JOIN corners b ON last_node = b.node
        """)
        con.execute("COPY roads TO ? (FORMAT parquet)", [str(work / "roads.parquet")])
        con.execute(
            """COPY (SELECT 'west' AS id,
                      [{'access_type': 'denied', 'when': {'mode': ['motor_vehicle']}}]
                          AS access_restrictions)
               TO ? (FORMAT parquet)""",
            [str(work / "closure.parquet")],
        )
        rows = con.execute(
            "SELECT id, class, ST_AsGeoJSON(geometry) FROM roads ORDER BY id"
        ).fetchall()
    features = [
        {"type": "Feature", "properties": {"id": side, "class": kind}, "geometry": json.loads(line)}
        for side, kind, line in rows
    ]
    return {"type": "FeatureCollection", "features": features}


def generate(work: Path) -> dict:
    """Build both networks and keep the route data after the temporary services exit."""
    roads = _inputs(work)
    with duckdb.connect() as con:
        change = con.execute(
            "SELECT id, access_restrictions FROM read_parquet(?, hive_partitioning=false)",
            [literal(work / "closure.parquet")],
        ).fetchone()
    routes = {}
    for stage in ("before", "after"):
        print(f"Building and routing {stage} the closure...", flush=True)
        out = work / stage
        build(work / f"{stage}.toml", out)
        routes[stage] = {}
        with serve(out) as call:
            for mode in ("auto", "pedestrian"):
                result = route(call, out / "way_map.parquet", [START, END], mode)
                trip = result["trip"]
                routes[stage][mode] = {
                    "line": _decode(trip["legs"][0]["shape"]),
                    "seconds": trip["summary"]["time"],
                    "km": trip["summary"]["length"],
                    "segments": [s["id"] for s in result["segments"]],
                }
    return {
        "version": VERSION,
        "roads": roads,
        "start": START,
        "end": END,
        "routes": routes,
        "overlay": {"id": change[0], "access_restrictions": change[1]},
    }


def render(data: dict) -> str:
    template = Path(__file__).with_name("demo.html").read_text(encoding="utf-8")
    return template.replace("__TRIPS__", json.dumps(data).replace("<", "\\u003c"))


def run(out: Path):
    if out.exists():
        raise FileExistsError(f"{out} already exists. Choose a new directory with --out.")
    print(f"Preparing the Valhalla {VERSION} tile builder...", flush=True)
    build_image()
    out.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=out.parent) as tmp:
        folder = Path(tmp) / "example"
        folder.mkdir()
        data = generate(folder)
        (folder / "index.html").write_text(render(data), encoding="utf-8")
        folder.rename(out)
    print(f"Open {(out / 'index.html').resolve().as_uri()} in your browser.")
