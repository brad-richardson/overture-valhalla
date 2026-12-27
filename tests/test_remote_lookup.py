"""Exercise the real DuckDB HTTP reader against a local byte-range origin."""

import json
from pathlib import Path

import duckdb
import pytest

from overture_valhalla import cli, compare, lookup

ROUTE = {"trip": {"legs": [{"shape": "???o}@"}], "summary": {"time": 30, "length": 0.1}}}


@pytest.fixture
def remote(tmp_path, monkeypatch):
    monkeypatch.syspath_prepend(str(Path(__file__).parents[1] / "checks"))
    import benchmark_lookup

    path = tmp_path / "way_map.parquet"
    with duckdb.connect(config={"threads": 1}) as con:
        con.execute(
            """COPY (SELECT i way_id, md5(i::VARCHAR) segment_id, 'road' AS source,
                            0::DOUBLE from_frac, 1::DOUBLE to_frac FROM range(262144) t(i))
               TO ? (FORMAT PARQUET, COMPRESSION zstd, ROW_GROUP_SIZE 16384,
                     KV_METADATA {ov_build_id: '123'})""",
            [str(path)],
        )
    with benchmark_lookup.serve(path) as (url, requests):
        yield path, url + "?version=private", requests


def service(ids, build_id=123):
    def call(action, body):
        if action == "route":
            return ROUTE
        assert action == "trace_attributes"
        return {"osm_changeset": build_id, "edges": [{"way_id": w} for w in ids]}

    return call


def test_route_url_uses_ranges_and_preserves_order(remote, monkeypatch, capsys):
    path, url, requests = remote
    call = service([2, 1, 2])
    monkeypatch.setattr(cli, "http", lambda _: call)
    monkeypatch.setattr("sys.argv", ["x", "route", "0", "0", "1", "1", "--json", "--way-map", url])
    assert cli.main() == 0
    segments = json.loads(capsys.readouterr().out)["segments"]
    assert segments == lookup.segments(call, path, ROUTE)
    assert len(segments) == 3 and segments[0] == segments[2]
    assert 0 < sum(b - a for a, b in requests) < path.stat().st_size


def test_comparison_reads_dense_and_sparse_batches(remote):
    path, url, requests = remote
    trips = [compare.Trip(i, "auto", (0, 0), (1, 1)) for i in ("a", "b")]
    # Both exceed the bulk threshold. Only the second touches every group.
    sparse = [*range(2500), *range(259644, 262144)]
    dense = range(0, 262144, 32)
    sizes = []
    for ids in (sparse, dense):
        requests.clear()
        found = compare.travel(service(ids), url, trips)
        assert found == compare.travel(service(ids), path, trips)
        assert len(found["a"].segments) == len(ids)
        sizes.append(sum(b - a for a, b in requests))
    assert 0 < sizes[0] < sizes[1]


def test_remote_failures_do_not_echo_query_strings(remote):
    _, url, _ = remote
    with pytest.raises(lookup.ValhallaError, match="does not match") as mismatch:
        lookup.segments(service([1], build_id=456), url, ROUTE)
    with pytest.raises(lookup.ValhallaError, match="not in") as missing:
        lookup.segments(service([999999]), url, ROUTE)
    with pytest.raises(lookup.ValhallaError, match="remote way map") as unreadable:
        lookup.map_id(url.replace("way_map", "missing"))
    for error in (mismatch, missing, unreadable):
        assert "private" not in str(error.value)


def test_export_matches_inline_for_routes_and_comparisons(project, tmp_path, monkeypatch):
    from conftest import road
    from test_build import limit

    from overture_valhalla import loader

    monkeypatch.syspath_prepend(str(Path(__file__).parents[1] / "checks"))
    import benchmark_lookup

    monkeypatch.setattr(loader, "PART", 1)
    config, _ = project(
        streets=[
            road(
                "east",
                [(0, 0), (0.002, 0)],
                [("a", 0.0), ("b", 1.0)],
                speed_limits=[limit(30, between=[0, 0.5])],
            ),
            road("west", [(0.002, 0), (0.003, 0)], [("b", 0.0), ("c", 1.0)]),
        ]
    )
    out = tmp_path / "a[1]" / "source=wrong"
    loader.build(config, out)
    path = out / "way_map.parquet"
    manifest = out / "manifest.json"
    last = loader.MAX_WAY_ID // 2 + 1
    call = service([last, 2, 1, last], lookup.map_id(path))
    trips = [compare.Trip("one", "auto", (0, 0), (1, 1))]
    with benchmark_lookup.serve(path) as (url, _):
        for source in (out, str(manifest), url):
            assert lookup.segments(call, source, ROUTE) == lookup.segments(call, path, ROUTE)
            assert compare.travel(call, source, trips) == compare.travel(call, path, trips)
    # A short route only needs the corresponding way shard. Never substitute the sorted export
    # for an explicitly selected but damaged build.
    (out / "ways.0001.parquet").write_bytes(b"damaged")
    assert lookup.segments(service([1], lookup.map_id(path)), out, ROUTE)[0]["id"] == "east"
    with pytest.raises(lookup.ValhallaError, match="does not match"):
        lookup.segments(call, manifest, ROUTE)
