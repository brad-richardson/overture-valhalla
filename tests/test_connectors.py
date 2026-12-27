from pathlib import Path

import duckdb


def test_connector_sample_changes_individual_references_in_any_row_order(monkeypatch, tmp_path):
    monkeypatch.syspath_prepend(str(Path(__file__).parents[1] / "checks"))
    from connectors import disconnect

    results = []
    with duckdb.connect() as con:
        for order in ("ASC", "DESC"):
            original = tmp_path / f"verified[{order}].parquet"
            target = tmp_path / f"{order}-cut.parquet"
            con.execute(
                f"""
                COPY (SELECT i::VARCHAR id,
                      [{{'connector_id':'a', 'at':0.0}},{{'connector_id':'b','at':1.0}}] connectors
                      FROM range(1000) t(i) ORDER BY i {order})
                TO ? (FORMAT parquet)
            """,
                [str(original)],
            )
            n = disconnect(original, target)
            assert 0 < n < 100
            rows = con.execute(
                """
                SELECT id,c.connector_id,c."at" FROM
                (SELECT id, unnest(connectors) c FROM read_parquet(?)) ORDER BY id,c."at"
            """,
                [str(target)],
            ).fetchall()
            assert len(rows) == 2000
            assert len({key for _, key, _ in rows}) == n + 2
            assert all(
                key.startswith("isolated/") or key == ("b" if at else "a") for _, key, at in rows
            )
            results.append(rows)
    assert results[0] == results[1]
