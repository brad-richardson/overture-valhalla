"""The typed appender and the compatibility path must agree across batch boundaries."""

import duckdb
import pytest

from overture_valhalla import records


@pytest.mark.parametrize("fallback", [False, True])
def test_batches_preserve_ids_nulls_and_column_types(tmp_path, monkeypatch, fallback):
    monkeypatch.setattr(records, "GROUP", 2)
    rows = [
        (2**31 + 1, 0, 2**62 + 23, 0.1234567, -4.0, 1),
        (2**31 + 1, 1, 2**62 + 24, 0.1234568, -3.0, 0),
        (2**31 + 2, 0, 18, 0.1234569, -2.0, 1),
    ]

    class Legacy:
        def __init__(self, con):
            self.execute, self.close = con.execute, con.close

    with records.Records(tmp_path, 0, ("waynodes", "pieces", "skipped")) as writer:
        if fallback:
            writer.con = Legacy(writer.con)
        for row in rows:
            writer.emit("waynodes", *row)
        writer.emit("pieces", "street\tß", rows[0][0], None, "east", 0.0, 1.0, True, False)
    with duckdb.connect() as con:
        for name in ("waynodes", "pieces", "skipped"):
            con.execute(f"CREATE TABLE {name} ({records.SCHEMAS[name]})")
            path = str(tmp_path / f"{name}.0000.parquet")
            assert (
                con.execute("DESCRIBE FROM read_parquet(?)", [path]).fetchall()
                == con.execute(f"DESCRIBE {name}").fetchall()
            )
        assert (
            con.execute(
                "FROM read_parquet(?) ORDER BY way_id, shape_index",
                [str(tmp_path / "waynodes.0000.parquet")],
            ).fetchall()
            == rows
        )
        assert con.execute(
            "FROM read_parquet(?)", [str(tmp_path / "pieces.0000.parquet")]
        ).fetchall() == [("street\tß", rows[0][0], None, "east", 0.0, 1.0, True, False)]
