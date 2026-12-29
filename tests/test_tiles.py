"""Builds real tiles with Docker and routes on them with the stock Valhalla image."""

import json
import shutil
import subprocess
from functools import partial

import duckdb
import pytest
from conftest import deny, point, road, when

from overture_valhalla.loader import SchemaError, build
from overture_valhalla.lookup import ValhallaError, route
from overture_valhalla.runtime import BUILDER, DEFAULT, STOCK, VERSION

pytestmark = [
    pytest.mark.docker,
    pytest.mark.skipif(not shutil.which("docker"), reason="needs docker"),
]


@pytest.fixture(scope="module")
def zones(image, tmp_path_factory):
    """Valhalla's time zone file, which the tests share so that it is downloaded once."""
    path = tmp_path_factory.mktemp("zones")
    script = "cd /tmp && valhalla_build_timezones > /out/timezones.sqlite"
    subprocess.run(
        ["docker", "run", "--rm", "-v", f"{path}:/out", "--entrypoint", "bash", BUILDER, "-c", script],
        check=True, capture_output=True,
    )  # fmt: skip
    return path / "timezones.sqlite"


@pytest.fixture
def tiles(project, image, zones, tmp_path):
    """Build tiles from roads. Returns a function that travels between points."""
    volume = f"overture-valhalla-test-{tmp_path.name}"

    def start(*roads, options="", make=(), side="right", export_map=True, **sources):
        cfg, out = project(side=side, options=options, **(sources or {"mine": list(roads)}))
        text = cfg.read_text()
        for name in make:
            text = text.replace(f'name = "{name}"\n', f'name = "{name}"\nmake_connectors = true\n')
        cfg.write_text(text)
        build(cfg, out, export_map=export_map)
        subprocess.run(
            ["docker", "run", "--rm", "-v", f"{out}:/load:ro", "-v", f"{volume}:/tiles",
             "-v", f"{zones}:/tiles/timezones.sqlite:ro", BUILDER],
            check=True, capture_output=True,
        )  # fmt: skip

        def call(action, body, *, service=STOCK):
            done = subprocess.run(
                ["docker", "run", "--rm", "-v", f"{volume}:/tiles:ro",
                 "-v", f"{zones}:/tiles/timezones.sqlite:ro", "--entrypoint",
                 "valhalla_service", service, "/tiles/valhalla.json", action, json.dumps(body)],
                check=False, capture_output=True, text=True,
            )  # fmt: skip
            replies = [x for x in done.stdout.splitlines() if x.startswith(("{", "["))]
            if not replies:
                raise ValhallaError(done.stdout + done.stderr)
            reply = json.loads(replies[-1])
            if "error_code" in reply:
                raise ValhallaError(reply["error"])
            return reply

        def travel(*points, mode="auto", full=False, service=STOCK, **request):
            result = route(
                partial(call, service=service),
                out / "way_map.parquet" if export_map else out,
                list(points),
                mode,
                **request,
            )
            return result if full else [s["id"] for s in result["segments"]]

        travel.call = call
        travel.volume = volume
        return travel

    yield start
    subprocess.run(["docker", "volume", "rm", "-f", volume], check=False, capture_output=True)


# A block: south side a-b, east side b-c, north side d-c, west side a-d. 0.01 degrees is 1.1 km.
# The west side is the short way from near A to near D, and the rest of the block the long way.
A, B, C, D = (10.0, 1.0), (10.01, 1.0), (10.01, 1.01), (10.0, 1.01)
NEAR_A, NEAR_D = (10.002, 1.0), (10.002, 1.01)
SHORT, LONG = ["south", "west", "north"], ["south", "east", "north"]


def block(**south):
    return [
        road("south", [A, B], [("a", 0.0), ("b", 1.0)], **south),
        road("east", [B, C], [("b", 0.0), ("c", 1.0)]),
        road("north", [D, C], [("d", 0.0), ("c", 1.0)]),
    ]


def west(**kw):
    return road("west", [A, D], [("a", 0.0), ("d", 1.0)], **kw)


