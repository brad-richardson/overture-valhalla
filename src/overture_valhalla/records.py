"""Typed, per-part lookup and diagnostic rows. Keep source strings out of the TSV adapter."""

from pathlib import Path

import duckdb

SCHEMAS = {
    "way_map": "way_id BIGINT, segment_id VARCHAR, source VARCHAR, from_frac DOUBLE, to_frac DOUBLE",
    "skipped": "segment_id VARCHAR, source VARCHAR, reason VARCHAR",
}
GROUP = 16_384


class Records:
    """Insert bounded batches into a private DuckDB, then write one file per table and part."""

    def __init__(self, folder: Path, part: int, names):
        self.folder, self.part = folder, part
        self.buffers = {name: [] for name in names}
        self.con = duckdb.connect(config={"threads": 1})
        for name in self.buffers:
            self.con.execute(f"CREATE TABLE {name} ({SCHEMAS[name]})")

    def add(self, name, row):
        self.buffers[name].append(row)
        if len(self.buffers[name]) >= GROUP:
            self.flush(name)

    def flush(self, name):
        rows = self.buffers[name]
        if rows:
            columns = list(zip(*rows, strict=True))
            params = ", ".join("unnest(?)" for _ in columns)
            self.con.execute(f"INSERT INTO {name} SELECT {params}", columns)
            rows.clear()

    def close(self, success):
        try:
            if success:
                for name in self.buffers:
                    self.flush(name)
                    self.con.execute(
                        f"COPY {name} TO ? (FORMAT parquet, COMPRESSION zstd, ROW_GROUP_SIZE {GROUP})",
                        [str(self.folder / f"{name}.{self.part:04}.parquet")],
                    )
        finally:
            self.con.close()
