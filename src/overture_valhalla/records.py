"""Typed conversion tables shared by workers, analysis tools and the native adapter."""

import json
from pathlib import Path

import duckdb

from .sql import literal

FORMAT = 4
ROUTING_RULES = 1
MAX_WAY_ID = 2**32
LINKS = ("pieces", "branches")
LOCAL = ("ways", "waynodes", "points", "access", "speeds")
GLOBAL = ("restrictions", "signs")
REPORTS = ("skipped", "inferences")
MAPPING = "way_id, segment_id, source, from_frac, to_frac"
SCHEMAS = {
    "labels": "way_id BIGINT, field VARCHAR, label VARCHAR, ordinal BIGINT",
    "pieces": """segment_id VARCHAR, way_id BIGINT, start_connector VARCHAR, end_connector VARCHAR,
        from_frac DOUBLE, to_frac DOUBLE, car_forward BOOLEAN, car_backward BOOLEAN""",
    "branches": """node_id BIGINT, way_id BIGINT, leaves BOOLEAN, bearing DOUBLE, link BOOLEAN,
         exit_left VARCHAR, exit_right VARCHAR, segment_id VARCHAR, source VARCHAR""",
    "ways": """way_id BIGINT, name VARCHAR, name_left VARCHAR, name_right VARCHAR,
        official_name VARCHAR, alt_name VARCHAR, ref VARCHAR, road_class INTEGER, "use" INTEGER,
        link INTEGER, modes_forward INTEGER, modes_backward INTEGER, destination INTEGER,
        destination_truck INTEGER, truck_route INTEGER, speed INTEGER, speed_forward INTEGER,
        speed_backward INTEGER, speed_limit INTEGER, truck_forward INTEGER, truck_backward INTEGER,
        surface INTEGER, tunnel INTEGER, bridge INTEGER, indoor INTEGER, layer INTEGER,
        cycle_lane INTEGER, ferry INTEGER, roundabout INTEGER, drive_on_right INTEGER,
        segment_id VARCHAR, source VARCHAR, from_frac DOUBLE, to_frac DOUBLE""",
    "waynodes": """way_id BIGINT, shape_index INTEGER, node_id BIGINT, lon DOUBLE, lat DOUBLE,
        intersection INTEGER""",
    "points": """node_id BIGINT, control INTEGER, forward INTEGER, backward INTEGER, minor INTEGER,
        type INTEGER, access INTEGER, tagged_access INTEGER, private INTEGER,
        exit_number VARCHAR, exit_name VARCHAR""",
    "access": """way_id BIGINT, type INTEGER, value BIGINT, modes INTEGER, direction INTEGER,
        except_destination INTEGER, during VARCHAR, rule_index INTEGER""",
    "speeds": "way_id BIGINT, kmh INTEGER, during VARCHAR, rule_index INTEGER",
    "restrictions": """from_way BIGINT, via_node BIGINT, vias VARCHAR, to_way BIGINT, modes INTEGER,
        during VARCHAR""",
    "signs": """way_id BIGINT, number VARCHAR, ref VARCHAR, ref_to VARCHAR, street VARCHAR,
        forward VARCHAR, backward VARCHAR""",
    "way_map": "way_id BIGINT, segment_id VARCHAR, source VARCHAR, from_frac DOUBLE, to_frac DOUBLE",
    "skipped": "segment_id VARCHAR, source VARCHAR, reason VARCHAR",
    "inferences": "segment_id VARCHAR, source VARCHAR, reason VARCHAR",
}
GROUP = 16_384


def compatible(data: dict) -> bool:
    """Read older completed transforms, including format 2 with its separate map."""
    return data.get("format") == 2 or (
        data.get("format") in (3, FORMAT) and data.get("routing_rules") == ROUTING_RULES
    )


def files(folder: Path, name: str) -> list[str]:
    """Read exactly the named table parts, including an empty inventory for a rail-only area."""
    plan = json.loads((folder / "manifest.json").read_text())
    paths = sorted(folder.glob(f"{name}.*.parquet"))
    expected = {f for f in plan["files"] if f.startswith(name + ".")}
    if not compatible(plan) or {p.name for p in paths} != expected:
        raise OSError(f"Incompatible or incomplete {name} table in {folder}. Run build again.")
    return [literal(path) for path in paths]


def ways_view(con, folder: Path) -> None:
    """Expose the same attributed ways to the explorer and comparison on both formats."""
    paths = files(folder, "ways")
    if not paths:
        con.execute(f"CREATE TABLE ways ({SCHEMAS['ways']})")
        return
    ways = con.read_parquet(paths, hive_partitioning=False)
    if "segment_id" not in ways.columns:  # Format 2 kept attribution in a separate file.
        mapping = con.read_parquet(literal(folder / "way_map.parquet"), hive_partitioning=False)
        ways = ways.join(mapping, "way_id")
    ways.create_view("ways")


class Records:
    """Insert bounded batches into a private DuckDB, then write one file per table and part."""

    def __init__(self, folder: Path, part: int, names, *, db=None, scratch=()):
        self.folder, self.part = folder, part
        self.names = names
        self.buffers = {name: [] for name in (*names, *scratch)}
        self.con = db.cursor() if db is not None else duckdb.connect(config={"threads": 1})
        if db is not None:
            # The coordinator also runs user setup SQL. Isolate these tables from
            # its sources and temporary views, including on the reading cursor.
            self.con.execute("CREATE SCHEMA ov_resolution; SET schema = 'ov_resolution'")
        for name in self.buffers:
            self.con.execute(f"CREATE TABLE {name} ({SCHEMAS[name]})")

    def __enter__(self):
        return self

    def emit(self, name, *row):
        self.buffers[name].append(row)
        if len(self.buffers[name]) >= GROUP:
            self.flush(name)

    def flush(self, name):
        rows = self.buffers[name]
        if rows:
            if hasattr(self.con, "appender"):
                # Bind rows directly, avoiding a second copy as per-column Python tuples.
                writer = self.con.appender(name)
                writer.append_rows(rows)
                writer.flush()
            else:  # DuckDB 1.x
                columns = list(zip(*rows, strict=True))
                params = ", ".join("unnest(?)" for _ in columns)
                self.con.execute(f"INSERT INTO {name} SELECT {params}", columns)
            rows.clear()

    def __exit__(self, error, *_):
        try:
            if error is None:
                for name in self.names:
                    self.flush(name)
                    self.con.execute(
                        f"COPY {name} TO ? (FORMAT parquet, COMPRESSION zstd, ROW_GROUP_SIZE {GROUP})",
                        [str(self.folder / f"{name}.{self.part:04}.parquet")],
                    )
        finally:
            self.con.close()