def test_sources_join_at_shared_connectors_and_keep_their_ids(tiles):
    assert tiles(*block())(NEAR_A, NEAR_D) == LONG
    other = [road("west/road 1", [A, D], [("a", 0.0), ("d", 1.0)], cls="service")]
    travel = tiles(public=block(), other=other, export_map=False)
    assert travel(NEAR_A, NEAR_D) == ["south", "west/road 1", "north"]


def test_made_connectors_join_roads_to_an_earlier_source(tiles):
    # The west side has no connectors, and ends where the block has them.
    west = {k: v for k, v in road("west", [A, D], []).items() if k != "connectors"}
    with pytest.raises(SchemaError, match="connectors"):
        tiles(public=block(), mine=[west])
    travel = tiles(public=block(), mine=[west], make=["mine"])
    assert travel(NEAR_A, NEAR_D) == SHORT


def test_an_overlay_can_close_a_road(tiles):
    roads = [*block(), west()]
    assert tiles(mine=roads)(NEAR_A, NEAR_D) == SHORT
    closed = [{"id": "west", "access_restrictions": [deny(mode=["motor_vehicle"])]}]
    travel = tiles(mine=roads, closures=closed)
    assert travel(NEAR_A, NEAR_D) == LONG
    assert travel(NEAR_A, NEAR_D, mode="pedestrian") == SHORT

    # Reuse the exact same tiles, config and way map after upgrading only the service.
    if VERSION != DEFAULT and VERSION.rsplit(".", 1)[0] == DEFAULT.rsplit(".", 1)[0]:
        newer = f"ghcr.io/valhalla/valhalla:{DEFAULT}"
        assert travel.call("status", {}, service=newer)["version"] == DEFAULT
        assert travel(NEAR_A, NEAR_D, service=newer) == LONG
        assert travel(NEAR_A, NEAR_D, mode="pedestrian", service=newer) == SHORT


def test_each_mode_uses_its_own_network(tiles):
    travel = tiles(*block(), west(cls="footway"))
    assert travel(NEAR_A, NEAR_D) == LONG
    assert travel(NEAR_A, NEAR_D, mode="pedestrian") == SHORT
    travel = tiles(*block(), west(cls="cycleway"))
    assert travel(NEAR_A, NEAR_D, mode="bicycle") == SHORT
    assert travel(NEAR_A, NEAR_D, mode="pedestrian") == LONG


def test_one_way_holds_for_vehicles_even_if_a_later_rule_allows_them(tiles):
    allowed = {"access_type": "allowed", "when": when(mode=["motor_vehicle"]), "between": None}
    travel = tiles(*block(), west(access_restrictions=[deny(heading="backward"), allowed]))
    assert travel(NEAR_A, NEAR_D) == SHORT
    assert travel(NEAR_D, NEAR_A) == LONG[::-1]
    assert travel(NEAR_D, NEAR_A, mode="pedestrian") == SHORT[::-1]


def test_size_limit_stops_only_vehicles_that_are_too_big(tiles):
    bridge = [{"dimension": "height", "comparison": "greater_than", "value": 12, "unit": "ft"}]
    truck_route = {"access_type": "designated", "when": when(mode=["hgv"]), "between": None}
    travel = tiles(*block(), west(access_restrictions=[deny(vehicle=bridge), truck_route]))

    def truck(height):
        return travel(NEAR_A, NEAR_D, mode="truck", costing_options={"truck": {"height": height}})

    assert truck(3.6) == SHORT
    assert truck(3.7) == LONG


def test_timed_closure_depends_on_the_time(tiles):
    travel = tiles(*block(), west(access_restrictions=[deny(during="Mo-Fr07:00-09:0016:00-18:00")]))

    def at(time):  # 2026-12-14 is a Monday
        return travel(NEAR_A, NEAR_D, date_time={"type": 1, "value": f"2026-12-{time}"})

    assert at("14T08:00") == LONG
    assert at("14T17:00") == LONG
    assert at("14T12:00") == SHORT
    assert at("13T08:00") == SHORT


