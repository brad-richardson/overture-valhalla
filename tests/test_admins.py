import json

import duckdb
import pytest
from conftest import road
from test_build import ENDS, LINE

from overture_valhalla import admins, validation
from overture_valhalla.loader import build, resume


def areas(rows):
    return f'''[[source]]
name = "areas"
type = "division_area"
query = """SELECT * FROM (VALUES {rows}) t(division_id, subtype, country, geometry)"""
'''


def report(path):
    return json.loads((path / "manifest.json").read_text())["coverage"]["admins"]


@pytest.mark.parametrize(
    "area",
    [
        "('a', 'country', 'AA', ST_MakeEnvelope(1, 1, 2, 2))",
        "('a', 'region', 'AA', ST_MakeEnvelope(-1, -1, 1, 1))",
    ],
)
def test_no_usable_country_preserves_configured_side(project, area):
    cfg, out = project(options=areas(area), mine=[road("x", LINE, ENDS)])
    assert build(cfg, out)["countries and states"] == 0
    assert not (out / "admins.parquet").exists()
    assert report(out)["counts"]["without_country"] == 2


def test_single_adjacent_country_is_not_spatial_coverage(project):
    # A single polygon in a tile can be assigned even to nodes outside it.
    cfg, out = project(
        options=areas("('a', 'country', 'AA', ST_MakeEnvelope(0.01, -1, 0.02, 1))"),
        mine=[road("x", LINE, ENDS)],
    )
    assert build(cfg, out)["countries and states"] == 1
    assert report(out)["counts"]["without_country"] == 2


def test_conflicting_border_and_uncovered_end_survive_resume(project, tmp_path):
    # The start is exactly on the shared border. The end lies beyond both countries.
    options = areas("""('a', 'country', 'AA', ST_MakeEnvelope(-1, -1, 0, 1)),
                       ('b', 'country', 'BB', ST_MakeEnvelope(0, -1, 0.001, 1))""")
    options += '''[[source]]
name = "sides"
type = "division"
query = """SELECT 'b' AS id, {'driving_side':'left'} AS norms"""
'''
    cfg, out = project(
        options=options,
        mine=[road("x", LINE, ENDS), road("rail", LINE, [], subtype="rail", cls="subway")],
    )
    checkpoint = tmp_path / "save"
    build(cfg, out, save=checkpoint)
    result = report(out)
    assert result["counts"] == {
        "segments_available": 1,
        "segments_sampled": 1,
        "endpoints_checked": 2,
        "without_country": 1,
        "multiple_countries": 1,
        "conflicting_driving_side": 1,
    }
    assert result["examples"]["without_country"] == [
        {"segment_id": "x", "end": "end", "lon": 0.002, "lat": 0.0}
    ]
    assert result["examples"]["conflicting_driving_side"][0]["end"] == "start"
    resume(checkpoint, tmp_path / "again")
    assert report(tmp_path / "again") == result


def test_endpoint_sample_is_bounded_and_order_independent(tmp_path):
    with duckdb.connect() as con:
        con.execute("INSTALL spatial; LOAD spatial")
        for order in ("ASC", "DESC"):
            con.execute(f"""CREATE OR REPLACE TABLE segments AS
                SELECT i::VARCHAR AS id, 'water' AS subtype,
                       ST_GeomFromText('LINESTRING (0 0, 1 1)') AS geometry
                FROM range(5000) t(i) ORDER BY i {order}""")
            result = admins.coverage(con, tmp_path)
            assert result["counts"]["segments_available"] == 5000
            assert result["counts"]["segments_sampled"] == 4096
            assert result["counts"]["without_country"] == 8192
            assert len(result["examples"]["without_country"]) == 3
            if order == "ASC":
                first = result
            else:
                assert result == first


def test_admin_comparison_distinguishes_absent_from_zero():
    absent = {"coverage": {}}
    measured = {"coverage": {"admins": {"counts": {"without_country": 0}}}}
    assert validation._admin_coverage((absent, absent)) == []
    assert "| without_country | — | 0 |" in validation._admin_coverage((absent, measured))
    assert "| without_country | 0 | 0 |" in validation._admin_coverage((measured, measured))
