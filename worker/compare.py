"""Run small conversion fixtures through both workers and compare every intermediate table."""

import sys
from pathlib import Path
from tempfile import TemporaryDirectory

import duckdb
import pytest

from overture_valhalla import loader, records
from overture_valhalla.rust import Rust
from overture_valhalla.sql import literal

convert = loader._flatten_part
rust_worker = Rust.installed()


def both(part, parts, work, out, options, *, rust=None):
    assert rust is None
    batch = convert(part, parts, work, out, options)
    with TemporaryDirectory() as tmp, duckdb.connect(config={"threads": 1}) as con:
        native = Path(tmp)
        assert batch == convert(part, parts, work, native, options, rust=rust_worker)
        for table in records.LOCAL + records.REPORTS + records.LINKS + ("rules",):
            file = f"{table}.{part:04}.parquet"
            query = "FROM read_parquet(?, hive_partitioning=false)"
            # Capture rows before reusing the connection. Also check physical row
            # order because the resolver and inline way lookup rely on it.
            left = con.execute(query, [literal(out / file)])
            expected = left.description, left.fetchall()
            right = con.execute(query, [literal(native / file)])
            assert expected == (right.description, right.fetchall()), file
    return batch


if __name__ == "__main__":
    loader._flatten_part = both
    # Keep the patched function in this interpreter for multipart cases.
    loader._run = lambda job, pending: [job(part) for part in pending]
    sys.exit(pytest.main(["-m", "not docker", *sys.argv[1:]]))