def ban(sequence, final="forward", **kw):
    steps = [{"connector_id": c, "segment_id": s} for c, s in sequence]
    return {"sequence": steps, "final_heading": final, "between": None, "when": when(**kw)}


def test_turn_restrictions(tiles):
    def travel(*rules):
        return tiles(*block(prohibited_transitions=list(rules)), west())

    simple = travel(ban([("a", "west")], heading="backward"))
    assert simple(NEAR_A, NEAR_D) == LONG
    trucks = travel(ban([("a", "west")], heading="backward", mode=["hgv"]))
    assert trucks(NEAR_A, NEAR_D) == SHORT
    assert trucks(NEAR_A, NEAR_D, mode="truck") == LONG
    # South then west is fine, and so is west then north, but not all three in a row.
    through = travel(ban([("a", "west"), ("d", "north")], heading="backward"))
    assert through(NEAR_A, NEAR_D) == LONG
    assert through(NEAR_A, (10.0, 1.005)) == ["south", "west"]
    assert through((10.0, 1.005), NEAR_D) == ["west", "north"]


def test_timed_via_way_overlaps_permanent_truck_ban(tiles):
    # The time window applies to the whole path through west. An untimed
    # request must still respect an overlapping permanent ban for trucks.
    path = [("a", "west"), ("d", "north")]
    rules = [
        ban(path, heading="backward", during="Mo-Fr07:00-09:00"),
        ban(path, heading="backward", mode=["hgv"]),
    ]
    travel = tiles(*block(prohibited_transitions=rules), west())
    rush = {"type": 1, "value": "2026-12-14T08:00"}  # Monday
    noon = {"type": 1, "value": "2026-12-14T12:00"}
    assert travel(NEAR_A, NEAR_D, date_time=rush) == LONG
    assert travel(NEAR_A, NEAR_D, date_time=noon) == SHORT
    assert travel(NEAR_A, NEAR_D, mode="truck", date_time=noon) == LONG
    assert travel(NEAR_A, NEAR_D, mode="truck") == LONG


def test_the_edge_dump_lists_each_prohibited_turn(tiles, tmp_path):
    """checks/edges.py compares builds by what docker/edges.cc writes out."""
    travel = tiles(
        road("south", [A, B], [("a", 0.0), ("b", 1.0)], prohibited_transitions=[
            ban([("a", "west")], heading="backward"),
            ban([("a", "west"), ("d", "north")], heading="backward"),
        ]),
        road("east", [B, C], [("b", 0.0), ("c", 1.0)], prohibited_transitions=[
            ban([("c", "north")], final="backward", heading="forward", mode=["hgv"]),
        ]),
        road("north", [D, C], [("d", 0.0), ("c", 1.0)], prohibited_transitions=[
            ban([("d", "west")], final="backward", heading="backward", during="Mo-Fr07:00-09:00"),
        ]),
        west(),
    )  # fmt: skip
    subprocess.run(
        ["docker", "run", "--rm", "-v", f"{travel.volume}:/tiles:ro", "-v", f"{tmp_path}:/out",
         "--entrypoint", "overture-valhalla-edges", BUILDER, "/tiles/valhalla.json", "/out", "1"],
        check=True, capture_output=True,
    )  # fmt: skip
    turns = duckdb.sql(f"SELECT * FROM read_csv('{tmp_path}/restrictions.*.tsv', delim='\t')")

    def at(*points):
        return tuple(round(v, 6) for point in points for v in point)

    found = {
        (kind, at(p, j, k, q)): (modes & 1 > 0, modes & 8 > 0, bool(timed), vias > 0)
        for kind, modes, timed, vias, *xy in turns.select(
            "kind, modes, timed, vias, p_lon, p_lat, j_lon, j_lat, k_lon, k_lat, q_lon, q_lat"
        ).fetchall()
        for p, j, k, q in [zip(xy[::2], xy[1::2])]
    }  # fmt: skip
    # (car, truck, at certain times, through another road), where a simple one is for all vehicles
    assert found == {
        ("simple", at(B, A, A, D)): (False, False, False, False),
        ("complex", at(B, A, D, C)): (True, True, False, True),
        ("complex", at(B, C, C, D)): (False, True, False, False),
        ("complex", at(C, D, D, A)): (True, True, True, False),
    }


