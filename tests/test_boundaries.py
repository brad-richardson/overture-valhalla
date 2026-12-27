"""A connector, a signed exit and a truck ban crossing conversion and tile boundaries."""

import shutil

import pytest
from conftest import deny, parquet, road
from test_build import ban

from overture_valhalla import checkpoint, loader, lookup, runtime


def interchange():
    # A--B----------------E
    #     \              /
    #      ramp   detour
    #          \   /
    #            F---G
    # The ramp crosses longitude 10 and latitude 1 on its way from B to F.
    a, b, e = (9.985, 1.01), (9.995, 1.01), (10.025, 1.01)
    f, g = (10.005, 0.99), (10.015, 0.99)
    sign = {
        "labels": [{"value": "Springfield", "type": "unknown"}],
        "symbols": None,
        "from_connector_id": "a",
        "to_segment_id": "ramp",
        "to_connector_id": "b",
        "final_heading": "forward",
    }
    one_way = [deny(heading="backward")]
    return [
        road("main", [a, b, e], [("a", 0.0), ("b", 0.25), ("e", 1.0)], cls="motorway",
             access_restrictions=one_way, destinations=[sign],
             prohibited_transitions=[ban(("b", "ramp"), ("f", "street"), mode=["hgv"])]),
        road("ramp", [b, (10.0, 1.008), f], [("b", 0.0), ("f", 1.0)], cls="motorway",
             subclass="link", access_restrictions=one_way),
        road("street", [f, g], [("f", 0.0), ("g", 1.0)]),
        road("detour", [e, f], [("e", 0.0), ("f", 1.0)], access_restrictions=one_way),
    ]  # fmt: skip


def check_routes(folder, *, tiles=None):
    export = folder / "way_map.parquet"
    with runtime.serve(folder, tiles=tiles) as call:

        def travel(mode, end, expected):
            result = lookup.route(
                call, export if export.exists() else folder, [(9.987, 1.01), end], mode
            )
            assert [s["id"] for s in result["segments"]] == expected
            return result["trip"]["legs"][0]

        end = (10.013, 0.99)
        car = travel("auto", end, ["main", "ramp", "street"])
        assert "Springfield" in car["maneuvers"][1]["instruction"]
        truck = travel("truck", end, ["main", "detour", "street"])
        # The truck may still take the exit if it stops before the prohibited turn.
        travel("truck", (10.0, 1.008), ["main", "ramp"])
        return [(leg["shape"], leg["summary"]["time"]) for leg in (car, truck)]


@pytest.mark.docker
@pytest.mark.skipif(not shutil.which("docker"), reason="needs docker")
def test_routes_across_retried_parts(project, image, tmp_path, monkeypatch):
    cfg, control = project(mine=interchange())
    loader.build(cfg, control)
    assert len(list(control.glob("ways.*.parquet"))) == 1

    plan, cache, out = tmp_path / "plan", tmp_path / "cache", tmp_path / "assembled"
    monkeypatch.setattr(loader, "PART", 1)
    monkeypatch.setattr(loader, "cores", lambda: 2)
    assert loader.build(cfg, plan, prepare_only=True)["parts"] == 4
    parts = [parquet(plan / checkpoint.shard(i)) for i in range(4)]
    assert all(len(rows) == 1 for rows in parts)
    assert {rows[0]["id"] for rows in parts} == {"main", "ramp", "street", "detour"}

    # Finish two parts out of order, retry the first and resume the rest in parallel.
    for i in (3, 1, 3):
        loader.convert_part(plan, i, cache)
    loader.resume(plan, out, cache=cache)
    assert check_routes(control) == check_routes(out)
