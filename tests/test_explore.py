import sys
from pathlib import Path

import duckdb
import pytest
from conftest import deny, road, when

from overture_valhalla import cli, demo, explore
from overture_valhalla.compare import Build
from overture_valhalla.loader import build
from overture_valhalla.lookup import NoRoute, ValhallaError

POINTS = [[0, 0], [0.001, 0]]
TRIP = {"trip": {"legs": [{"shape": "???o}@"}], "summary": {"length": 0.11, "time": 14}}}


def test_segments_retain_piece_geometry_and_rules(project):
    east = road(
        "east",
        [*POINTS, (0.002, 0)],
        [("a", 0.0), ("b", 1.0)],
        speed_limits=[{"max_speed": {"value": 50, "unit": "km/h"}, "between": [0, 0.5]}],
        access_restrictions=[
            deny(between=[0.5, 1], heading="backward"),
            deny(during="Mo-Fr07:00-09:00"),
            {
                "access_type": "allowed",
                "when": when(
                    mode=["hgv"],
                    using=["at_destination"],
                    vehicle=[
                        {
                            "dimension": "weight",
                            "comparison": "greater_than",
                            "value": 2.5,
                            "unit": "t",
                        }
                    ],
                ),
            },
        ],
    )
    config, out = project(
        base=[east, road("west", [(-0.001, 0), (0, 0)], [("c", 0.0), ("a", 1.0)])]
    )
    build(config, out)
    with duckdb.connect() as con:
        n = explore.Network(con, out, None)
        assert n.bounds == (-0.001, 0.0, 0.002, 0.0)
        assert len(n.roads(n.bounds)["roads"]) == 3
        first, second = n.inspect("east", "truck")
        assert first["source"] == "base"
        assert first["line"] == POINTS and first["between"] == [0, 0.5]
        assert "Road speed forward 50 km/h" in first["notes"]
        assert "Closed during Mo-Fr07:00-09:00" in first["notes"]
        assert "Weight limit 2.5 (local ton units) except to reach a destination" in first["notes"]
        assert "Default road speed 35 km/h" in second["notes"]
        assert "Forward only" in second["notes"]
        assert "Both directions" in n.inspect("east", "pedestrian")[1]["notes"]
        assert n.inspect("unrelated", "truck") == []


def test_readers_handle_empty_road_selection(project, monkeypatch):
    monkeypatch.syspath_prepend(str(Path(__file__).parents[1] / "checks"))
    from make_trips import candidates

    config, out = project(base=[road("train", POINTS, [], subtype="rail", cls="subway")])
    build(config, out)
    assert Build(out).segments({"train"}, "auto") == {}
    assert not candidates(out, "auto", None)
    with duckdb.connect() as con, pytest.raises(ValhallaError, match="No roads"):
        explore.Network(con, out, None)


def test_readers_join_interleaved_vertices_by_way_and_shape_index(project, monkeypatch):
    monkeypatch.syspath_prepend(str(Path(__file__).parents[1] / "checks"))
    from make_trips import candidates

    config, out = project(
        base=[
            road(
                "east",
                [*POINTS, (0.002, 0)],
                [("a", 0.0), ("b", 1.0)],
                routes=[{"network": "US:I", "ref": "95"}],
            ),
            road("north", [(0, 0), (0, 0.004)], [("a", 0.0), ("c", 1.0)], cls="footway"),
        ]
    )
    build(config, out)
    before = Build(out)
    expected = sorted(before.pieces({"east", "north"}))
    assert len(expected) == 3
    before.con.close()
    with duckdb.connect() as con:
        # Mix both ways together, last vertex first, and reverse the attributes separately.
        for table, order in (("ways", "way_id DESC"), ("waynodes", "shape_index DESC, way_id")):
            path = next(out.glob(f"{table}.*.parquet"))
            temp = path.with_suffix(".tmp")
            con.execute(
                f"COPY (FROM read_parquet(?) ORDER BY {order}) TO ? (FORMAT parquet)",
                [str(path), str(temp)],
            )
            temp.replace(path)
        moved = out.parent / "way_id=42" / "copy[1]"
        moved.parent.mkdir()
        out = out.rename(moved)
        network = explore.Network(con, out, None)
        assert network.inspect("east", "auto")[0]["line"] == [*POINTS, [0.002, 0]]
        assert network.roads(network.bounds)["roads"][0][1] == "I 95"
    assert sorted(Build(out).pieces({"east", "north"})) == expected
    assert candidates(out, "auto", None) == [(0.001, 0.0)]


def test_roads_by_layer_and_trip_by_mode(tmp_path, monkeypatch):
    demo._inputs(tmp_path)
    for name in ("before", "after"):
        build(tmp_path / f"{name}.toml", tmp_path / name)

    def blocked(action, body):
        raise NoRoute("No path")

    def open_road(action, body):
        assert body["costing"] == "pedestrian"
        if action == "route":
            return TRIP
        return {"osm_changeset": after.build_id, "edges": [{"way_id": 1}]}

    with duckdb.connect() as a, duckdb.connect() as b:
        before = explore.Network(a, tmp_path / "before", blocked)
        after = explore.Network(b, tmp_path / "after", open_road)
        pair = [before, after]
        results = explore.query(pair, "/route", {"points": POINTS, "mode": "pedestrian"})
        assert "unreachable" in results[0]
        assert results[1]["seconds"] == 14
        assert results[1]["segments"] == ["east"]
        roads = explore.query(pair, "/roads", {"layer": 1, "bounds": [9.999, 1.001, 10.001, 1.002]})
        assert [r[0] for r in roads["roads"]] == ["west"]
        monkeypatch.setattr(explore, "LIMIT", 2)
        assert after.roads(after.bounds)["limited"]
        old, new = explore.query(pair, "/inspect", {"segment": "west", "mode": "auto"})
        assert "Both directions" in old[0]["notes"]
        assert "Closed" in new[0]["notes"]
        before.call = open_road
        with pytest.raises(ValhallaError, match="does not match"):
            before.trip(POINTS, "pedestrian")
        before.call = lambda action, body: TRIP if action == "route" else blocked(action, body)
        with pytest.raises(NoRoute):
            before.trip(POINTS, "pedestrian")


@pytest.mark.parametrize(
    "path, body",
    [
        ("/route", {"mode": "auto", "points": [[0, 0], [0, 91]]}),
        ("/route", {"mode": "auto", "points": [[0, 0], [float("nan"), 0]]}),
        ("/route", {"mode": "auto", "points": [[0, 0]]}),
        ("/route", {"mode": "plane", "points": POINTS}),
        ("/inspect", {"mode": "auto", "segment": []}),
        ("/roads", {"layer": -1, "bounds": [0, 1, 2, 3]}),
        ("/other", {}),
    ],
)
def test_invalid_map_request(path, body):
    with pytest.raises(ValueError):
        explore.query([None], path, body)


def test_explore_cli(monkeypatch):
    runs = []
    monkeypatch.setattr(explore, "run", lambda folders, port: runs.append((folders, port)))
    monkeypatch.setattr(sys, "argv", ["x", "explore"])
    assert cli.main() == 0
    monkeypatch.setattr(sys, "argv", ["x", "explore", "old", "new", "--port", "9000"])
    assert cli.main() == 0
    assert runs == [([Path("build")], 0), ([Path("old"), Path("new")], 9000)]