def test_ferry_takes_cars_only_if_asked(tiles):
    roads = [*block()[::2], west(subtype="water", cls=None)]
    assert tiles(*roads)(NEAR_A, NEAR_D, mode="pedestrian") == SHORT
    with pytest.raises(ValhallaError):
        tiles(*roads)(NEAR_A, NEAR_D)
    travel = tiles(*roads, options="cars_on_ferries = true")
    result = travel(NEAR_A, NEAR_D, full=True)
    assert result["trip"]["summary"]["has_ferry"]


def test_construction_is_avoided(tiles):
    flags = [{"values": ["is_under_construction"], "between": None}]
    travel = tiles(*block(), west(road_flags=flags))
    assert travel(NEAR_A, NEAR_D) == LONG
    options = {"auto": {"ignore_construction": True}}
    assert travel(NEAR_A, NEAR_D, costing_options=options) == SHORT


def test_names_routes_and_signs_reach_the_instructions(tiles):
    sign = {
        "labels": [{"value": "Springfield", "type": "unknown"}, {"value": "I 90 West", "type": "route_ref"}],
        "symbols": None, "from_connector_id": "a", "to_segment_id": "ramp", "to_connector_id": "b", "final_heading": "forward",
    }  # fmt: skip
    one_way = [deny(heading="backward")]
    travel = tiles(
        road("main", [A, B, (10.02, 1.0)], [("a", 0.0), ("b", 0.5), ("e", 1.0)], cls="motorway",
             access_restrictions=one_way, routes=[{"network": "US:I", "ref": "95", "between": None}],
             destinations=[sign]),
        road("ramp", [B, (10.015, 0.998), (10.02, 0.99)], [("b", 0.0), ("f", 1.0)], cls="motorway",
             subclass="link", access_restrictions=one_way),
        road("street", [(10.02, 0.99), (10.03, 0.99)], [("f", 0.0), ("g", 1.0)],
             names={"primary": "Elm Street", "rules": [
                 {"variant": "common", "language": None, "value": "Elm Street", "between": [0, 0.5],
                  "side": None},
                 {"variant": "common", "language": None, "value": "Oak Street", "between": [0.5, 1],
                  "side": None}]}),
    )  # fmt: skip
    leg = travel((10.002, 1.0), (10.029, 0.99), full=True)["trip"]["legs"][0]
    steps = leg["maneuvers"]
    assert steps[0]["street_names"] == ["I 95"]
    signs = steps[1]["sign"]
    assert [x["text"] for x in signs["exit_branch_elements"]] == ["I 90 West"]
    assert [x["text"] for x in signs["exit_toward_elements"]] == ["Springfield"]
    body = {"encoded_polyline": leg["shape"], "costing": "auto", "shape_match": "walk_or_snap"}
    edges = travel.call("trace_attributes", body)["edges"]
    assert [e.get("names") for e in edges[-2:]] == [["Elm Street"], ["Oak Street"]]


def test_physical_attributes_and_speeds(tiles):
    speed = {"max_speed": {"value": 50, "unit": "km/h"}, "min_speed": None, "between": None,
             "is_max_speed_variable": None, "when": None}  # fmt: skip
    trucks = {**speed, "max_speed": {"value": 30, "unit": "km/h"}, "when": when(mode=["hgv"])}
    school = {
        **speed,
        "max_speed": {"value": 20, "unit": "km/h"},
        "when": when(during="07:00-09:00"),
    }
    afternoon = {
        **speed,
        "max_speed": {"value": 25, "unit": "km/h"},
        "when": when(during="15:00-17:00"),
    }
    travel = tiles(
        *block(),
        west(road_flags=[{"values": ["is_bridge"], "between": None}],
             level_rules=[{"value": -2, "between": None}],
             road_surface=[{"value": "gravel", "between": None}],
             speed_limits=[speed, trucks, school, afternoon]),
    )  # fmt: skip
    body = {"locations": [{"lon": 10.0, "lat": 1.005}], "costing": "auto", "verbose": True}
    edge = travel.call("locate", body)[0]["edges"][0]
    info, data = edge["edge_info"], edge["edge"]
    assert info["speed_limit"] == 50
    assert (data["bridge"], data["classification"]["surface"]) == (True, "gravel")
    assert data["speeds"]["default"] == 40  # Valhalla slows traffic on gravel
    trip = [
        travel((10.0, 1.002), (10.0, 1.008), mode=m, full=True)["trip"] for m in ("auto", "truck")
    ]
    car, truck = (t["summary"]["length"] / t["summary"]["time"] * 3600 for t in trip)
    assert truck < 31 < car
    assert info["conditional_speed_limits"] == {"07:00-09:00": 20, "15:00-17:00": 25}
    # Nothing reports the level directly, but a request can ask for roads on one.
    body["locations"][0]["preferred_layer"] = -2
    assert travel.call("locate", body)[0]["edges"]
    body["locations"][0]["preferred_layer"] = 0
    assert not travel.call("locate", body)[0]["edges"]


MIDWAY = (10.0, 1.005)


def bent(**kw):
    """`west` with a vertex halfway, for a point to sit on."""
    return road("west", [A, MIDWAY, D], [("a", 0.0), ("d", 1.0)], **kw)


def test_barriers_stop_only_those_who_cannot_pass(tiles):
    def build_with(*points):
        return tiles(mine=[*block(), bent()], points=list(points))

    travel = build_with(point("bollard", MIDWAY))
    assert travel(NEAR_A, NEAR_D) == LONG
    assert travel(NEAR_A, NEAR_D, mode="bicycle") == SHORT
    travel = build_with(point("gate", MIDWAY, motor_vehicle="no"))
    assert travel(NEAR_A, NEAR_D) == LONG
    assert travel(NEAR_A, NEAR_D, mode="pedestrian") == SHORT
    # Others may pass a gate with no tags, though Valhalla adds a penalty for opening it.
    travel = tiles(mine=[bent()], points=[point("gate", MIDWAY)])
    assert travel((10.0, 1.002), (10.0, 1.008)) == ["west"]


def test_signals_face_one_direction(tiles):
    signal = point("traffic_signals", MIDWAY, traffic_signals__direction="forward")
    travel = tiles(mine=[bent()], points=[signal])
    body = {"locations": [{"lon": 10.0, "lat": 1.003}], "costing": "auto", "verbose": True}
    edges = travel.call("locate", body)[0]["edges"]
    # `forward` follows the segment, which is drawn from A to D.
    assert {e["edge"]["forward"]: e["edge"]["traffic_signal"] for e in edges} == {
        True: True, False: False,
    }  # fmt: skip


def test_exit_numbers_reach_the_instructions(tiles, tmp_path):
    fork, one_way = (10.0, 1.01), [deny(heading="backward")]
    travel = tiles(
        mine=[
            road("before", [A, fork], [("a", 0.0), ("f", 1.0)], cls="motorway",
                 access_restrictions=one_way),
            road("after", [fork, (10.0, 1.03)], [("f", 0.0), ("z", 1.0)], cls="motorway",
                 access_restrictions=one_way),
            road("ramp", [fork, (10.002, 1.02)], [("f", 0.0), ("r", 1.0)], cls="motorway",
                 subclass="link", access_restrictions=one_way),
        ],
        points=[point("motorway_junction", fork, ref="11")],
    )  # fmt: skip
    trip = travel((10.0, 1.005), (10.0015, 1.0175), full=True)["trip"]
    assert any("exit 11" in m["instruction"] for m in trip["legs"][0]["maneuvers"])

    # checks/edges.py compares signs by the road they are on, and node types by where they are.
    subprocess.run(
        ["docker", "run", "--rm", "-v", f"{travel.volume}:/tiles:ro", "-v", f"{tmp_path}:/out",
         "--entrypoint", "overture-valhalla-edges", BUILDER, "/tiles/valhalla.json", "/out", "1"],
        check=True, capture_output=True,
    )  # fmt: skip
    signs = duckdb.sql(
        f"""SELECT round(s0_lon, 6), round(s0_lat, 6), signs
            FROM read_csv('{tmp_path}/directed.*.tsv', delim='\t', types={{'signs': 'VARCHAR'}})
            WHERE signs <> ''"""
    ).fetchall()
    assert signs == [(*fork, "0:0:11")]
    nodes = duckdb.sql(
        f"""SELECT round(lon, 6), round(lat, 6), type
            FROM read_csv('{tmp_path}/nodes.*.tsv', delim='\t') WHERE type = 9"""
    ).fetchall()
    assert nodes == [(*fork, 9)]


def test_left_and_right_exits_are_announced(tiles):
    fork, one_way = (10.0, 1.01), [deny(heading="backward")]

    def ramp(id, *coords):
        return road(id, [fork, *coords], [("f", 0.0), (id, 1.0)], cls="motorway", subclass="link",
                    access_restrictions=one_way)  # fmt: skip

    travel = tiles(
        mine=[
            road("before", [A, fork], [("a", 0.0), ("f", 1.0)], cls="motorway",
                 access_restrictions=one_way),
            road("after", [fork, (10.0, 1.03)], [("f", 0.0), ("z", 1.0)], cls="motorway",
                 access_restrictions=one_way),
            ramp("left", (9.998, 1.02)), ramp("right", (10.002, 1.02)),
        ],
        points=[point("motorway_junction", fork, ref="7A-B", ref__left="7B", ref__right="7A")],
    )  # fmt: skip
    for lon, number in ((9.9985, "7B"), (10.0015, "7A")):
        trip = travel((10.0, 1.005), (lon, 1.0175), full=True)["trip"]
        said = " ".join(m["instruction"] for m in trip["legs"][0]["maneuvers"])
        assert f"exit {number} " in said.replace(".", " "), said


@pytest.mark.parametrize("side", ["right", "left"])
def test_driving_side_comes_from_the_config(tiles, side):
    travel = tiles(*block(), west(), side=side)
    shape = [{"lon": x, "lat": y} for x, y in ((10.0, 1.003), A, B)]
    body = {"shape": shape, "costing": "auto", "shape_match": "map_snap"}
    edges = travel.call("trace_attributes", body)["edges"]
    assert [e["drive_on_right"] for e in edges] == [side == "right"] * 2


def test_empty_admin_selection_uses_configured_driving_side(tiles):
    # A zero-row admin database would silently switch this road to left-hand traffic.
    options = """[[source]]
name = "elsewhere"
type = "division_area"
query = "SELECT 'a' AS division_id, 'country' AS subtype, 'AA' AS country, ST_MakeEnvelope(0,0,1,1) AS geometry"
"""
    travel = tiles(*block(), west(), side="right", options=options)
    shape = [{"lon": x, "lat": y} for x, y in ((10.0, 1.003), A, B)]
    body = {"shape": shape, "costing": "auto", "shape_match": "map_snap"}
    assert [e["drive_on_right"] for e in travel.call("trace_attributes", body)["edges"]] == [
        True,
        True,
    ]


def test_countries_states_and_driving_side_come_from_divisions(tiles, tmp_path):
    # Country AA, which keeps right, west of 10.005; BB, which keeps left, east of it, with a state.
    con = duckdb.connect()
    con.execute("INSTALL spatial; LOAD spatial")

    def box(west, east):
        return f"ST_GeomFromText('POLYGON(({west} 0.9, {east} 0.9, {east} 1.1, {west} 1.1, {west} 0.9))')"

    con.execute(
        f"""COPY (SELECT * FROM (VALUES
              ('aa', 'country', 'AA', NULL, {{'primary': 'Aa', 'common': MAP {{}}}}, {box(9.9, 10.005)}),
              ('bb', 'country', 'BB', NULL, {{'primary': 'Bb', 'common': MAP {{}}}}, {box(10.005, 10.1)}),
              ('bx', 'region', 'BB', 'BB-XX', {{'primary': 'Xx', 'common': MAP {{}}}},
               {box(10.005, 10.1)})
            ) t(division_id, subtype, country, region, names, geometry))
            TO '{tmp_path / "areas.parquet"}'"""
    )  # fmt: skip
    con.execute(
        f"""COPY (SELECT * FROM (VALUES ('aa', {{'driving_side': 'right'}}),
                                        ('bb', {{'driving_side': 'left'}})) t(id, norms))
            TO '{tmp_path / "divisions.parquet"}'"""
    )
    sources = """[[source]]
name = "areas"
type = "division_area"
path = "areas.parquet"
[[source]]
name = "divisions"
type = "division"
path = "divisions.parquet"
"""
    travel = tiles(*block(), west(), options=sources)
    shape = [{"lon": x, "lat": y} for x, y in ((10.0, 1.003), A, B, (10.01, 1.005))]
    body = {"shape": shape, "costing": "auto", "shape_match": "map_snap"}
    reply = travel.call("trace_attributes", body)
    places = [reply["admins"][e["end_node"]["admin_index"]] for e in reply["edges"]]
    assert [(p["country_code"], p.get("state_code", "")) for p in places] == [
        ("AA", ""), ("BB", "XX"), ("BB", "XX"),
    ]  # fmt: skip
    # Each edge keeps to the side of the country it starts in.
    assert [e["drive_on_right"] for e in reply["edges"]] == [True, True, False]
    # The tiles were built with borders and time zones, and the license file among them says so.
    text = subprocess.run(
        ["docker", "run", "--rm", "-v", f"{travel.volume}:/tiles:ro", "--entrypoint", "cat", STOCK,
         "/tiles/graph/LICENSE.txt"],
        check=True, capture_output=True, text=True,
    ).stdout  # fmt: skip
    assert "OpenStreetMap contributors, Overture Maps Foundation" in text
    assert "geoBoundaries" in text and "timezone-boundary-builder" in text


def test_weights_in_the_us_are_right_after_valhalla_reads_them_as_short_tons(tiles, tmp_path):
    # Valhalla converts every weight on US roads from short tons. 10 short tons is 9.07 t.
    con = duckdb.connect()
    con.execute("INSTALL spatial; LOAD spatial")
    con.execute(
        f"""COPY (SELECT 'us' AS division_id, 'country' AS subtype, 'US' AS country,
                         NULL::VARCHAR AS region, {{'primary': 'Us', 'common': MAP {{}}}} AS names,
                         ST_GeomFromText('POLYGON((9.9 0.9, 10.1 0.9, 10.1 1.1, 9.9 1.1, 9.9 0.9))')
                           AS geometry)
            TO '{tmp_path / "areas.parquet"}'"""
    )
    sources = '[[source]]\nname = "areas"\ntype = "division_area"\npath = "areas.parquet"\n'
    limit = [{"dimension": "weight", "comparison": "greater_than", "value": 10, "unit": "st"}]
    truck_route = {"access_type": "designated", "when": when(mode=["hgv"]), "between": None}
    travel = tiles(*block(), west(access_restrictions=[deny(vehicle=limit), truck_route]),
                   options=sources)  # fmt: skip

    def truck(weight):
        return travel(NEAR_A, NEAR_D, mode="truck", costing_options={"truck": {"weight": weight}})

    assert truck(9.0) == SHORT
    assert truck(9.2) == LONG


def test_rejected_times_are_recorded_with_the_way_and_segment(tiles):
    travel = tiles(*block(), west(access_restrictions=[deny(during="sunset")]), export_map=False)
    manifest = subprocess.check_output(
        [
            "docker",
            "run",
            "--rm",
            "-v",
            f"{travel.volume}:/tiles:ro",
            "--entrypoint",
            "cat",
            STOCK,
            "/tiles/graph/manifest.json",
        ]
    )
    (rejection,) = json.loads(manifest)["tiles"]["rejected_times"]
    assert rejection == {
        "table": "access",
        "way_id": 4,
        "during": "sunset",
        "source": "mine",
        "segment_id": "west",
    }


def test_writer_rejects_incomplete_or_extra_stream_data(project, image, tmp_path, monkeypatch):
    import os
    import sys
    from pathlib import Path

    from overture_valhalla import loader

    monkeypatch.setattr(loader, "PART", 1)
    config, out = project(mine=block())
    build(config, out)
    script = Path(__file__).parents[1] / "docker/build_manifest.py"
    settings = tmp_path / "valhalla.json"
    settings.write_text('{"mjolnir":{"timezone":"","concurrency":4}}')
    stream = subprocess.check_output(
        [sys.executable, script, out, settings, tmp_path / "tiles.json", "--stream"],
        env={**os.environ, "VALHALLA_VERSION": VERSION},
    )

    def write(data):
        return subprocess.run(
            [
                "docker",
                "run",
                "--rm",
                "-i",
                "--entrypoint",
                "overture-valhalla-writer",
                image,
                "/tmp/graph",
            ],
            input=data,
            check=False,
            capture_output=True,
        )

    write(stream).check_returncode()
    nodes = stream.index(b"waynodes-v1\n") + len(b"waynodes-v1\n")
    assert b"incomplete part: waynodes" in write(stream[: nodes + 7]).stderr
    assert b"oversized waynodes" in write(stream[:nodes] + b"\xff" * 4).stderr
    assert b"unexpected waynodes" in write(stream.replace(b"waynodes-v1", b"wrong")).stderr
    truncated = write(stream[:-1])
    assert truncated.returncode and b"incomplete part: restrictions" in truncated.stderr
    extra = write(stream + b"extra\n")
    assert extra.returncode and b"unexpected data" in extra.stderr


def test_failed_native_stream_keeps_previous_graph(project, image, tmp_path):
    from overture_valhalla.manifest import digest
    from overture_valhalla.sql import literal, quote

    config, out = project(mine=block())
    build(config, out)
    # A complete, checksummed transform can still fail the writer's shape checks.
    nodes = out / "waynodes.0000.parquet"
    wrong = tmp_path / "wrong.parquet"
    duckdb.execute(
        f"""COPY (SELECT * REPLACE (shape_index + 1 AS shape_index)
                  FROM read_parquet(?)) TO {quote(wrong)} (FORMAT parquet)""",
        [literal(nodes)],
    )
    wrong.replace(nodes)
    manifest = out / "manifest.json"
    plan = json.loads(manifest.read_text())
    plan["files"][nodes.name] = digest(nodes)
    manifest.write_text(json.dumps(plan))

    tiles = tmp_path / "tiles"
    previous = tiles / "graph" / "manifest.json"
    previous.parent.mkdir(parents=True)
    previous.write_text("previous")
    failed = subprocess.run(
        ["docker", "run", "--rm", "--network=none", "-e", "TIMEZONES=0",
         "-v", f"{out}:/load:ro", "-v", f"{tiles}:/tiles", image],
        check=False, capture_output=True, text=True,
    )  # fmt: skip
    assert failed.returncode and "way nodes do not match" in failed.stderr
    assert previous.read_text() == "previous"
    assert not list(tiles.glob(".writer.*"))


def test_pinned_zone_database_and_tile_coverage(project, image, zones, monkeypatch, tmp_path):
    from overture_valhalla import manifest, runtime

    cfg, out = project(mine=[*block(), west()])
    build(cfg, out)
    monkeypatch.setenv("OV_TIMEZONE_DB", str(zones))
    tiles = tmp_path / "inspection"
    with runtime.serve(out, tiles=tiles, timezones=True, coverage=True):
        data = json.loads((tiles / "graph/manifest.json").read_text())["tiles"]
    assert data["timezone_sha256"] == manifest.digest(zones)
    counts = data["coverage"]
    assert counts["node_records"] > 0
    assert counts["without_admin"] == counts["node_records"] == counts["drive_on_right"]
    assert counts["without_timezone"] == 0
